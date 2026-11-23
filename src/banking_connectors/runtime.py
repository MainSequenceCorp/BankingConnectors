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
from erp_connector_base.migrations import require_local_source as require_local
from metatables import MetaTable, configure_local_client
from metatables.compiled_sql.v1 import compile_sqlalchemy_statement, compile_sqlalchemy_statements

from mainsequence.client import ResourceRelease

from .contracts import BINDING
from .models import MODELS, NAMESPACE

PEER_HEADER = "X-ERP-Connector-Local-Token"
FENCE_PATH = "/api/finance/v1/intake/grant-fences/"


class BankingError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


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
    account_key: bytes = field(repr=False)

    @classmethod
    def load(cls, *, local):
        def key(name):
            encoded = os.environ[name]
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
        config = cls(
            uuid(
                os.environ[
                    "ERP_USER_PREFERENCES_LOCAL_SCOPE_UID"
                    if local
                    else "MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID"
                ]
            ),
            uuid(os.environ["BANKING_METATABLES_SOURCE_UID"]),
            uuid(os.environ["ERP_BANKING_ERP_RELEASE_UID"]),
            uuid(os.environ["ERP_BANKING_ERP_WORKLOAD_UID"]),
            loopback_origin(os.environ["ERP_BANKING_ERP_LOCAL_ORIGIN"]) if local else None,
            token,
            key("BANKING_CLAIM_KEY"),
            key("BANKING_ACCOUNT_KEY"),
        )
        if local:
            require_local(config.source)
        return config

    def fingerprint(self, identifier):
        normalized = "".join(identifier.split()).upper()
        if not normalized.isascii() or not normalized.isalnum() or not 10 <= len(normalized) <= 80:
            raise ValueError("Invalid account identifier")
        return hmac.digest(self.account_key, normalized.encode(), "sha256").hex()


class ERP:
    def __init__(self, config):
        self.config = config

    def post(self, route, payload, *, origin=None, release=None):
        try:
            if self.config.local_origin:
                with httpx.Client(timeout=8, trust_env=False, follow_redirects=False) as client:
                    response = client.post(
                        loopback_origin(origin or self.config.local_origin) + route,
                        json=payload,
                        headers={PEER_HEADER: self.config.peer_token},
                    )
            else:
                response = ResourceRelease.get(pk=str(release or self.config.erp_release)).request(
                    "POST",
                    route,
                    json=payload,
                    timeout=8,
                    ready_timeout=10,
                    idempotent=True,
                    allow_redirects=False,
                )
            if response.status_code in {401, 403, 404, 409, 422}:
                raise BankingError(
                    response.status_code, "erp_admission", "ERP denied this banking action"
                )
            if response.status_code != 200:
                raise ValueError
            return response.json()
        except BankingError:
            raise
        except Exception as exc:
            raise BankingError(
                503, "erp_unavailable", "ERP banking authorization is unavailable"
            ) from exc

    def admit(self, actor, *, configure=False):
        data = self.post(
            f"/api/erp/v1/integrations/{BINDING}/admission/",
            {"actor_uid": str(actor), **({"operation": "configure"} if configure else {})},
        )
        if (
            data.get("binding") != BINDING
            or data.get("environment_uid") != str(self.config.scope)
            or type(data.get("binding_generation")) is not int
            or data["binding_generation"] < 1
        ):
            raise BankingError(403, "binding_mismatch", "ERP returned an invalid banking binding")
        return uuid(data["installation_uid"]), data["binding_generation"]

    def operating_companies(self, actor, *, company_uid=None, page_index=0):
        payload = {"actor_uid": str(actor), "page_index": page_index}
        if company_uid is not None:
            payload["operating_company_uid"] = str(company_uid)
        return self.post(f"/api/erp/v1/integrations/{BINDING}/operating-companies/", payload)

    def deliver(self, actor, installation, generation, items):
        from fastapi.encoders import jsonable_encoder

        return self.post(f"/api/erp/v1/integrations/{BINDING}/evidence/", {
            "actor_uid": str(actor), "installation_uid": str(installation),
            "binding_generation": generation, "items": jsonable_encoder(items),
        })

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
            raise BankingError(409, "grant_closed", "Finance did not acknowledge the file grant")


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
