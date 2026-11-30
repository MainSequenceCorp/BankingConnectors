"""Configured peer transport and governed connector storage."""

import base64
import hashlib
import hmac
import json
import os
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from banking_provider_contracts import ProviderFailure
from erp_connector_base.migrations import require_local_source as require_local
from erp_connector_base.registration import erp_release
from metatables import MetaTable, configure_local_client, get_runtime_status
from metatables.compiled_sql.v1 import compile_sqlalchemy_statement, compile_sqlalchemy_statements

from mainsequence.client import ResourceRelease, User
from mainsequence.client.exceptions import PermissionDeniedError
from mainsequence.client.release_calls import ReleaseRequesterError
from mainsequence.server.fastapi import RequestIdentityError

from .contracts import BINDING
from .models import MODELS, NAMESPACE
from .platform_secret import platform_secret_uid, read_platform_secret

PEER_HEADER = "X-ERP-Connector-Local-Token"
FENCE_PATH = "/api/finance/v1/intake/grant-fences/"
BANK_ACCOUNT_OPTIONS_PATH = f"/api/erp/v1/integrations/{BINDING}/bank-account-options/"
BANK_ACCOUNT_LINK_PATH = f"/api/erp/v1/integrations/{BINDING}/bank-account-link/"
ADMISSION_PATH = f"/api/erp/v1/integrations/{BINDING}/admission/"
ERP_SETUP_TIMEOUT_SECONDS = 25
INACTIVE_WORKFLOW_ERRORS = {
    "integration_not_found": "Banking is still registering with ERP.",
    "integration_disabled": "Banking is switched off in ERP.",
    "module_disabled": "The Finance module is inactive in ERP.",
}
BANK_LINK_ERRORS = {
    "company_currency": "Choose a bank account in your operating company’s currency.",
    "company_scope": "Choose a Finance account for this operating company.",
    "bank_account_unavailable": "This Finance account is unavailable. Choose another account.",
    "mapping_conflict": "This bank account already has a Finance account. Check the saved link and try again.",
    "confirm_account_mapping": "Choose an existing Finance account to link.",
}


class BankingError(Exception):
    def __init__(self, status, code, message, *, provider_failure: ProviderFailure | None = None, details=None):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message
        self.provider_failure = provider_failure
        self.details = details or {}

    def error_document(self):
        error = {"code": self.code, "message": self.message, **self.details}
        failure = self.provider_failure
        if failure:
            if failure.code:
                error["provider_code"] = failure.code
            if failure.request_id:
                error["provider_request_id"] = failure.request_id
            if failure.confirmed_rejection:
                error["authorization_outcome"] = "rejected"
        return error


def uuid(value):
    return UUID(str(value))


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def loopback_origin(raw):
    value = urlsplit(raw)
    if (
        value.scheme != "http"
        or value.hostname not in {"127.0.0.1", "localhost", "::1"}
        or not value.port
        or value.username
        or value.password
        or value.path not in {"", "/"}
        or value.query
        or value.fragment
    ):
        raise ValueError("Require a configured loopback origin")
    return value.geturl().rstrip("/")


@dataclass(frozen=True)
class Config:
    scope: UUID
    source: UUID
    erp_release: UUID
    erp_workload: UUID
    local_origin: str | None
    peer_token: str | None = field(repr=False)
    seal_key: bytes = field(repr=False)
    legacy_local_key: bytes | None = field(default=None, repr=False)

    @property
    def evidence_key(self):
        # Preserve existing local transaction and counterparty matches across upgrades.
        return self.legacy_local_key or hmac.digest(self.seal_key, b"banking-evidence-v1", "sha256")

    @classmethod
    def load(cls, *, local):
        def key(name):
            encoded = os.environ.get(name)
            if not encoded and not local:
                encoded = read_platform_secret(platform_secret_uid(name), name)
            if not encoded:
                raise ValueError(f"Banking requires {name}")
            result = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
            if len(result) != 32:
                raise RuntimeError("Banking keys must encode exactly 32 bytes")
            return result

        if local:
            configure_local_client()
        token = os.environ.get("ERP_BANKING_LOCAL_TOKEN") if local else None
        if local and (
            not token
            or len(token) < 32
            or os.environ.get("MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID")
        ):
            raise RuntimeError("Explicit local banking peer authentication is required")
        source = os.environ.get("BANKING_METATABLES_SOURCE_UID")
        release = os.environ.get("ERP_BANKING_ERP_RELEASE_UID")
        workload = os.environ.get("ERP_BANKING_ERP_WORKLOAD_UID")
        if not local:
            if not source:
                status = get_runtime_status()
                bootstrap = status.get("bootstrap") or {}
                if status.get("local_mode") is not False or not bootstrap.get("active") or bootstrap.get("status") != "ready":
                    raise RuntimeError("Banking requires its active hosted DataSource")
                source = (status.get("data_source") or {}).get("uid")
            if not release or not workload:
                peer = erp_release(os.environ["MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID"])
                if (release and release != peer.uid) or (workload and workload != peer.workload_user_uid):
                    raise RuntimeError("ERP peer configuration does not match the hosted release")
                release, workload = peer.uid, peer.workload_user_uid
        config = cls(
            uuid(
                os.environ[
                    "ERP_USER_PREFERENCES_LOCAL_SCOPE_UID"
                    if local
                    else "MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID"
                ]
            ),
            uuid(source),
            uuid(release),
            uuid(workload),
            loopback_origin(os.environ["ERP_BANKING_ERP_LOCAL_ORIGIN"]) if local else None,
            token,
            key("BANKING_CLAIM_KEY"),
            key("BANKING_ACCOUNT_KEY") if local and os.environ.get("BANKING_ACCOUNT_KEY") else None,
        )
        if local:
            require_local(config.source)
        return config

    def fingerprint(self, identifier):
        normalized = "".join(identifier.split()).upper()
        if not normalized.isascii() or not normalized.isalnum() or not 10 <= len(normalized) <= 80:
            raise ValueError("Invalid account identifier")
        return hmac.digest(self.evidence_key, normalized.encode(), "sha256").hex()


class ERP:
    def __init__(self, config):
        self.config = config

    @staticmethod
    def acts_for_requester(route, payload):
        if route == FENCE_PATH and payload.get("action") == "close":
            return False
        try:
            caller = User.get_logged_user()
        except RequestIdentityError:
            return False
        return str(caller.uid) == str(payload.get("actor_uid"))

    def post(self, route, payload, *, origin=None, release=None, timeout=8):
        try:
            if self.config.local_origin:
                with httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False) as client:
                    response = client.post(
                        loopback_origin(origin or self.config.local_origin) + route,
                        json=payload,
                        headers={PEER_HEADER: self.config.peer_token},
                    )
            else:
                response = ResourceRelease.by_uid(release or self.config.erp_release).request(
                    "POST",
                    route,
                    json=payload,
                    timeout=timeout,
                    ready_timeout=30,
                    idempotent=True,
                    act_for_requester=self.acts_for_requester(route, payload),
                    allow_redirects=False,
                )
            if route == FENCE_PATH and response.status_code == 409:
                try:
                    code = response.json()["error"]["code"]
                except (KeyError, TypeError, ValueError):
                    code = None
                if code == "unmapped_account":
                    raise BankingError(409, code, "Create or map the bank account in Finance before finishing this connection")
            if route in {BANK_ACCOUNT_OPTIONS_PATH, BANK_ACCOUNT_LINK_PATH} and response.status_code in {403, 404, 409, 422}:
                try:
                    code = response.json()["error"]["code"]
                except (KeyError, TypeError, ValueError):
                    code = None
                if code in BANK_LINK_ERRORS:
                    raise BankingError(response.status_code, code, BANK_LINK_ERRORS[code])
            if response.status_code in {401, 403, 404, 409, 422}:
                if route == ADMISSION_PATH and response.status_code in {403, 404}:
                    try:
                        code = response.json()["error"]["code"]
                    except (KeyError, TypeError, ValueError):
                        code = None
                    if isinstance(code, str) and code in INACTIVE_WORKFLOW_ERRORS:
                        raise BankingError(
                            response.status_code, code, INACTIVE_WORKFLOW_ERRORS[code]
                        )
                raise BankingError(
                    response.status_code, "erp_admission", "ERP denied this banking action"
                )
            if response.status_code != 200:
                raise ValueError
            return response.json()
        except BankingError:
            raise
        except (PermissionDeniedError, ReleaseRequesterError) as exc:
            raise BankingError(403, "erp_admission", "ERP denied this banking action") from exc
        except Exception as exc:
            raise BankingError(
                503, "erp_unavailable", "ERP banking authorization is unavailable"
            ) from exc

    def finance(self, method, path, actor, *, payload=None, scheduled=False):
        """Call only the fixed Finance namespace, preserving its reviewed conflict codes."""
        route = "/api/finance/v1" + path
        try:
            options = {} if payload is None else {"json": payload}
            if self.config.local_origin:
                with httpx.Client(timeout=12, trust_env=False, follow_redirects=False) as client:
                    response = client.request(
                        method, self.config.local_origin + route,
                        headers={PEER_HEADER: self.config.peer_token}, **options,
                    )
            else:
                requester = None if scheduled else (User.get_requester() or User.get_logged_user())
                if not scheduled and (not requester or uuid(requester.uid) != actor):
                    raise BankingError(403, "finance_denied", "Finance requires a verified Banking requester")
                response = ResourceRelease.by_uid(self.config.erp_release).request(
                    method, route, timeout=12, ready_timeout=15, idempotent=method == "GET",
                    act_for_requester=not scheduled,
                    allow_redirects=False, **options,
                )
            if response.status_code == 200:
                data = response.json()
                if isinstance(data, dict):
                    return data
            if response.status_code in {401, 403, 404, 409, 422}:
                data = response.json().get("error") or {}
                code = data.get("code") or "finance_denied"
                details = {
                    key: data[key] for key in ("movement_uid", "movement_version", "candidates")
                    if key in data
                }
                raise BankingError(response.status_code, code, "Finance could not accept this banking action", details=details)
        except BankingError:
            raise
        except (PermissionDeniedError, ReleaseRequesterError, RequestIdentityError) as exc:
            raise BankingError(403, "finance_denied", "Finance denied this banking action") from exc
        except Exception as exc:
            raise BankingError(503, "finance_unavailable", "Finance could not confirm the result. Retry to check it.") from exc
        raise BankingError(503, "finance_unavailable", "Finance could not confirm the result. Retry to check it.")

    def admit(self, actor, *, configure=False):
        data = self.post(
            ADMISSION_PATH,
            {"actor_uid": str(actor), **({"operation": "configure"} if configure else {})},
            timeout=ERP_SETUP_TIMEOUT_SECONDS,
        )
        if (
            data.get("binding") != BINDING
            or data.get("environment_uid") != str(self.config.scope)
            or type(data.get("binding_generation")) is not int
            or data["binding_generation"] < 1
        ):
            raise BankingError(403, "binding_mismatch", "ERP returned an invalid banking binding")
        return uuid(data["installation_uid"]), data["binding_generation"]

    def configuration_access(self, actor):
        can_read = False
        try:
            self.admit(actor)
            can_read = True
            self.admit(actor, configure=True)
        except BankingError as exc:
            if exc.code in INACTIVE_WORKFLOW_ERRORS:
                return {"can_read": False, "can_configure": False, "erp_status": "inactive"}
            if exc.code == "erp_unavailable":
                return {"can_read": False, "can_configure": False, "erp_status": "unavailable"}
            if exc.status == 403:
                return {"can_read": can_read, "can_configure": False, "erp_status": "restricted"}
            raise
        return {"can_read": True, "can_configure": True, "erp_status": "ready"}

    def operating_companies(self, actor, *, company_uid=None, page_index=0):
        payload = {"actor_uid": str(actor), "page_index": page_index}
        if company_uid is not None:
            payload["operating_company_uid"] = str(company_uid)
        return self.post(
            f"/api/erp/v1/integrations/{BINDING}/operating-companies/",
            payload,
            timeout=ERP_SETUP_TIMEOUT_SECONDS,
        )

    def deliver(self, actor, installation, generation, items):
        from fastapi.encoders import jsonable_encoder

        return self.post(f"/api/erp/v1/integrations/{BINDING}/evidence/", {
            "actor_uid": str(actor), "installation_uid": str(installation),
            "binding_generation": generation, "items": jsonable_encoder(items),
        })

    def bank_account_options(self, actor, installation, generation, company_uid, source_uid):
        return self.post(BANK_ACCOUNT_OPTIONS_PATH, {
            "actor_uid": str(actor), "installation_uid": str(installation),
            "binding_generation": generation, "operating_company_uid": str(company_uid),
            "source_account_uid": str(source_uid) if source_uid is not None else None,
        })

    def link_bank_account(self, actor, installation, generation, source, bank_account_uid):
        from fastapi.encoders import jsonable_encoder

        return self.post(BANK_ACCOUNT_LINK_PATH, jsonable_encoder({
            "actor_uid": actor, "installation_uid": installation, "binding_generation": generation,
            "source": source, "bank_account_uid": bank_account_uid,
        }))

    def fence(self, connection, source, action):
        document = self.post(
            FENCE_PATH,
            {
                "binding": BINDING,
                "action": action,
                "actor_uid": str(connection["actor_uid"]),
                "connection_uid": str(connection["uid"]),
                "installation_uid": str(source["installation_uid"]),
                "source_account_uid": str(source["uid"]),
                "generation": connection["generation"],
                "binding_generation": connection["binding_generation"],
                "operation_uid": str(
                    connection["close_request_uid" if action == "close" else "open_request_uid"]
                ),
            },
            origin=connection["destination_origin"],
            release=connection["destination_uid"],
        )
        if document.get("state") != ("closed" if action == "close" else "open"):
            raise BankingError(409, "grant_closed", "Finance did not acknowledge the bank connection")


class Store:
    def __init__(self, config):
        self.config = config
        expected = {model.__metatable_identifier__ for model in MODELS}
        tables = MetaTable.filter(identifier__in=list(expected), provisioning_status="active")
        if {table.identifier for table in tables} != expected or any(
            str(table.data_source_uid) != str(config.source)
            or table.migration_namespace != NAMESPACE
            for table in tables
        ):
            raise RuntimeError("BankingConnectors tables do not match the configured DataSource")

    def rows(self, query, limit=1):
        return MetaTable.execute_operation(
            compile_sqlalchemy_statement(
                query.limit(limit),
                operation="select",
                data_source_uid=self.config.source,
                limits={"max_rows": limit, "statement_timeout_ms": 10000},
            )
        )["rows"]

    def one(self, query):
        return next(iter(self.rows(query)), None)

    def write(self, statements):
        if self.config.local_origin:
            require_local(self.config.source)
        return MetaTable.execute_transaction(
            compile_sqlalchemy_statements(
                statements,
                operation="update",
                data_source_uid=self.config.source,
                limits={"max_rows": 100, "statement_timeout_ms": 10000},
            )
        )
