"""Durable source grants, statement staging, and review evidence."""

import base64
import json
import os
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from itertools import batched
from time import time
from uuid import uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from metatables import MetaTableTransactionGuardError
from metatables.compiled_sql.v1 import GuardedStatement
from sqlalchemy import delete, insert, select, update

from .adapters.registry import ADAPTERS, MAX_BYTES, InvalidExport
from .contracts import BINDING
from .models import (
    ProviderGrant,
    ProviderObservation,
    ProviderRun,
    SourceAccount,
    SourceConnection,
    StatementEntry,
    StatementImport,
)
from .runtime import BankingError, canonical, digest, uuid


def now():
    return datetime.now(UTC)


def instant(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def guarded(query, label):
    return GuardedStatement(query, expect_rows=1, label=label)


class Service:
    def __init__(self, config, store, erp):
        self.config, self.store, self.erp = config, store, erp
        self.cipher = AESGCM(config.seal_key)

    def transact(self, steps):
        try:
            self.store.write(steps)
        except MetaTableTransactionGuardError as exc:
            raise BankingError(
                409, "source_changed", "Banking state changed. Reload and retry."
            ) from exc

    def accounts(self, actor):
        installation, _ = self.erp.admit(actor)
        rows = self.store.rows(
            select(SourceAccount.__table__)
            .where(
                SourceAccount.environment_uid == self.config.scope,
                SourceAccount.installation_uid == installation,
            )
            .order_by(SourceAccount.masked_label),
            100,
        )
        return [self.public_account(row) for row in rows]

    def public_account(self, row):
        return {
            key: row[key]
            for key in ("uid", "company_uid", "adapter_key", "masked_label", "currency_code")
        }

    def create_account(self, actor, command):
        installation, _ = self.erp.admit(actor, configure=True)
        if command.adapter_key not in ADAPTERS:
            raise BankingError(
                422,
                "source_unavailable",
                "Select an available file adapter",
            )
        self.erp.operating_companies(actor, company_uid=command.operating_company_uid)
        try:
            fingerprint = self.config.fingerprint(command.account_identifier)
        except ValueError as exc:
            raise BankingError(
                422, "invalid_account", "The source account identifier is invalid"
            ) from exc
        if (
            command.account_identifier[-4:] == command.label
            or "".join(command.account_identifier.split()).upper()
            in "".join(command.label.split()).upper()
        ):
            raise BankingError(
                422, "invalid_label", "Use a name that does not contain the bank account identifier"
            )
        query = select(SourceAccount.__table__).where(
            SourceAccount.environment_uid == self.config.scope,
            SourceAccount.installation_uid == installation,
            SourceAccount.adapter_key == command.adapter_key,
            SourceAccount.fingerprint == fingerprint,
        )
        row = self.store.one(query)
        if not row:
            values = dict(
                uid=uuid4(),
                environment_uid=self.config.scope,
                installation_uid=installation,
                company_uid=command.operating_company_uid,
                adapter_key=command.adapter_key,
                fingerprint=fingerprint,
                masked_label=f"{command.label} •••• {command.account_identifier[-4:]}",
                currency_code=command.currency_code,
            )
            self.transact([insert(SourceAccount).values(**values)])
            row = values
        if uuid(row["company_uid"]) != command.operating_company_uid:
            raise BankingError(409, "company_scope", "This source account belongs to another operating company")
        if row["currency_code"] != command.currency_code:
            raise BankingError(
                409, "source_changed", "This source account has a different currency"
            )
        return self.public_account(row)

    def source(self, uid):
        row = self.store.one(
            select(SourceAccount.__table__).where(
                SourceAccount.uid == uuid(uid),
                SourceAccount.environment_uid == self.config.scope,
            )
        )
        if not row:
            raise BankingError(404, "unknown_source", "Bank source account is unavailable")
        return row

    def connection(self, actor, uid, *, admit=True):
        row = self.store.one(
            select(SourceConnection.__table__).where(
                SourceConnection.uid == uuid(uid),
                SourceConnection.actor_uid == actor,
            )
        )
        if not row:
            raise BankingError(404, "unknown_connection", "Bank file connection is unavailable")
        source = self.source(row["source_uid"])
        if admit:
            installation, generation = self.erp.admit(actor)
            if (
                row["state"] != "active"
                or row["binding_generation"] != generation
                or uuid(source["installation_uid"]) != installation
            ):
                raise BankingError(
                    409, "grant_closed", "Reconnect the approved bank source account"
                )
        return row, source

    def provider_grant(self, connection):
        return self.store.one(
            select(ProviderGrant.__table__).where(
                ProviderGrant.connection_uid == uuid(connection["uid"]),
                ProviderGrant.generation == connection["generation"],
            )
        )

    def connections(self, actor):
        rows = self.store.rows(
            select(
                SourceConnection.__table__,
                SourceAccount.masked_label,
                SourceAccount.adapter_key,
                ProviderGrant.revoked.label("upstream_revoked"),
            )
            .join(SourceAccount, SourceConnection.source_uid == SourceAccount.uid)
            .outerjoin(
                ProviderGrant,
                (ProviderGrant.connection_uid == SourceConnection.uid)
                & (ProviderGrant.generation == SourceConnection.generation),
            )
            .where(
                SourceConnection.actor_uid == actor,
                SourceAccount.environment_uid == self.config.scope,
            )
            .order_by(SourceConnection.uid),
            100,
        )
        return [
            self.public_connection(
                {**row, "state": "closing"}
                if row["state"] == "closed" and row["upstream_revoked"] is False
                else row
            )
            for row in rows
        ]

    def public_connection(self, row):
        return {
            key: row[key]
            for key in ("uid", "source_uid", "state", "generation", "masked_label", "adapter_key")
            if key in row
        }

    def _transition(self, row, proposed, **extra):
        return guarded(
            update(SourceConnection)
            .where(
                SourceConnection.uid == uuid(row["uid"]),
                SourceConnection.generation == row["generation"],
                SourceConnection.state == row["state"],
            )
            .values(state=proposed, **extra)
            .returning(SourceConnection.uid),
            "banking_connection",
        )

    def open(self, actor, command, *, prepare_provider=None):
        installation, binding_generation = self.erp.admit(actor)
        source = self.source(command.source_account_uid)
        if prepare_provider is None and source["adapter_key"] not in ADAPTERS:
            raise BankingError(
                422, "source_unavailable", "Authorize this account through its bank provider"
            )
        if uuid(source["installation_uid"]) != installation:
            raise BankingError(404, "unknown_source", "Bank source account is unavailable")
        row = self.store.one(
            select(SourceConnection.__table__).where(
                SourceConnection.source_uid == command.source_account_uid,
                SourceConnection.actor_uid == actor,
            )
        )
        if row and (
            row["state"] == "closing"
            or (
                row["state"] in {"active", "opening"}
                and row["binding_generation"] != binding_generation
            )
        ):
            raise BankingError(409, "disconnect_pending", "Disconnect the prior file grant first")
        if row and (
            row["state"] == "active"
            or (row["state"] == "closed" and uuid(row["open_request_uid"]) == command.request_uid)
        ):
            if prepare_provider is not None and row["state"] == "active":
                prepare_provider(row)
            return self.public_connection(row)
        if not row or row["state"] != "opening":
            values = dict(
                generation=(row["generation"] + 1 if row else 1),
                binding_generation=binding_generation,
                open_request_uid=command.request_uid,
                close_request_uid=None,
                destination_uid=self.config.erp_release,
                destination_origin=self.config.local_origin,
            )
            if row:
                self.transact([self._transition(row, "opening", **values)])
                row = {**row, **values, "state": "opening"}
            else:
                row = dict(
                    uid=uuid4(),
                    source_uid=command.source_account_uid,
                    actor_uid=actor,
                    state="opening",
                    **values,
                )
                self.transact([insert(SourceConnection).values(**row)])
        if prepare_provider is not None:
            prepare_provider(row)
        self.erp.fence(row, source, "open")
        self.transact([self._transition(row, "active")])
        return self.public_connection({**row, "state": "active"})

    def close(self, actor, uid, command):
        row, source = self.connection(actor, uid, admit=False)
        if row["generation"] != command.expected_generation:
            raise BankingError(409, "grant_changed", "The file grant has changed")
        if row["state"] == "closed":
            return self.public_connection(row)
        if row["state"] != "closing":
            self.transact([self._transition(row, "closing", close_request_uid=command.request_uid)])
            row = {**row, "state": "closing", "close_request_uid": command.request_uid}
        try:
            self.erp.fence(row, source, "close")
        except BankingError:
            return self.public_connection(row)
        self.transact([self._transition(row, "closed")])
        return self.public_connection({**row, "state": "closed"})

    def statement(self, actor, connection_uid, statement_uid):
        connection, source = self.connection(actor, connection_uid)
        row = self.store.one(
            select(StatementImport.__table__).where(
                StatementImport.uid == uuid(statement_uid),
                StatementImport.source_uid == uuid(source["uid"]),
                StatementImport.state == "ready",
                StatementImport.purge_after > now(),
            )
        )
        if not row:
            raise BankingError(
                404, "statement_unavailable", "The statement is unavailable or expired"
            )
        return connection, source, row

    def public_statement(self, row):
        return {key: row[key] for key in ("uid", "state", "row_count", "sha256")}

    def upload(self, actor, connection_uid, adapter_key, content, confirm_account):
        connection, source = self.connection(actor, connection_uid)
        if adapter_key != source["adapter_key"] or not content or len(content) > MAX_BYTES:
            raise BankingError(
                422,
                "invalid_statement",
                "Select the account's adapter and a file of at most 10 MiB",
            )
        adapter = ADAPTERS[adapter_key]
        file_digest = sha256(content).hexdigest()
        query = select(StatementImport.__table__).where(
            StatementImport.source_uid == uuid(source["uid"]),
            StatementImport.sha256 == file_digest,
        )
        existing = self.store.one(query)
        if existing and existing["state"] == "ready" and instant(existing["purge_after"]) > now():
            return self.public_statement(existing)
        if existing and existing["state"] == "staging" and instant(existing["lease_until"]) > now():
            raise BankingError(409, "upload_in_progress", "The same statement is being validated")
        try:
            statement = adapter.parse_statement(content, self.config.fingerprint)
            if (
                statement.account_identifier
                and self.config.fingerprint(statement.account_identifier) != source["fingerprint"]
            ):
                raise InvalidExport("The export belongs to a different bank account")
            if statement.account_identifier is None and not confirm_account:
                raise InvalidExport("Confirm that this export belongs to the selected account")
        except (InvalidExport, ValueError) as exc:
            raise BankingError(422, "invalid_statement", str(exc)) from exc
        uid, attempt = uuid(existing["uid"]) if existing else uuid4(), uuid4()
        stamp = now()
        stage = dict(
            state="staging",
            row_count=len(statement.transactions),
            attempt_uid=attempt,
            account_validation="identifier_match"
            if statement.account_identifier
            else "operator_attested",
            lease_until=stamp + timedelta(minutes=5),
            purge_after=stamp + timedelta(days=30),
        )
        if existing:
            self.transact(
                [
                    guarded(
                        update(StatementImport)
                        .where(
                            StatementImport.uid == uid,
                            StatementImport.attempt_uid == uuid(existing["attempt_uid"]),
                        )
                        .values(**stage)
                        .returning(StatementImport.uid),
                        "banking_staging",
                    ),
                    delete(StatementEntry).where(StatementEntry.statement_uid == uid),
                ]
            )
        else:
            self.transact(
                [
                    insert(StatementImport).values(
                        uid=uid,
                        source_uid=uuid(source["uid"]),
                        created_by_uid=actor,
                        sha256=file_digest,
                        format=adapter.format,
                        adapter_key=adapter_key,
                        **stage,
                    )
                ]
            )
        lease = (
            StatementImport.uid == uid,
            StatementImport.attempt_uid == attempt,
            StatementImport.state == "staging",
        )
        for group in batched(enumerate(statement.transactions, 1), 100, strict=False):
            rows = []
            for index, transaction in group:
                evidence = transaction.model_dump(mode="json")
                rows.append(
                    dict(
                        uid=uuid4(),
                        statement_uid=uid,
                        row_locator=index,
                        evidence_sha256=digest(evidence),
                        payload=evidence,
                    )
                )
            self.transact(
                [
                    guarded(select(StatementImport.uid).where(*lease), "banking_staging"),
                    insert(StatementEntry).values(rows),
                ]
            )
        self.connection(actor, connection_uid)
        self.transact(
            [
                guarded(
                    select(SourceConnection.uid).where(
                        SourceConnection.uid == uuid(connection["uid"]),
                        SourceConnection.state == "active",
                        SourceConnection.generation == connection["generation"],
                    ),
                    "banking_connection",
                ),
                guarded(
                    update(StatementImport)
                    .where(*lease)
                    .values(state="ready")
                    .returning(StatementImport.uid),
                    "banking_staging",
                ),
            ]
        )
        return self.public_statement({"uid": uid, "sha256": file_digest, **stage, "state": "ready"})

    def purge_expired(self):
        cutoff = now()
        scope = (
            SourceAccount.environment_uid == self.config.scope,
        )
        expired = (
            StatementImport.purge_after <= cutoff,
            StatementImport.state.in_(("ready", "staging")),
        )
        rows = self.store.rows(
            select(StatementImport.uid, StatementImport.attempt_uid)
            .join(
                SourceAccount,
                StatementImport.source_uid == SourceAccount.uid,
            )
            .where(*scope, *expired)
            .order_by(StatementImport.purge_after),
            100,
        )
        count = 0
        for row in rows:
            uid = uuid(row["uid"])
            try:
                self.transact(
                    [
                        guarded(
                            update(StatementImport)
                            .where(
                                StatementImport.uid == uid,
                                StatementImport.attempt_uid == uuid(row["attempt_uid"]),
                                *expired,
                            )
                            .values(state="purged")
                            .returning(StatementImport.uid),
                            "banking_retention",
                        ),
                        delete(StatementEntry).where(StatementEntry.statement_uid == uid),
                    ]
                )
            except BankingError as exc:
                if exc.code != "source_changed":
                    raise
                continue
            count += 1
        return count

    def purge_provider_runs(self):
        expired = (ProviderRun.expires_at <= now(), ProviderRun.state != "purged")
        runs = self.store.rows(
            select(ProviderRun.uid, ProviderRun.attempt_uid)
            .join(ProviderGrant, ProviderGrant.uid == ProviderRun.grant_uid)
            .join(SourceConnection, SourceConnection.uid == ProviderGrant.connection_uid)
            .join(SourceAccount, SourceAccount.uid == SourceConnection.source_uid)
            .where(
                *expired,
                SourceAccount.environment_uid == self.config.scope,
            ),
            100,
        )
        purged = 0
        for run in runs:
            identifier = uuid(run["uid"])
            try:
                self.transact(
                    [
                        guarded(
                            update(ProviderRun)
                            .where(
                                ProviderRun.uid == identifier,
                                ProviderRun.attempt_uid == uuid(run["attempt_uid"]),
                                *expired,
                            )
                            .values(state="purged", diagnostics={})
                            .returning(ProviderRun.uid),
                            "bank_retention",
                        ),
                        delete(ProviderObservation).where(
                            ProviderObservation.run_uid == identifier
                        ),
                    ]
                )
            except BankingError as exc:
                if exc.code != "source_changed":
                    raise
                continue
            purged += 1
        return purged

    def token(self, actor, purpose, context, position, evidence_sha256=None):
        nonce = os.urandom(12)
        payload = dict(
            context=context,
            position=position,
            evidence_sha256=evidence_sha256,
            expires=int(time()) + 900,
        )
        aad = canonical(
            [
                str(self.config.scope),
                BINDING,
                str(self.config.erp_release),
                str(self.config.erp_workload),
                str(actor),
                purpose,
            ]
        )
        return base64.urlsafe_b64encode(
            nonce + self.cipher.encrypt(nonce, canonical(payload), aad)
        ).decode()

    def unseal(self, actor, purpose, token):
        try:
            packed = base64.b64decode(token, altchars=b"-_", validate=True)
            aad = canonical(
                [
                    str(self.config.scope),
                    BINDING,
                    str(self.config.erp_release),
                    str(self.config.erp_workload),
                    str(actor),
                    purpose,
                ]
            )
            payload = json.loads(self.cipher.decrypt(packed[:12], packed[12:], aad))
            if payload["expires"] <= time():
                raise ValueError
            return payload
        except (InvalidTag, ValueError, TypeError, KeyError) as exc:
            raise BankingError(
                409, "stale_review", "The bank review is invalid or expired"
            ) from exc

    def context(self, connection, source, statement):
        return {
            "connection_uid": str(connection["uid"]),
            "installation_uid": str(source["installation_uid"]),
            "statement_uid": str(statement["uid"]),
            "generation": connection["generation"],
            "binding_generation": connection["binding_generation"],
            "statement_attempt_uid": str(statement["attempt_uid"]),
        }

    def preview(self, actor, command):
        connection, source, statement = self.statement(
            actor, command.connection_uid, command.statement_uid
        )
        context = self.context(connection, source, statement)
        position = 0
        if command.cursor:
            cursor = self.unseal(actor, "cursor", command.cursor)
            if cursor["context"] != context:
                raise BankingError(409, "stale_review", "The statement page changed")
            position = cursor["position"]
        rows = self.store.rows(
            select(StatementEntry.__table__)
            .where(
                StatementEntry.statement_uid == command.statement_uid,
                StatementEntry.row_locator > position,
            )
            .order_by(StatementEntry.row_locator),
            command.limit + 1,
        )
        items = [
            {
                "row_locator": row["row_locator"],
                **row["payload"],
                "claim_token": self.token(
                    actor, "resolve", context, row["row_locator"], row["evidence_sha256"]
                ),
                "commit_claim_token": self.token(
                    actor, "commit", context, row["row_locator"], row["evidence_sha256"]
                )
                if row["payload"]["booking_status"] == "booked"
                else None,
            }
            for row in rows[: command.limit]
        ]
        return {
            "items": items,
            "next_cursor": self.token(actor, "cursor", context, items[-1]["row_locator"])
            if len(rows) > command.limit
            else None,
        }

    def redeem(self, actor, command, *, claim=None):
        receipt = claim or self.unseal(actor, command.purpose, command.claim_token)
        context = receipt["context"]
        connection, source, statement = self.statement(
            actor, context["connection_uid"], context["statement_uid"]
        )
        if self.context(connection, source, statement) != context:
            raise BankingError(409, "stale_review", "The bank file grant or workflow changed")
        row = self.store.one(
            select(StatementEntry.__table__).where(
                StatementEntry.statement_uid == uuid(statement["uid"]),
                StatementEntry.row_locator == receipt["position"],
            )
        )
        if (
            not row
            or receipt["evidence_sha256"] != row["evidence_sha256"]
            or (command.purpose == "commit" and row["payload"]["booking_status"] != "booked")
        ):
            raise BankingError(409, "stale_review", "The booking is unavailable for this action")
        return {
            **{key: value for key, value in context.items() if key != "statement_attempt_uid"},
            "actor_uid": str(actor),
            "source_account_uid": str(source["uid"]),
            "operating_company_uid": str(source["company_uid"]),
            "adapter_key": statement["adapter_key"],
            "statement_sha256": statement["sha256"],
            "row_locator": row["row_locator"],
            "evidence_sha256": row["evidence_sha256"],
            "transaction": row["payload"],
        }
