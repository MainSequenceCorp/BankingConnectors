"""Optional live providers, consent grants and restartable local evidence pulls."""

import base64
import os
import re
from collections import Counter
from datetime import date, timedelta
from hashlib import sha256
from hmac import digest as hmac_digest
from importlib.metadata import entry_points
from itertools import batched
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from pydantic import ValidationError
from sqlalchemy import delete, insert, select, update

from .contracts import Transaction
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
from .runtime import BankingError, canonical, digest, loopback_origin, uuid
from .service import guarded, instant, now

GROUP = "banking_connectors.providers"
MAX_PAGES = 60
MAX_ROWS = 10_000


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


def sandbox_key(factory):
    if key_path := os.environ.get(provider_env(factory.key, "SANDBOX_KEY_FILE")):
        return Path(key_path).read_text().strip()
    if value := os.environ.get(factory.sandbox_key_env):
        return value.strip()
    dotenv = Path(".env")
    if dotenv.is_file():
        for line in reversed(dotenv.read_text().splitlines()):
            match = re.match(
                r"^\s*(?:export\s+)?" + re.escape(factory.sandbox_key_env) + r"\s*=\s*(.*)$", line
            )
            if match:
                return match[1].strip().strip("'").strip('"')
    return ""


def configured_providers(local):
    if not local:
        return {}
    return {
        key: factory
        for key, factory in installed_providers().items()
        if os.environ.get(provider_env(key, "SANDBOX_KEY_FILE")) or sandbox_key(factory)
    }


def provider_call(call, *args):
    from banking_provider_contracts import ProviderError

    try:
        return call(*args)
    except ProviderError as exc:
        raise BankingError(exc.status, exc.code, str(exc)) from exc


class ProviderService:
    def __init__(self, base, provider, factory):
        self.base, self.provider, self.factory = base, provider, factory
        self.store, self.config = base.store, base.config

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

    def scope(self, installation=None):
        rules = [
            Credential.environment_uid == self.config.scope,
            Credential.provider == self.provider,
            Credential.mode == "sandbox",
        ]
        if installation is not None:
            rules.append(Credential.installation_uid == installation)
        return rules

    def credential(self, installation, company_uid):
        query = select(Credential.__table__).where(*self.scope(installation), Credential.company_uid == company_uid)
        row = self.store.one(query)
        if row:
            return row
        try:
            key = sandbox_key(self.factory)
        except (OSError, KeyError) as exc:
            raise BankingError(
                503, "provider_key_missing", "Configure the sandbox key file"
            ) from exc
        if not self.factory.valid_sandbox_key(key):
            raise BankingError(
                422, "provider_key_invalid", "Configure a valid provider sandbox key"
            )
        identifier = uuid4()
        values = {
            "uid": identifier,
            "environment_uid": self.config.scope,
            "installation_uid": installation,
            "company_uid": company_uid,
            "provider": self.provider,
            "mode": "sandbox",
            "key_id": sha256(self.config.seal_key).hexdigest(),
            "encrypted_key": self.seal(key, "credential", identifier),
        }
        self.base.transact([insert(Credential).values(**values)])
        return self.store.one(query)

    def call(self, credential, method, *args):
        key = self.unseal(credential["encrypted_key"], "credential", credential["uid"])
        fixture = os.environ.get(provider_env(self.provider, "FIXTURE_ORIGIN"))
        if fixture:
            with httpx.Client(
                base_url=loopback_origin(fixture), timeout=15, trust_env=False
            ) as client:
                return provider_call(getattr(self.factory(key, client=client), method), *args)
        return provider_call(getattr(self.factory(key), method), *args)

    def banks(self, actor, company_uid, country):
        installation, _ = self.base.erp.admit(actor, configure=True)
        self.base.erp.operating_companies(actor, company_uid=company_uid)
        return self.call(self.credential(installation, company_uid), "banks", country)

    def attempt(self, actor, identifier, *, admitted=True, unexpired=True):
        row = self.store.one(
            select(Attempt.__table__).where(Attempt.uid == identifier, Attempt.actor_uid == actor)
        )
        if not row:
            raise BankingError(404, "unknown_attempt", "Bank authorization is unavailable")
        rules = self.scope()
        if admitted:
            installation, generation = self.base.erp.admit(actor, configure=True)
            rules = self.scope(installation)
            if generation != row["binding_generation"]:
                raise BankingError(409, "grant_changed", "The bank workflow changed")
        credential = self.store.one(
            select(Credential.__table__).where(
                Credential.uid == uuid(row["credential_uid"]), *rules
            )
        )
        if not credential or (unexpired and instant(row["expires_at"]) <= now()):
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
            if row["state"] == "creating":
                return self.complete_start(row, credential)
            return self.public_attempt(row, include_link=True)
        bank_list = self.call(credential, "banks", command.country)
        if command.bank not in {item["key"] for item in bank_list}:
            raise BankingError(
                422, "unknown_bank", "Select a bank from the sandbox business catalogue"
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

    def complete_start(self, row, credential):
        identifier = uuid(row["uid"])
        authorization = self.call(
            credential, "start", row["country"], row["bank"], str(row["request_uid"])
        )
        self.base.transact(
            [
                guarded(
                    update(Attempt)
                    .where(
                        Attempt.uid == identifier,
                        Attempt.state == "creating",
                    )
                    .values(provider_reference=authorization.reference)
                    .returning(Attempt.uid),
                    "consent_attempt",
                ),
            ]
        )
        configured_hosts = os.environ.get(provider_env(self.provider, "AUTH_HOSTS"), "")
        hosts = {host.strip().lower() for host in configured_hosts.split(",") if host.strip()}
        hosts.update(self.factory.authorization_hosts)
        if urlsplit(authorization.url).hostname not in hosts:
            raise BankingError(
                502,
                "authorization_origin",
                "The bank authorization host requires local configuration",
            )
        values = dict(
            provider_reference=authorization.reference,
            encrypted_url=self.seal(authorization.url, "url", identifier),
            state="pending",
        )
        self.base.transact(
            [
                guarded(
                    update(Attempt)
                    .where(
                        Attempt.uid == identifier,
                        Attempt.state == "creating",
                    )
                    .values(**values)
                    .returning(Attempt.uid),
                    "consent_attempt",
                )
            ]
        )
        return self.public_attempt({**row, **values}, include_link=True)

    def public_attempt(self, row, *, include_link=False):
        result = {"uid": row["uid"], "state": row["state"]}
        if include_link and row["state"] == "pending":
            result["authorization_url"] = self.unseal(row["encrypted_url"], "url", row["uid"])
        return result

    def active_accounts(self, row, credential):
        if not row["provider_reference"]:
            raise BankingError(
                409,
                "authorization_uncertain",
                "Check the pending bank request before starting over",
            )
        reference = row["provider_reference"]
        consent = self.call(credential, "consent", reference, row["country"], row["bank"])
        if consent.status != "active":
            return consent, []
        if consent.expires_at is None or consent.expires_at <= now():
            raise BankingError(409, "provider_consent", "Bank consent has expired")
        accounts = self.call(credential, "accounts", reference)
        return consent, [
            account
            for account in accounts
            if account.currency == "EUR"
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
        rows = self.store.rows(
            select(Attempt.__table__)
            .where(
                Attempt.credential_uid == uuid(credential["uid"]),
                Attempt.actor_uid == actor,
                Attempt.binding_generation == generation,
                (Attempt.state == "cancelling")
                | (
                    Attempt.state.in_(("creating", "pending", "approved"))
                    & (Attempt.expires_at > now())
                ),
                ~select(Grant.uid).where(Grant.attempt_uid == Attempt.uid).exists(),
            )
            .order_by(Attempt.expires_at.desc()),
            1,
        )
        return self.public_attempt(rows[0], include_link=True) if rows else None

    def cancel(self, actor, identifier, request_uid):
        row, credential = self.attempt(actor, identifier, admitted=False, unexpired=False)
        if row["state"] == "cancelled":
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
        row, credential = self.attempt(actor, identifier)
        if row["state"] in {"cancelled", "cancelling"}:
            return self.public_attempt(row)
        consent, accounts = self.active_accounts(row, credential)
        if row["selected"]:
            accounts = [
                account
                for account in accounts
                if account.reference == row["selected"]["account_reference"]
            ]
        return {
            "uid": identifier,
            "state": consent.status,
            "accounts": [
                {
                    "key": account.reference,
                    "masked_label": account.masked_identifier,
                    "currency_code": account.currency,
                }
                for account in accounts
            ],
        }

    def approve(self, actor, identifier, account_key):
        row, credential = self.attempt(actor, identifier)
        company_uid = uuid(credential["company_uid"])
        self.base.erp.operating_companies(actor, company_uid=company_uid)
        if row["selected"]:
            if row["selected"]["account_reference"] != account_key:
                raise BankingError(
                    409, "request_conflict", "This consent already has an approved account"
                )
            source = self.base.source(row["selected"]["source_uid"])
            if uuid(source["company_uid"]) != company_uid:
                raise BankingError(409, "company_scope", "This bank account belongs to another operating company")
            return self.base.public_account(source)
        consent, accounts = self.active_accounts(row, credential)
        account = next((entry for entry in accounts if entry.reference == account_key), None)
        if not account:
            raise BankingError(
                422, "unapproved_account", "Select a verified EUR business bank account"
            )
        installation = uuid(credential["installation_uid"])
        fingerprint = self.hash_value(
            [str(installation), row["bank"], account.currency, account.stable_key]
        )
        source = self.store.one(
            select(SourceAccount.__table__).where(
                SourceAccount.installation_uid == installation,
                SourceAccount.adapter_key == self.factory.adapter_key,
                SourceAccount.fingerprint == fingerprint,
            )
        )
        steps = []
        if not source:
            suffix = (account.masked_identifier or "")[-4:]
            label = (
                f"{self.factory.label} •••• {suffix}" if suffix.isalnum() else self.factory.label
            )
            source = dict(
                uid=uuid4(),
                environment_uid=self.config.scope,
                installation_uid=installation,
                company_uid=company_uid,
                adapter_key=self.factory.adapter_key,
                fingerprint=fingerprint,
                masked_label=label,
                currency_code=account.currency,
            )
            steps.append(insert(SourceAccount).values(**source))
        elif uuid(source["company_uid"]) != company_uid:
            raise BankingError(409, "company_scope", "This bank account belongs to another operating company")
        selected = dict(
            source_uid=str(source["uid"]),
            account_reference=account.reference,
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
        attempt, credential = self.attempt(actor, attempt_uid)
        selected = attempt["selected"]
        if not selected or uuid(selected["source_uid"]) != command.source_account_uid:
            raise BankingError(409, "unapproved_account", "Approve this bank account first")
        source = self.base.source(command.source_account_uid)
        if uuid(source["company_uid"]) != uuid(credential["company_uid"]):
            raise BankingError(409, "company_scope", "This bank account belongs to another operating company")
        consent, accounts = self.active_accounts(attempt, credential)
        if selected["account_reference"] not in {entry.reference for entry in accounts}:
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
            "masked_label": source["masked_label"],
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
        return connection, source, grant

    def close(self, actor, identifier, command):
        connection, _ = self.base.connection(actor, identifier, admit=False)
        active = self.base.provider_grant(connection)
        result = self.base.close(actor, identifier, command)
        if result["state"] != "closed" or not active or active["revoked"]:
            return result
        attempt, credential = self.attempt(
            actor, uuid(active["attempt_uid"]), admitted=False, unexpired=False
        )
        try:
            self.call(credential, "revoke", attempt["provider_reference"], str(command.request_uid))
        except BankingError:
            return {**result, "state": "closing", "upstream_revocation_pending": True}
        self.base.transact(
            [update(Grant).where(Grant.uid == uuid(active["uid"])).values(revoked=True)]
        )
        return result

    def hash_value(self, value):
        return hmac_digest(self.config.account_key, canonical(value), "sha256").hex()

    def sync(self, actor, connection_uid, command):
        connection, source, grant = self.active(actor, connection_uid)
        attempt, credential = self.attempt(
            actor, uuid(grant["attempt_uid"]), admitted=False, unexpired=False
        )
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
            counts = self.pull(credential, reference, account, source, run_uid, lease, command)
            self.active(actor, connection_uid)
            checkpoint = self.store.one(
                select(Checkpoint.__table__).where(Checkpoint.grant_uid == grant_uid)
            )
            through = command.date_through
            steps = [
                guarded(
                    select(SourceConnection.uid).where(
                        SourceConnection.uid == connection_uid,
                        SourceConnection.state == "active",
                        SourceConnection.generation == connection["generation"],
                    ),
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

    def pull(self, credential, reference, account, source, run, lease, command):
        continuation = None
        row_number = 0
        counts = Counter()
        for _ in range(MAX_PAGES):
            page = self.call(
                credential,
                "transactions",
                reference,
                account,
                command.date_from,
                command.date_through,
                continuation,
            )
            if page.incomplete or row_number + len(page.observations) > MAX_ROWS:
                raise BankingError(409, "incomplete_pull", "Retry with a smaller date window")
            for group in batched(page.observations, 100, strict=False):
                values = []
                for entry in group:
                    row_number += 1
                    identity, evidence = self.evidence(source, entry)
                    counts[evidence.get("diagnostic") or "eligible"] += 1
                    values.append(
                        dict(
                            uid=uuid4(),
                            run_uid=run,
                            position=row_number,
                            identity=identity,
                            evidence_sha256=digest(evidence),
                            payload=evidence,
                        )
                    )
                self.base.transact(
                    [
                        guarded(select(Run.uid).where(*lease), "bank_sync"),
                        insert(Observation).values(values),
                    ]
                )
            if page.complete and not page.continuation:
                return dict(counts)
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
        connection, source, grant = self.active(actor, connection_uid)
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
        return source, context

    def preview(self, actor, connection, identifier, cursor, limit):
        _, context = self.run(actor, connection, identifier)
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
        source, current = self.run(actor, uuid(context["connection_uid"]), uuid(context["run_uid"]))
        connection, _ = self.base.connection(actor, uuid(context["connection_uid"]))
        grant = self.base.provider_grant(connection)
        attempt, credential = self.attempt(
            actor,
            uuid(grant["attempt_uid"]),
            admitted=False,
            unexpired=False,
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
