"""Bank provider configuration, consent grants and restartable evidence pulls."""

import base64
import logging
import os
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from hashlib import sha256
from hmac import digest as hmac_digest
from importlib.metadata import entry_points
from itertools import batched
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from banking_provider_contracts import BankAdapterV1, ProviderError, ProviderFailure, ProviderMode
from pydantic import ValidationError
from sqlalchemy import case, delete, insert, select, update

from .contracts import BINDING, ConnectionInput, Transaction
from .models import (
    ProviderAuthorizationAttempt as Attempt,
)
from .models import (
    ProviderCheckpoint as Checkpoint,
)
from .models import (
    ProviderCredential as Credential,
)
from .models import (
    ProviderGrant as Grant,
)
from .models import (
    ProviderObservation as Observation,
)
from .models import (
    ProviderRun as Run,
)
from .models import (
    SourceAccount,
    SourceConnection,
)
from .platform_secret import platform_secret_uid, read_platform_secret
from .runtime import BankingError, canonical, digest, loopback_origin, uuid
from .scheduled_reads import ScheduledRead
from .service import guarded, instant, now, public_account_label

GROUP = "banking_connectors.providers"
SUPPORTED_PROVIDER_KEYS = frozenset({"distyra"})
MAX_PAGES = 60
MAX_ROWS = 10_000
PLATFORM_SECRET_REFERENCE = "mainsequence-secret:"
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProviderConfiguration:
    factory: type[BankAdapterV1]
    mode: ProviderMode
    key: str = field(repr=False)


def installed_providers():
    registry = {}
    adapters = set()
    for entry in entry_points(group=GROUP):
        provider = entry.load()
        if (
            provider.contract_major != 1
            or provider.key != entry.name
            or provider.key in registry
            or provider.adapter_key in adapters
        ):
            raise RuntimeError("Invalid or conflicting banking provider interface")
        registry[provider.key] = provider
        adapters.add(provider.adapter_key)
    return registry


def provider_env(provider, setting):
    return f"BANKING_PROVIDER_{provider.upper().replace('-', '_')}_{setting}"


def _local_dotenv_key(name):
    dotenv = Path(".env")
    if dotenv.is_file():
        for line in reversed(dotenv.read_text().splitlines()):
            match = re.match(
                r"^\s*(?:export\s+)?" + re.escape(name) + r"\s*=\s*(.*)$", line
            )
            if match:
                return match[1].strip().strip("'").strip('"')
    return ""


def _configuration(factory, local):
    key = factory.key
    key_file = os.environ.get(provider_env(key, "KEY_FILE"))
    sandbox_file = os.environ.get(provider_env(key, "SANDBOX_KEY_FILE"))
    secret_uid = os.environ.get(provider_env(key, "PLATFORM_SECRET_UID"))
    expected_mode = os.environ.get(provider_env(key, "EXPECTED_MODE"))
    if (not local and os.environ.get("MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID")
            and not any((key_file, sandbox_file, secret_uid, os.environ.get(factory.key_env)))):
        secret_uid = platform_secret_uid(factory.key_env)
    reference = None
    if key_file:
        value = Path(key_file).read_text().strip()
    elif secret_uid:
        secret_uid = str(uuid(secret_uid))
        value = read_platform_secret(secret_uid, factory.key_env).strip()
        reference = PLATFORM_SECRET_REFERENCE + secret_uid
    elif sandbox_file:
        value = Path(sandbox_file).read_text().strip()
        if expected_mode not in {None, "sandbox"}:
            raise ValueError("The legacy sandbox key file requires sandbox mode")
        expected_mode = "sandbox"
    elif factory.key_env in os.environ:
        value = os.environ[factory.key_env].strip()
    else:
        value = _local_dotenv_key(factory.key_env) if local else ""
    if not value:
        return None
    mode = factory.credential_mode(value)
    if mode is None or (expected_mode and mode != expected_mode):
        raise ValueError("The provider key is invalid or does not match the configured mode")
    if os.environ.get(provider_env(key, "FIXTURE_ORIGIN")) and (not local or mode != "sandbox"):
        raise ValueError("A protocol fixture requires local sandbox mode")
    return ProviderConfiguration(factory, mode, reference or value)


def configured_providers(local):
    providers = {}
    for key, factory in installed_providers().items():
        if key not in SUPPORTED_PROVIDER_KEYS:
            continue
        try:
            configuration = _configuration(factory, local)
        except (OSError, ValueError):
            logger.warning("Bank provider %s has an unavailable or invalid credential configuration", key)
            continue
        if configuration:
            providers[key] = configuration
    return providers


def provider_call(call, *args):
    try:
        return call(*args)
    except ProviderError as exc:
        failure = exc.failure
        if failure:
            logger.warning(
                "Bank provider failure status=%s code=%s request_id=%s",
                failure.http_status, failure.code, failure.request_id,
            )
        raise BankingError(exc.status, exc.code, str(exc), provider_failure=failure) from exc


def recorded_rejection(row):
    error = row["provider_failure"]
    return BankingError(
        error["status"], error["code"], error["message"],
        provider_failure=ProviderFailure(**error["provider"]),
    )


class ProviderService:
    def __init__(self, base, provider, factory, *, configuration=None, local):
        self.base, self.provider, self.factory = base, provider, factory
        self.store, self.config = base.store, base.config
        self.configuration, self.local = configuration, local

    def seal(self, value, purpose, identifier):
        nonce = os.urandom(12)
        aad = canonical([str(self.config.scope), self.provider, purpose, str(identifier)])
        return base64.urlsafe_b64encode(
            nonce + self.base.cipher.encrypt(nonce, value.encode(), aad)
        ).decode()

    def unseal(self, value, purpose, identifier):
        packed = base64.urlsafe_b64decode(value)
        aad = canonical([str(self.config.scope), self.provider, purpose, str(identifier)])
        return self.base.cipher.decrypt(packed[:12], packed[12:], aad).decode()

    def scope(self, installation=None, *, cleanup=False):
        rules = [
            Credential.environment_uid == self.config.scope,
            Credential.provider == self.provider,
        ]
        if not cleanup:
            rules.append(Credential.mode == self.configuration.mode)
        if installation is not None:
            rules.append(Credential.installation_uid == installation)
        return rules

    def credential(self, installation, company_uid):
        query = select(Credential.__table__).where(*self.scope(installation), Credential.company_uid == company_uid)
        row = self.store.one(query)
        if row:
            return row
        identifier = uuid4()
        values = {
            "uid": identifier,
            "environment_uid": self.config.scope,
            "installation_uid": installation,
            "company_uid": company_uid,
            "provider": self.provider,
            "mode": self.configuration.mode,
            "key_id": sha256(self.config.seal_key).hexdigest(),
            "encrypted_key": self.seal(self.configuration.key, "credential", identifier),
        }
        self.base.transact([insert(Credential).values(**values)])
        return self.store.one(query)

    def call(self, credential, method, *args):
        key = self.unseal(credential["encrypted_key"], "credential", credential["uid"])
        if key.startswith(PLATFORM_SECRET_REFERENCE):
            try:
                key = read_platform_secret(
                    key.removeprefix(PLATFORM_SECRET_REFERENCE), self.factory.key_env
                ).strip()
            except ValueError as exc:
                raise BankingError(503, "provider_key_missing", "The bank credential is unavailable") from exc
        if self.factory.credential_mode(key) != credential["mode"]:
            raise BankingError(422, "provider_key_invalid", "The bank credential no longer matches the connection mode")
        fixture = os.environ.get(provider_env(self.provider, "FIXTURE_ORIGIN"))
        if fixture:
            if not self.local or credential["mode"] != "sandbox":
                raise BankingError(503, "provider_unavailable", "The bank connection mode is unavailable")
            with httpx.Client(
                base_url=loopback_origin(fixture), timeout=15, trust_env=False
            ) as client:
                return provider_call(getattr(self.factory(key, client=client), method), *args)
        return provider_call(getattr(self.factory(key), method), *args)

    def banks(self, actor, company_uid, country):
        installation, _ = self.base.erp.admit(actor, configure=True)
        self.base.erp.operating_companies(actor, company_uid=company_uid)
        return self.call(self.credential(installation, company_uid), "banks", country)

    def attempt(self, actor, identifier, *, admitted=True, unexpired=True, cleanup=False):
        row = self.store.one(
            select(Attempt.__table__).where(Attempt.uid == identifier, Attempt.actor_uid == actor)
        )
        if not row:
            raise BankingError(404, "unknown_attempt", "Bank authorization is unavailable")
        rules = self.scope(cleanup=cleanup)
        if admitted:
            installation, generation = self.base.erp.admit(actor, configure=True)
            rules = self.scope(installation, cleanup=cleanup)
            if generation != row["binding_generation"]:
                raise BankingError(409, "grant_changed", "The bank workflow changed")
        credential = self.store.one(
            select(Credential.__table__).where(
                Credential.uid == uuid(row["credential_uid"]), *rules
            )
        )
        if not credential or (unexpired and row["state"] != "rejected" and instant(row["expires_at"]) <= now()):
            raise BankingError(409, "provider_consent", "Start a fresh bank authorization")
        return row, credential

    def start(self, actor, command):
        installation, generation = self.base.erp.admit(actor, configure=True)
        self.base.erp.operating_companies(actor, company_uid=command.operating_company_uid)
        credential = self.credential(installation, command.operating_company_uid)
        cred_uid = uuid(credential["uid"])
        row = self.store.one(
            select(Attempt.__table__).where(
                Attempt.credential_uid == cred_uid,
                Attempt.actor_uid == actor,
                Attempt.request_uid == command.request_uid,
            )
        )
        if row:
            self.attempt(actor, uuid(row["uid"]))
            if row["country"] != command.country or row["bank"] != command.bank:
                raise BankingError(
                    409, "request_conflict", "A request cannot authorize a different bank"
                )
            if row["state"] == "rejected":
                raise recorded_rejection(row)
            if row["state"] == "creating":
                return self.complete_start(row, credential)
            return self.public_attempt(row, include_link=True)
        bank_list = self.call(credential, "banks", command.country)
        if command.bank not in {item["key"] for item in bank_list}:
            raise BankingError(
                422, "unknown_bank", "Select an available business bank"
            )
        identifier = uuid4()
        row = dict(
            uid=identifier,
            credential_uid=cred_uid,
            actor_uid=actor,
            request_uid=command.request_uid,
            binding_generation=generation,
            country=command.country,
            bank=command.bank,
            expires_at=now() + timedelta(minutes=20),
            state="creating",
            selected=None,
        )
        self.base.transact([insert(Attempt).values(**row)])
        return self.complete_start(row, credential)

    def start_at_provider(self, row, credential):
        identifier = uuid(row["uid"])
        started_at = now()
        lease_until = started_at + timedelta(minutes=2)
        unstarted = update(Attempt).where(
            Attempt.uid == identifier,
            Attempt.state == "creating",
            Attempt.provider_reference.is_(None),
            Attempt.encrypted_url.is_(None),
        )
        lease = unstarted.where(
            Attempt.start_lease_until.is_(None) | (Attempt.start_lease_until <= started_at),
        )
        self.base.transact([guarded(
            lease.values(start_lease_until=lease_until).returning(Attempt.uid),
            "authorization_start_lease",
        )])
        finish = unstarted.where(Attempt.start_lease_until == lease_until)
        try:
            authorization = self.call(
                credential, "start", row["country"], row["bank"], str(row["request_uid"])
            )
        except BankingError as exc:
            values = {"start_lease_until": None}
            failure = exc.provider_failure
            if failure:
                values["provider_failure"] = {
                    "status": exc.status, "code": exc.code, "message": exc.message,
                    "provider": asdict(failure),
                }
                if failure.confirmed_rejection:
                    values["state"] = "rejected"
            self.base.transact([guarded(
                finish.values(**values).returning(Attempt.uid), "consent_attempt",
            )])
            raise
        values = {
            "provider_reference": authorization.reference,
            "encrypted_url": self.seal(authorization.url, "url", identifier),
            "start_lease_until": None,
        }
        self.base.transact([guarded(
            finish.values(**values).returning(Attempt.uid), "consent_attempt",
        )])
        return authorization.url, {**row, **values}

    def complete_start(self, row, credential):
        identifier = uuid(row["uid"])
        if row.get("encrypted_url"):
            url = self.unseal(row["encrypted_url"], "url", identifier)
        else:
            if row.get("provider_reference"):
                raise BankingError(409, "authorization_link_lost", "Cancel this unfinished authorization and start again")
            url, row = self.start_at_provider(row, credential)
        configured_hosts = os.environ.get(provider_env(self.provider, "AUTH_HOSTS"), "")
        hosts = {host.strip().lower() for host in configured_hosts.split(",") if host.strip()}
        hosts.update(self.factory.authorization_hosts)
        hostname = urlsplit(url).hostname
        if hostname not in hosts:
            if hostname and re.fullmatch(r"[a-z0-9.-]+", hostname):
                logger.warning("Unrecognized bank authorization hostname: %s", hostname)
            raise BankingError(
                502,
                "authorization_origin",
                "The bank approval page is temporarily unavailable. Try Connect again.",
            )
        self.base.transact(
            [
                guarded(
                    update(Attempt)
                    .where(
                        Attempt.uid == identifier,
                        Attempt.state == "creating",
                    )
                    .values(state="pending")
                    .returning(Attempt.uid),
                    "consent_attempt",
                )
            ]
        )
        return self.public_attempt({**row, "state": "pending"}, include_link=True)

    def resume(self, actor, identifier):
        row, credential = self.attempt(actor, identifier)
        if row["state"] == "rejected":
            raise recorded_rejection(row)
        if row["state"] == "creating":
            return self.complete_start(row, credential)
        return self.public_attempt(row, include_link=True)

    def public_attempt(self, row, *, include_link=False):
        result = {"uid": row["uid"], "state": row["state"]}
        if row["state"] == "rejected":
            result["error"] = recorded_rejection(row).error_document()
        if include_link and row["state"] == "pending" and instant(row["expires_at"]) > now():
            result["authorization_url"] = self.unseal(row["encrypted_url"], "url", row["uid"])
        if row["state"] == "approved" and row.get("selected"):
            result["approved_source_uid"] = row["selected"]["source_uid"]
        return result

    def consent(self, row, credential):
        if not row["provider_reference"]:
            raise BankingError(
                409,
                "authorization_uncertain",
                "Check the pending bank request before starting over",
            )
        return self.call(credential, "consent", row["provider_reference"], row["country"], row["bank"])

    @staticmethod
    def consent_state(consent):
        if consent.status == "active" and (consent.expires_at is None or consent.expires_at <= now()):
            return "expired"
        return consent.status

    def active_accounts(self, row, credential, *, consent=None):
        if consent is None:
            consent = self.consent(row, credential)
        if self.consent_state(consent) != "active":
            return consent, []
        accounts = self.call(credential, "accounts", row["provider_reference"])
        return consent, [
            account
            for account in accounts
            if account.currency and re.fullmatch(r"[A-Z]{3}", account.currency)
            and not account.ambiguous
            and account.stable_key
            and account.stable_basis in {"iban", "bank_identifier"}
        ]

    def pending(self, actor, company_uid):
        installation, generation = self.base.erp.admit(actor, configure=True)
        self.base.erp.operating_companies(actor, company_uid=company_uid)
        credential = self.store.one(select(Credential.__table__).where(
            *self.scope(installation), Credential.company_uid == company_uid,
        ))
        if credential is None:
            return None
        deadline = now()
        rows = self.store.rows(
            select(Attempt.__table__)
            .where(
                Attempt.credential_uid == uuid(credential["uid"]),
                Attempt.actor_uid == actor,
                Attempt.binding_generation == generation,
                (Attempt.state == "cancelling")
                | (
                    Attempt.state.in_(("creating", "pending", "approved"))
                    & (Attempt.expires_at > deadline)
                )
                | (
                    Attempt.state.in_(("pending", "approved"))
                    & Attempt.provider_reference.is_not(None)
                ),
                ~select(Grant.uid)
                .join(SourceConnection, SourceConnection.uid == Grant.connection_uid)
                .where(Grant.attempt_uid == Attempt.uid, SourceConnection.state != "opening")
                .exists(),
            )
            .order_by(Attempt.expires_at.desc()),
            1,
        )
        if not rows:
            return None
        row = rows[0]
        if row["state"] == "cancelling" or instant(row["expires_at"]) > deadline:
            return self.public_attempt(row, include_link=True)
        # The launch link has timed out. Continue only from the exact saved bank consent.
        consent = self.consent(row, credential)
        if self.consent_state(consent) != "active":
            return None
        if row["state"] == "approved":
            return self.public_attempt(row)
        consent, accounts = self.active_accounts(row, credential, consent=consent)
        return self.public_status(row, consent, accounts)

    def cancel(self, actor, identifier, request_uid):
        row, credential = self.attempt(actor, identifier, admitted=False, unexpired=False, cleanup=True)
        if row["state"] in {"cancelled", "rejected"}:
            return self.public_attempt(row)
        if row["state"] == "creating" and not row["provider_reference"]:
            raise BankingError(
                409,
                "authorization_uncertain",
                "Confirm the bank request outcome in the provider portal",
            )
        if row["state"] != "cancelling":
            self.base.transact(
                [
                    guarded(
                        update(Attempt)
                        .where(
                            Attempt.uid == identifier,
                            Attempt.state.in_(("creating", "pending", "approved")),
                            ~select(Grant.uid).where(Grant.attempt_uid == Attempt.uid).exists(),
                        )
                        .values(state="cancelling", encrypted_url=None)
                        .returning(Attempt.uid),
                        "consent_attempt",
                    ),
                ]
            )
        if row["provider_reference"]:
            self.call(credential, "revoke", row["provider_reference"], str(request_uid))
        self.base.transact(
            [
                guarded(
                    update(Attempt)
                    .where(Attempt.uid == identifier, Attempt.state == "cancelling")
                    .values(state="cancelled")
                    .returning(Attempt.uid),
                    "consent_attempt",
                ),
            ]
        )
        return self.public_attempt({**row, "state": "cancelled"})

    def status(self, actor, identifier):
        row, credential = self.attempt(actor, identifier, unexpired=False)
        if row["state"] in {"cancelled", "cancelling", "rejected"}:
            return self.public_attempt(row)
        if instant(row["expires_at"]) <= now():
            if row["state"] == "creating" or not row["provider_reference"]:
                return {"uid": identifier, "state": "expired"}
            self.base.erp.operating_companies(actor, company_uid=uuid(credential["company_uid"]))
        consent, accounts = self.active_accounts(row, credential)
        return self.public_status(row, consent, accounts)

    def public_status(self, row, consent, accounts):
        state = self.consent_state(consent)
        if state == "pending" and instant(row["expires_at"]) <= now():
            state = "expired"
        if row["selected"]:
            accounts = [
                account
                for account in accounts
                if account.reference == row["selected"]["account_reference"]
            ]
        return {
            "uid": row["uid"],
            "state": state,
            "bank_name": consent.bank_name,
            "accounts": [
                {
                    "key": account.reference,
                    "masked_label": account.masked_identifier,
                    "currency_code": account.currency,
                    "holder_name": account.label,
                    "account_kind": account.account_kind,
                    "holder_type": account.holder_type,
                }
                for account in accounts if state == "active"
            ],
        }

    def link_options(self, actor, identifier):
        row, credential = self.attempt(actor, identifier, unexpired=False)
        if row["state"] not in {"pending", "approved"} or not row["provider_reference"]:
            raise BankingError(409, "provider_consent", "Approve access at your bank first")
        company_uid = uuid(credential["company_uid"])
        installation = uuid(credential["installation_uid"])
        selected = self.base.source(row["selected"]["source_uid"]) if row["selected"] else None
        if selected and (uuid(selected["company_uid"]) != company_uid or uuid(selected["installation_uid"]) != installation):
            raise BankingError(409, "company_scope", "This bank account belongs to another operating company")
        options = self.base.erp.bank_account_options(
            actor, installation, row["binding_generation"], company_uid,
            selected["uid"] if selected else None,
        )
        if selected:
            options["approved_account_key"] = row["selected"]["account_reference"]
            options["approved_account_label"] = public_account_label(selected)
            options["approved_account_currency_code"] = selected["currency_code"]
        return options

    def link(self, actor, identifier, command):
        row, credential = self.attempt(actor, identifier, unexpired=False)
        selected = row["selected"]
        key = command.account_key or (selected["account_reference"] if selected else None)
        if not key:
            raise BankingError(422, "unapproved_account", "Choose a bank account to link")
        account = self.approve(actor, identifier, key)
        source = self.base.source(account["uid"])
        installation = uuid(credential["installation_uid"])
        if uuid(source["installation_uid"]) != installation or uuid(source["company_uid"]) != uuid(credential["company_uid"]):
            raise BankingError(409, "company_scope", "This bank account belongs to another operating company")
        self.base.erp.link_bank_account(
            actor, installation, row["binding_generation"],
            {**account, "account_fingerprint": source["fingerprint"]},
            command.bank_account_uid,
        )
        return self.open(actor, identifier, ConnectionInput(
            binding=BINDING, source_account_uid=uuid(source["uid"]), request_uid=command.request_uid,
        ))

    def approve(self, actor, identifier, account_key):
        row, credential = self.attempt(actor, identifier, unexpired=False)
        if row["state"] not in {"pending", "approved"}:
            raise BankingError(409, "provider_consent", "Start a fresh bank authorization")
        company_uid = uuid(credential["company_uid"])
        self.base.erp.operating_companies(actor, company_uid=company_uid)
        if row["selected"] and row["selected"]["account_reference"] != account_key:
            raise BankingError(409, "request_conflict", "This bank approval already has an account selected")
        consent, accounts = self.active_accounts(row, credential)
        if self.consent_state(consent) != "active":
            raise BankingError(409, "provider_consent", "The bank approval is no longer active")
        account = next((entry for entry in accounts if entry.reference == account_key), None)
        if not account:
            raise BankingError(
                422, "unapproved_account", "Select an authorized bank account"
            )
        installation = uuid(credential["installation_uid"])
        identity = dict(provider=self.provider, provider_mode=credential["mode"],
                        provider_bank=row["bank"], provider_account_key=account.stable_key)
        scope = select(SourceAccount.__table__).where(
            SourceAccount.environment_uid == self.config.scope, SourceAccount.installation_uid == installation,
            SourceAccount.currency_code == account.currency,
        )
        source = self.store.one(scope.filter_by(**identity))
        steps = []
        if source is None:
            legacy = scope.where(SourceAccount.adapter_key == self.factory.adapter_key,
                                 SourceAccount.provider_account_key.is_(None))
            if self.config.legacy_local_key:
                parts = [str(installation), row["bank"], account.currency, account.stable_key]
                if credential["mode"] == "live":
                    parts.insert(0, "live")
                old_id = hmac_digest(self.config.legacy_local_key, canonical(parts), "sha256").hex()
                source = self.store.one(legacy.where(SourceAccount.fingerprint == old_id))
            elif self.store.one(legacy):
                raise BankingError(409, "legacy_account_identity", "An existing bank account could not be matched. Contact your ERP administrator before reconnecting.")
            if source:
                steps.append(guarded(
                    update(SourceAccount).where(SourceAccount.uid == uuid(source["uid"]),
                                                SourceAccount.provider_account_key.is_(None))
                    .values(**identity).returning(SourceAccount.uid), "source_account",
                ))
        if source and uuid(source["company_uid"]) != company_uid:
            raise BankingError(409, "company_scope", "This bank account belongs to another operating company")
        if row["selected"]:
            if not source or uuid(row["selected"]["source_uid"]) != uuid(source["uid"]):
                raise BankingError(409, "source_changed", "The bank account has changed. Start a new bank connection.")
            if steps:
                self.base.transact(steps)
            return self.base.public_account(source)
        if not source:
            suffix = (account.masked_identifier or "")[-4:]
            label = f"Bank account •••• {suffix}" if len(suffix) == 4 and suffix.isalnum() else "Bank account"
            uid = uuid4()
            source = dict(
                uid=uid, environment_uid=self.config.scope, installation_uid=installation,
                company_uid=company_uid, adapter_key=self.factory.adapter_key, currency_code=account.currency,
                fingerprint=uid.hex.zfill(64), masked_label=label, **identity,
            )
            steps.append(insert(SourceAccount).values(**source))
        selected = dict(
            source_uid=str(source["uid"]),
            account_reference=account.reference,
            bank_name=consent.bank_name,
            expires_at=consent.expires_at.isoformat(),
        )
        steps.append(
            guarded(
                update(Attempt)
                .where(Attempt.uid == identifier, Attempt.state == "pending")
                .values(
                    selected=selected,
                    state="approved",
                    encrypted_url=None,
                )
                .returning(Attempt.uid),
                "consent_attempt",
            )
        )
        self.base.transact(steps)
        return self.base.public_account(source)

    def open(self, actor, attempt_uid, command):
        attempt, credential = self.attempt(actor, attempt_uid, unexpired=False)
        selected = attempt["selected"]
        if attempt["state"] != "approved" or not selected or uuid(selected["source_uid"]) != command.source_account_uid:
            raise BankingError(409, "unapproved_account", "Approve this bank account first")
        company_uid = uuid(credential["company_uid"])
        if instant(attempt["expires_at"]) <= now():
            self.base.erp.operating_companies(actor, company_uid=company_uid)
        source = self.base.source(command.source_account_uid)
        if uuid(source["company_uid"]) != company_uid:
            raise BankingError(409, "company_scope", "This bank account belongs to another operating company")
        consent, accounts = self.active_accounts(attempt, credential)
        if self.consent_state(consent) != "active" or selected["account_reference"] not in {entry.reference for entry in accounts}:
            raise BankingError(
                409, "provider_consent", "The approved account is no longer authorized"
            )
        prior = self.store.one(
            select(SourceConnection.__table__).where(
                SourceConnection.source_uid == command.source_account_uid,
                SourceConnection.actor_uid == actor,
            )
        )
        if prior:
            previous = self.base.provider_grant(prior)
            if (
                previous
                and uuid(previous["attempt_uid"]) != attempt_uid
                and not previous["revoked"]
            ):
                raise BankingError(
                    409, "disconnect_pending", "Close the previous bank connection first"
                )

        def prepare(connection):
            existing = self.base.provider_grant(connection)
            if existing:
                if uuid(existing["attempt_uid"]) != attempt_uid:
                    raise BankingError(
                        409, "grant_changed", "A different bank consent opened this grant"
                    )
                return
            self.base.transact(
                [
                    guarded(
                        select(Attempt.uid).where(
                            Attempt.uid == attempt_uid,
                            Attempt.state == "approved",
                        ),
                        "consent_attempt",
                    ),
                    insert(Grant).values(
                        uid=uuid4(),
                        connection_uid=uuid(connection["uid"]),
                        generation=connection["generation"],
                        attempt_uid=attempt_uid,
                        expires_at=consent.expires_at,
                        revoked=False,
                    ),
                ]
            )

        grant = self.base.open(actor, command, prepare_provider=prepare)
        if grant["state"] != "active":
            raise BankingError(409, "provider_consent", "Start a fresh bank connection")
        return {
            **grant,
            "adapter_key": self.factory.adapter_key,
            "masked_label": public_account_label(source),
            "mode": credential["mode"],
        }

    def active(self, actor, identifier):
        connection, source = self.base.connection(actor, identifier)
        grant = self.base.provider_grant(connection)
        if (
            source["adapter_key"] != self.factory.adapter_key
            or not grant
            or grant["revoked"]
            or instant(grant["expires_at"]) <= now()
        ):
            raise BankingError(409, "provider_consent", "Renew the bank account consent")
        attempt, credential = self.attempt(
            actor, uuid(grant["attempt_uid"]), admitted=False, unexpired=False
        )
        return connection, source, grant, attempt, credential

    def close(self, actor, identifier, command):
        connection, _ = self.base.connection(actor, identifier, admit=False)
        active = self.base.provider_grant(connection)
        result = self.base.close(actor, identifier, command)
        if result["state"] != "closed" or not active or active["revoked"]:
            return result
        try:
            attempt, credential = self.attempt(
                actor, uuid(active["attempt_uid"]), admitted=False, unexpired=False, cleanup=True
            )
            self.call(credential, "revoke", attempt["provider_reference"], str(command.request_uid))
        except BankingError:
            return {**result, "state": "closing", "upstream_revocation_pending": True}
        self.base.transact(
            [update(Grant).where(Grant.uid == uuid(active["uid"])).values(revoked=True)]
        )
        return result

    def hash_value(self, value):
        return hmac_digest(self.config.evidence_key, canonical(value), "sha256").hex()

    def sync(self, actor, connection_uid, command):
        connection, source, grant, attempt, credential = self.active(actor, connection_uid)
        scheduled = isinstance(command, ScheduledRead)
        def check_schedule():
            self.base.erp.admit(actor, configure=True)
            if not self.store.one(select(SourceConnection.uid).where(*command.guard())):
                raise BankingError(409, "source_changed", "The automatic sync settings changed")
            if self.consent_state(self.consent(attempt, credential)) != "active":
                raise BankingError(409, "provider_consent", "Renew the bank account consent")
        if scheduled:
            check_schedule()
        reference, account = attempt["provider_reference"], attempt["selected"]["account_reference"]
        grant_uid = uuid(grant["uid"])
        existing = self.store.one(
            select(Run.__table__).where(
                Run.grant_uid == grant_uid, Run.request_uid == command.request_uid
            )
        )
        if existing and (
            str(existing["date_from"]) != str(command.date_from)
            or str(existing["date_through"]) != str(command.date_through)
        ):
            raise BankingError(
                409, "request_conflict", "A sync request cannot change its date window"
            )
        if existing and existing["state"] == "ready":
            return self.public_run(existing)
        if existing and existing["state"] == "staging" and instant(existing["lease_until"]) > now():
            raise BankingError(409, "sync_in_progress", "This bank pull is still running")
        run_uid = uuid(existing["uid"]) if existing else uuid4()
        attempt_uid = uuid4()
        stamp = now()
        state = dict(
            state="staging",
            attempt_uid=attempt_uid,
            lease_until=stamp + timedelta(minutes=30),
            expires_at=stamp + timedelta(days=30),
            diagnostics={},
        )
        if scheduled:
            state.update(window_start=command.start, window_end=command.end)
        if existing:
            self.base.transact(
                [
                    guarded(
                        update(Run)
                        .where(Run.uid == run_uid, Run.attempt_uid == uuid(existing["attempt_uid"]))
                        .values(
                            **state,
                        )
                        .returning(Run.uid),
                        "bank_sync",
                    ),
                    delete(Observation).where(Observation.run_uid == run_uid),
                ]
            )
        else:
            self.base.transact(
                [
                    insert(Run).values(
                        uid=run_uid,
                        grant_uid=grant_uid,
                        request_uid=command.request_uid,
                        date_from=command.date_from,
                        date_through=command.date_through,
                        **state,
                    )
                ]
            )
        lease = (Run.uid == run_uid, Run.attempt_uid == attempt_uid, Run.state == "staging")
        try:
            counts = self.pull(credential, reference, account, source, run_uid, lease, command, grant_uid)
            self.active(actor, connection_uid)
            if scheduled:
                check_schedule()
            checkpoint = self.store.one(
                select(Checkpoint.__table__).where(Checkpoint.grant_uid == grant_uid)
            )
            through = command.date_through
            completed_at = now()
            steps = [
                guarded(
                    update(SourceConnection).where(
                        SourceConnection.uid == connection_uid,
                        SourceConnection.state == "active",
                        SourceConnection.generation == connection["generation"],
                        *(command.guard() if scheduled else ()),
                    ).values(**(command.completion(run_uid) if scheduled else {}), last_synced_at=case(
                        (SourceConnection.last_synced_at > completed_at, SourceConnection.last_synced_at),
                        else_=completed_at,
                    )).returning(SourceConnection.uid),
                    "bank_sync_grant",
                ),
                guarded(
                    update(Run)
                    .where(*lease)
                    .values(state="ready", diagnostics=counts)
                    .returning(Run.uid),
                    "bank_sync",
                ),
            ]
            if checkpoint:
                steps.append(
                    update(Checkpoint)
                    .where(
                        Checkpoint.grant_uid == grant_uid,
                        Checkpoint.booked_through <= through,
                    )
                    .values(completed_run_uid=run_uid, booked_through=through)
                )
            else:
                steps.append(
                    insert(Checkpoint).values(
                        uid=uuid4(),
                        grant_uid=grant_uid,
                        completed_run_uid=run_uid,
                        booked_through=through,
                    )
                )
            self.base.transact(steps)
        except BankingError as exc:
            self.base.transact(
                [update(Run).where(*lease).values(state="failed", diagnostics={"reason": exc.code})]
            )
            raise
        return {"uid": run_uid, "state": "ready", "diagnostics": counts}

    def pull(self, credential, reference, account, source, run, lease, command, grant_uid):
        continuation = None
        row_number = 0
        counts = Counter()
        start = command.date_from
        through = min(command.date_through, start + timedelta(days=30))
        seen = {}
        for _ in range(MAX_PAGES):
            if isinstance(command, ScheduledRead) and not self.store.one(
                select(SourceConnection.uid).where(*command.guard())
            ):
                raise BankingError(409, "source_changed", "The automatic sync settings changed")
            page = self.call(
                credential,
                "transactions",
                reference,
                account,
                start,
                through,
                continuation,
            )
            if page.incomplete or row_number + len(page.observations) > MAX_ROWS:
                raise BankingError(409, "incomplete_pull", "Retry with a smaller date window")
            for group in batched(page.observations, 100, strict=False):
                values = []
                evidence_rows = [self.evidence(source, entry) for entry in group]
                if isinstance(command, ScheduledRead):
                    identities = {identity for identity, _ in evidence_rows if identity and identity not in seen}
                    if identities:
                        previous = (select(Observation.identity, Observation.evidence_sha256)
                            .join(Run, Run.uid == Observation.run_uid)
                            .where(Run.grant_uid == grant_uid, Run.state == "ready",
                                   Observation.identity.in_(identities)).distinct())
                        for prior in self.store.rows(previous, MAX_ROWS):
                            seen.setdefault(prior["identity"], set()).add(prior["evidence_sha256"])
                for identity, evidence in evidence_rows:
                    booked = (evidence.get("transaction") or {}).get("booking_date")
                    if isinstance(command, ScheduledRead) and booked and not (str(start) <= booked <= str(through)):
                        continue
                    evidence_hash = digest(evidence)
                    if isinstance(command, ScheduledRead) and identity:
                        prior = seen.setdefault(identity, set())
                        if evidence_hash in prior:
                            continue
                        if prior and evidence.get("transaction"):
                            evidence = {**evidence, "transaction": {**evidence["transaction"], "correction": "correction"}}
                        prior.add(evidence_hash)
                    row_number += 1
                    counts[evidence.get("diagnostic") or "eligible"] += 1
                    values.append(
                        dict(
                            uid=uuid4(),
                            run_uid=run,
                            position=row_number,
                            identity=identity,
                            evidence_sha256=evidence_hash,
                            payload=evidence,
                        )
                    )
                if not values:
                    continue
                self.base.transact(
                    [
                        guarded(select(Run.uid).where(*lease), "bank_sync"),
                        insert(Observation).values(values),
                    ]
                )
            if page.complete and not page.continuation:
                if through == command.date_through:
                    return dict(counts)
                start = through + timedelta(days=1)
                through = min(command.date_through, start + timedelta(days=30))
                continuation = None
                continue
            if not page.continuation or page.continuation == continuation:
                break
            continuation = page.continuation
        raise BankingError(409, "incomplete_pull", "Retry with a smaller date window")

    def evidence(self, source, entry):
        if not entry.transaction:
            return None, {"diagnostic": entry.diagnostic}
        values = dict(entry.transaction)
        account = values.pop("counterparty_identifier", None)
        if account:
            try:
                values["counterparty_fingerprint"] = self.config.fingerprint(account)
            except ValueError:
                pass
        try:
            transaction = Transaction.model_validate(values)
        except ValidationError:
            return None, {"diagnostic": "invalid_booking"}
        if transaction.currency_code != source["currency_code"]:
            return None, {"diagnostic": "unexpected_currency"}
        identity = self.hash_value([str(source["uid"]), entry.identity]) if entry.identity else None
        return identity, {
            "transaction": transaction.model_dump(mode="json"),
            "diagnostic": entry.diagnostic,
        }

    @staticmethod
    def public_run(row):
        return {key: row[key] for key in ("uid", "state", "diagnostics")}

    def run(self, actor, connection_uid, identifier):
        connection, source, grant, attempt, credential = self.active(actor, connection_uid)
        run = self.store.one(
            select(Run.__table__).where(
                Run.uid == identifier,
                Run.grant_uid == uuid(grant["uid"]),
                Run.state == "ready",
                Run.expires_at > now(),
            )
        )
        if not run:
            raise BankingError(404, "unknown_sync", "The bank pull is incomplete or unavailable")
        context = dict(
            provider=self.provider,
            connection_uid=str(connection_uid),
            run_uid=str(identifier),
            generation=connection["generation"],
            binding_generation=connection["binding_generation"],
            installation_uid=str(source["installation_uid"]),
            attempt_uid=str(run["attempt_uid"]),
        )
        return source, context, attempt, credential

    def scheduled_history(self, actor, connection_uid):
        _, _, grant, _, _ = self.active(actor, connection_uid)
        rows = self.store.rows(
            select(Run.uid, Run.window_start, Run.window_end).where(
                Run.grant_uid == uuid(grant["uid"]), Run.state == "ready",
                Run.window_end.is_not(None), Run.expires_at > now(),
            ).order_by(Run.window_end.desc()), 100,
        )
        return {"items": [{"run_uid": row["uid"], "start": instant(row["window_start"]).isoformat(),
                           "end": instant(row["window_end"]).isoformat()} for row in rows]}

    def preview(self, actor, connection, identifier, cursor, limit):
        _, context, _, _ = self.run(actor, connection, identifier)
        position = 0
        if cursor:
            claim = self.base.unseal(actor, "cursor", cursor)
            if claim["context"] != context:
                raise BankingError(409, "stale_review", "Bank preview changed")
            position = claim["position"]
        rows = self.store.rows(
            select(Observation.__table__)
            .where(
                Observation.run_uid == identifier,
                Observation.position > position,
            )
            .order_by(Observation.position),
            limit + 1,
        )
        items = []
        for row in rows[:limit]:
            eligible = bool(row["identity"])
            data = row["payload"]
            items.append(
                {
                    "row_locator": row["position"],
                    "diagnostic": data.get("diagnostic"),
                    **(data.get("transaction") or {}),
                    "claim_token": self.base.token(
                        actor, "resolve", context, row["position"], row["evidence_sha256"]
                    )
                    if eligible
                    else None,
                    "commit_claim_token": self.base.token(
                        actor, "commit", context, row["position"], row["evidence_sha256"]
                    )
                    if eligible
                    else None,
                }
            )
        return {
            "items": items,
            "next_cursor": self.base.token(actor, "cursor", context, items[-1]["row_locator"])
            if len(rows) > limit
            else None,
        }

    def redeem(self, actor, claim):
        context = claim["context"]
        source, current, attempt, credential = self.run(
            actor, uuid(context["connection_uid"]), uuid(context["run_uid"])
        )
        consent = self.call(
            credential,
            "consent",
            attempt["provider_reference"],
            attempt["country"],
            attempt["bank"],
        )
        if consent.status != "active" or consent.expires_at is None or consent.expires_at <= now():
            raise BankingError(409, "provider_consent", "Renew the bank account consent")
        row = self.store.one(
            select(Observation.__table__).where(
                Observation.run_uid == uuid(context["run_uid"]),
                Observation.position == claim["position"],
            )
        )
        if (
            context != current
            or not row
            or not row["identity"]
            or row["evidence_sha256"] != claim["evidence_sha256"]
        ):
            raise BankingError(409, "stale_review", "Bank review is invalid or expired")
        transaction = row["payload"]["transaction"]
        return {
            **{
                key: context[key]
                for key in (
                    "connection_uid",
                    "generation",
                    "binding_generation",
                    "installation_uid",
                )
            },
            "actor_uid": str(actor),
            "source_account_uid": str(source["uid"]),
            "operating_company_uid": str(source["company_uid"]),
            "adapter_key": self.factory.adapter_key,
            "source_identity": {"kind": "provider_transaction", "digest": row["identity"]},
            "evidence_sha256": digest(transaction),
            "transaction": transaction,
        }
