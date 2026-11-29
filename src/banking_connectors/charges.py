"""Own the review of booked vendor charges while Finance owns accounting."""

import logging
import re
import unicodedata
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4, uuid5

from sqlalchemy import func, insert, or_, select, update

from mainsequence.client.exceptions import BadRequestError

from .contracts import BINDING
from .models import (
    BankCharge,
    ChargeEnrollment,
    ChargeReview,
    MerchantAlias,
    ProviderObservation,
    ProviderRun,
    SourceConnection,
)
from .runtime import BankingError, digest, uuid
from .service import guarded, instant, now

log = logging.getLogger(__name__)

CONTRACT = "erp.finance.bank-charges@v1"
TERMINAL = ("allocated", "other", "merged")
ACTIVE = ("queued", "vendor_review", "awaiting_bill", "ready", "retry", "partial")
PROCESSOR_NAMES = {"adyen", "paypal", "square", "stripe", "sumup", "unknownmerchant"}
CANDIDATES = {
    "candidate_parties": "party_uid",
    "candidate_bills": "invoice_uid",
    "candidate_payments": "payment_uid",
}


def normalize(value):
    return "".join(
        char for char in unicodedata.normalize("NFKC", value).casefold() if char.isalnum()
    )


def is_debit(transaction):
    return (
        transaction
        and transaction["booking_status"] == "booked"
        and transaction["booking_date"]
        and Decimal(transaction["signed_amount"]) < 0
    )


def transaction_key(observation):
    if observation["identity"]:
        return "provider_transaction", observation["identity"]
    return "provisional", digest(observation["payload"]["transaction"])


def scope_for(connection, source):
    return {
        "binding": BINDING,
        "installation_uid": str(source["installation_uid"]),
        "source_account_uid": str(source["uid"]),
        "connection_uid": str(connection["uid"]),
        "binding_generation": connection["binding_generation"],
        "grant_generation": connection["generation"],
    }


def registration_evidence(connection, source, observation):
    transaction = observation["payload"]["transaction"]
    return {
        "connection_uid": str(connection["uid"]),
        "installation_uid": str(source["installation_uid"]),
        "generation": connection["generation"],
        "binding_generation": connection["binding_generation"],
        "actor_uid": str(connection["actor_uid"]),
        "source_account_uid": str(source["uid"]),
        "operating_company_uid": str(source["company_uid"]),
        "adapter_key": source["adapter_key"],
        "source_identity": {"kind": "provider_transaction", "digest": observation["identity"]},
        "evidence_sha256": digest(transaction),
        "transaction": transaction,
    }


class Charges:
    def __init__(self, base, *, verify_consent=None):
        self.base = base
        self.verify_consent = verify_consent
        self.store = base.store

    def active(self, actor, connection_uid, *, scheduled=False):
        connection, source = self.base.connection(actor, connection_uid, admit=not scheduled)
        grant = self.base.provider_grant(connection)
        if (
            connection["state"] != "active"
            or not grant
            or grant["revoked"]
            or not grant["expires_at"]
            or instant(grant["expires_at"]) <= now()
        ):
            raise BankingError(409, "grant_closed", "Renew the bank account consent")
        return connection, source

    def enabled(self, connection):
        return self.store.one(
            select(ChargeEnrollment.__table__).where(
                ChargeEnrollment.connection_uid == uuid(connection["uid"]),
                ChargeEnrollment.generation == connection["generation"],
                ChargeEnrollment.binding_generation == connection["binding_generation"],
            )
        )

    def discovery(self, actor, source):
        result = self.base.erp.finance(
            "GET", f"/intake/?binding={BINDING}&source_account_uid={source['uid']}", actor
        )
        if result.get("bank_charge_contract") != CONTRACT or not result.get("mapping_version"):
            raise BankingError(
                409, "contract_unavailable", "Finance vendor reconciliation is unavailable"
            )
        return result["mapping_version"]

    def settings(self, actor, connection_uid):
        connection, source = self.active(actor, connection_uid)
        enabled = self.enabled(connection)
        self.discovery(actor, source)
        scope = scope_for(connection, source)
        next_check = self.store.one(
            select(func.min(BankCharge.retry_at).label("retry_at")).where(
                *self.owner_scope(actor, source),
                BankCharge.state.in_(ACTIVE),
            )
        )
        return {
            "mode": enabled["mode"] if enabled else "off",
            "generation": connection["generation"],
            "binding_generation": scope["binding_generation"],
            "next_check": next_check["retry_at"]
            if enabled and enabled["mode"] in ("register", "automatic")
            else None,
        }

    def set_mode(self, actor, connection_uid, command):
        connection, source = self.active(actor, connection_uid)
        if connection["generation"] != command.expected_generation:
            raise BankingError(409, "source_changed", "The consent changed. Reload the account.")
        if command.mode != "off" and self.verify_consent:
            self.verify_consent(actor, connection, source)
        mapping = self.discovery(actor, source)
        prior = self.enabled(connection)
        self.base.erp.finance(
            "PUT",
            "/intake/reconciliation-enrollment/",
            actor,
            payload={
                "scope": scope_for(connection, source),
                "mode": command.mode if command.mode in ("register", "automatic") else "disabled",
            },
        )
        values = dict(mode=command.mode, mapping_version=mapping, changed_at=now())
        self.base.transact(
            [
                self.connection_guard(connection),
                update(ChargeEnrollment)
                .where(ChargeEnrollment.uid == uuid(prior["uid"]))
                .values(**values)
                if prior
                else insert(ChargeEnrollment).values(
                    uid=uuid4(),
                    connection_uid=uuid(connection["uid"]),
                    generation=connection["generation"],
                    binding_generation=connection["binding_generation"],
                    **values,
                ),
            ]
        )
        return self.settings(actor, connection_uid)

    def connection_guard(self, connection):
        return guarded(
            select(SourceConnection.uid).where(
                SourceConnection.uid == uuid(connection["uid"]),
                SourceConnection.state == "active",
                SourceConnection.generation == connection["generation"],
                SourceConnection.binding_generation == connection["binding_generation"],
            ),
            "bank_charge_grant",
        )

    def owner_scope(self, actor, source):
        return (
            BankCharge.environment_uid == self.base.config.scope,
            BankCharge.installation_uid == uuid(source["installation_uid"]),
            BankCharge.source_uid == uuid(source["uid"]),
            BankCharge.owner_uid == actor,
        )

    def find_observation(self, source, observation):
        kind, key = transaction_key(observation)
        return self.store.one(
            select(BankCharge.__table__).where(
                BankCharge.source_uid == uuid(source["uid"]),
                BankCharge.identity_kind == kind,
                BankCharge.identity_key == key,
            )
        )

    def enqueue(self, connection, source, run_uid, lease):
        enabled = self.enabled(connection)
        if not enabled or enabled["mode"] == "off":
            return
        position = 0
        while rows := self.store.rows(
            select(ProviderObservation.__table__)
            .where(
                ProviderObservation.run_uid == run_uid,
                ProviderObservation.position > position,
            )
            .order_by(ProviderObservation.position),
            20,
        ):
            position = rows[-1]["position"]
            for observation in rows:
                transaction = observation["payload"].get("transaction")
                if is_debit(transaction):
                    self.capture(connection, source, run_uid, lease, observation, transaction)

    def capture(self, connection, source, run_uid, lease, observation, transaction):
        existing = self.find_observation(source, observation)
        kind, key = transaction_key(observation)
        evidence = {
            "finance": registration_evidence(connection, source, observation),
            "run_uid": str(run_uid),
            "position": observation["position"],
        }
        evidence_sha = evidence["finance"]["evidence_sha256"]
        guards = [
            self.connection_guard(connection),
            guarded(select(ProviderRun.uid).where(*lease), "bank_charge_pull"),
        ]
        if existing:
            if str(existing["owner_uid"]) != str(connection["actor_uid"]):
                return
            if existing["evidence_sha256"] == evidence_sha:
                prior = existing["evidence"]["finance"]
                if (
                    not existing["movement_uid"]
                    and not existing["pending"]
                    and (prior["generation"], prior["binding_generation"])
                    != (connection["generation"], connection["binding_generation"])
                ):
                    # Preserve the original observation and send the same evidence under the renewed consent.
                    updated_evidence = {
                        **evidence,
                        "original": existing["evidence"].get("original", existing["evidence"]),
                    }
                    self.base.transact(
                        [
                            *guards,
                            guarded(
                                self.charge_update(existing)
                                .values(
                                    evidence=updated_evidence,
                                    version=BankCharge.version + 1,
                                )
                                .returning(BankCharge.uid),
                                "bank_charge_grant_refresh",
                            ),
                        ]
                    )
                return
            if (
                existing["changed_evidence"]
                and existing["changed_evidence"]["finance"]["evidence_sha256"] == evidence_sha
            ):
                return
            # Preserve a pending operation for recovery if a corrected pull races a Finance call.
            self.base.transact(
                [
                    *guards,
                    guarded(
                        self.charge_update(existing)
                        .values(
                            changed_evidence=evidence,
                            state="source_review",
                            version=BankCharge.version + 1,
                            retry_at=None,
                        )
                        .returning(BankCharge.uid),
                        "bank_charge_correction",
                    ),
                ]
            )
            return
        try:
            self.base.transact(
                [
                    *guards,
                    insert(BankCharge).values(
                        uid=uuid5(uuid(source["uid"]), f"{kind}:{key}"),
                        environment_uid=self.base.config.scope,
                        installation_uid=uuid(source["installation_uid"]),
                        source_uid=uuid(source["uid"]),
                        company_uid=uuid(source["company_uid"]),
                        owner_uid=uuid(connection["actor_uid"]),
                        identity_kind=kind,
                        identity_key=key,
                        evidence_sha256=evidence_sha,
                        booking_date=date.fromisoformat(transaction["booking_date"]),
                        signed_amount=transaction["signed_amount"],
                        currency_code=transaction["currency_code"],
                        merchant_descriptor=transaction.get("counterparty_name") or "",
                        evidence=evidence,
                        state="queued"
                        if kind == "provider_transaction" and not transaction.get("correction")
                        else "source_review",
                        version=1,
                        retry_at=now(),
                    ),
                ]
            )
        except BadRequestError:
            if not self.find_observation(source, observation):
                raise
            self.capture(connection, source, run_uid, lease, observation, transaction)

    def preview_status(self, actor, source, observation):
        if not is_debit(observation["payload"].get("transaction")):
            return None
        row = self.find_observation(source, observation)
        if row and uuid(row["owner_uid"]) == actor:
            return {"bank_charge_uid": row["uid"], "bank_charge_state": row["state"]}
        return None

    def protects(self, evidence):
        identity = evidence.get("source_identity")
        if not identity or not is_debit(evidence.get("transaction")):
            return False
        return (
            self.store.one(
                select(BankCharge.uid).where(
                    BankCharge.source_uid == uuid(evidence["source_account_uid"]),
                    BankCharge.identity_kind == identity["kind"],
                    BankCharge.identity_key == identity["digest"],
                )
            )
            is not None
        )

    def get(self, actor, source, uid):
        row = self.store.one(
            select(BankCharge.__table__).where(
                BankCharge.uid == uid, *self.owner_scope(actor, source)
            )
        )
        if not row:
            raise BankingError(404, "unknown_charge", "This bank charge is unavailable")
        return row

    def review(self, row):
        return self.store.one(
            select(ChargeReview.__table__).where(ChargeReview.charge_uid == uuid(row["uid"]))
        )

    @staticmethod
    def public_row(row):
        return {
            key: row[key]
            for key in (
                "uid",
                "booking_date",
                "signed_amount",
                "currency_code",
                "merchant_descriptor",
                "state",
                "version",
                "remaining",
                "payment_uid",
                "merged_into_uid",
            )
        } | {
            "correction": bool(
                row["changed_evidence"]
                or row["evidence"]["finance"]["transaction"].get("correction")
            ),
            "provisional": row["identity_kind"] == "provisional",
        }

    def detail(self, row, source):
        review = self.review(row) or {}
        transaction = row["evidence"]["finance"]["transaction"]
        changed = row["changed_evidence"]
        changed = changed["finance"]["transaction"] if changed else {}
        return self.public_row(row) | {
            "transaction": {
                key: transaction.get(key)
                for key in (
                    "structured_reference",
                    "end_to_end_reference",
                    "remittance_text",
                    "value_date",
                )
            },
            "changed_transaction": {
                key: changed.get(key)
                for key in (
                    "counterparty_name",
                    "signed_amount",
                    "currency_code",
                    "booking_date",
                    "structured_reference",
                    "end_to_end_reference",
                    "remittance_text",
                )
            }
            if changed
            else None,
            "review": review.get("context", {}),
            "history": review.get("history", []),
            "pending": bool(row["pending"]),
            "alias": self.alias(row, source),
            "merge_candidates": self.merge_candidates(uuid(row["owner_uid"]), source, row),
        }

    def queue(self, actor, source, state, page_index, size):
        filters = list(self.owner_scope(actor, source))
        if state == "open":
            filters.append(BankCharge.state.not_in(TERMINAL))
        elif state == "completed":
            filters.append(BankCharge.state.in_(TERMINAL))
        elif state != "all":
            filters.append(BankCharge.state == state)
        rows = self.store.rows(
            select(BankCharge.__table__)
            .where(*filters)
            .order_by(
                BankCharge.booking_date.desc(),
                BankCharge.uid,
            )
            .offset(page_index * size),
            size + 1,
        )
        count = self.store.one(
            select(func.count().label("count")).select_from(BankCharge).where(*filters)
        )["count"]
        return {
            "items": [self.public_row(row) for row in rows[:size]],
            "pageInfo": {
                "pageIndex": page_index,
                "pageSize": size,
                "hasPreviousPage": page_index > 0,
                "hasNextPage": len(rows) > size,
                "totalItems": count,
            },
        }

    @staticmethod
    def charge_update(row):
        return update(BankCharge).where(
            BankCharge.uid == uuid(row["uid"]), BankCharge.version == row["version"]
        )

    def change(self, row, connection, *, values, context=None, event=None, extra=()):
        review = self.review(row) if context is not None or event else None
        version = row["version"] + 1
        steps = [
            self.connection_guard(connection),
            guarded(
                self.charge_update(row).values(**values, version=version).returning(BankCharge.uid),
                "bank_charge_review",
            ),
            *extra,
        ]
        if context is not None or event:
            history = list(review["history"]) if review else []
            if event:
                history.append(
                    dict(
                        event,
                        at=now().isoformat(),
                        actor_uid=str(row["owner_uid"]),
                        version=version,
                    )
                )
            review_values = dict(
                version=version,
                context=context if context is not None else (review or {}).get("context", {}),
                history=history,
            )
            steps.append(
                update(ChargeReview)
                .where(ChargeReview.uid == uuid(review["uid"]))
                .values(**review_values)
                if review
                else insert(ChargeReview).values(
                    uid=uuid4(), charge_uid=uuid(row["uid"]), **review_values
                )
            )
        self.base.transact(steps)
        return {**row, **values, "version": version}

    def check(self, row, version, *, pending=False):
        if version != row["version"]:
            raise BankingError(
                409, "stale_review", "This review changed. Reload it and review the latest choices."
            )
        if row["state"] in TERMINAL:
            raise BankingError(409, "review_closed", "This charge has already been reviewed.")
        if row["pending"] and not pending:
            raise BankingError(
                409, "review_in_progress", "Retry the outstanding Finance request first."
            )
        if row["lease_until"] and instant(row["lease_until"]) > now():
            raise BankingError(
                409, "review_in_progress", "Banking is already checking this charge."
            )

    def actionable(self, actor, connection_uid, uid, version, *, scheduled=False, pending=False):
        connection, source = self.active(actor, connection_uid, scheduled=scheduled)
        enrolled = self.enabled(connection)
        if not enrolled or enrolled["mode"] not in (
            ("register", "automatic") if scheduled else ("manual", "register", "automatic")
        ):
            raise BankingError(
                409,
                "reconciliation_disabled",
                "Enable vendor reconciliation for this bank consent first.",
            )
        row = self.get(actor, source, uid)
        self.check(row, version, pending=pending)
        return connection, source, enrolled, row

    def alias_scope(self, row, source):
        return dict(
            environment_uid=self.base.config.scope,
            installation_uid=uuid(source["installation_uid"]),
            company_uid=uuid(source["company_uid"]),
            feed=f"{source['provider']}:{source['provider_mode']}:{source['adapter_key']}",
            descriptor=normalize(row["merchant_descriptor"]),
        )

    def alias(self, row, source):
        key = self.alias_scope(row, source)
        if not key["descriptor"] or key["descriptor"] in PROCESSOR_NAMES:
            return None
        alias = self.store.one(select(MerchantAlias.__table__).filter_by(**key))
        if alias:
            return {
                name: alias[name]
                for name in (
                    "uid",
                    "party_uid",
                    "party_label",
                    "version",
                    "example",
                    "confirmed_at",
                )
            }
        return None

    def alias_list(self, source, page, size):
        key = self.alias_scope({"merchant_descriptor": ""}, source)
        del key["descriptor"]
        rows = self.store.rows(
            select(MerchantAlias.__table__)
            .filter_by(**key)
            .order_by(
                MerchantAlias.descriptor,
            )
            .offset(page * size),
            size + 1,
        )
        return {
            "items": [
                {
                    name: row[name]
                    for name in ("uid", "party_label", "version", "example", "confirmed_at")
                }
                for row in rows[:size]
            ],
            "has_next": len(rows) > size,
        }

    def finance_path(self, row, route):
        return f"/bank-movements/{row['movement_uid']}/reconciliation/{route}/"

    def dispatch(self, actor, connection, row, operation=None, *, scheduled=False):
        recovering = operation is None
        operation = row["pending"] if recovering else {**operation, "scheduled": scheduled}
        if scheduled and not operation["scheduled"]:
            raise BankingError(409, "review_required", "A person must retry this Finance request.")
        source = self.base.source(row["source_uid"])
        if self.verify_consent:
            self.verify_consent(actor, connection, source)
        lease = now() + timedelta(minutes=2)
        row = self.change(
            row,
            connection,
            values={
                "pending": operation,
                "lease_until": lease,
                "retry_at": lease if scheduled else None,
            },
        )
        payload = operation["payload"]
        result = None
        try:
            if recovering and not scheduled:
                try:
                    result = self.base.erp.finance(
                        "GET",
                        f"/intake/operations/{payload['request_uid']}/?binding={BINDING}",
                        actor,
                    )
                except BankingError as exc:
                    if exc.code != "operation_not_found":
                        raise
            if result is None:
                result = self.base.erp.finance(
                    "POST", operation["path"], actor, payload=payload, scheduled=scheduled
                )
        except BankingError as exc:
            current = self.get(actor, source, uuid(row["uid"]))
            if (
                current["pending"] != operation
                or not current["lease_until"]
                or instant(current["lease_until"]) != row["lease_until"]
            ):
                raise
            technical = exc.status >= 500
            state = (
                "source_review"
                if current["changed_evidence"]
                or exc.code in ("duplicate_candidate", "correction_review")
                else "retry"
                if technical
                else (
                    "partial"
                    if current["payment_uid"]
                    else "vendor_review"
                    if current["movement_uid"]
                    else "queued"
                )
            )
            context = (self.review(current) or {}).get("context", {}).copy()
            context.update(issue=exc.code, duplicate_candidates=exc.details.get("candidates", []))
            values = {
                "state": state,
                "lease_until": None,
                "pending": operation if technical else None,
                "retry_at": now() + timedelta(minutes=5)
                if technical and operation["scheduled"]
                else None,
            }
            if (
                exc.code == "stale_review"
                and current["movement_uid"]
                and str(exc.details.get("movement_uid")) == str(current["movement_uid"])
            ):
                values["movement_version"] = exc.details.get(
                    "movement_version", current["movement_version"]
                )
            return self.change(
                current,
                connection,
                values=values,
                context=context,
                event={
                    "action": "finance_error",
                    "code": exc.code,
                    "request_uid": payload["request_uid"],
                },
            )
        current = self.get(actor, source, uuid(row["uid"]))
        if (
            current["pending"] != operation
            or not current["lease_until"]
            or instant(current["lease_until"]) != row["lease_until"]
        ):
            raise BankingError(409, "source_changed", "Banking state changed. Reload the review.")
        values = dict(pending=None, lease_until=None, retry_at=None)
        context = (self.review(current) or {}).get("context", {}).copy()
        context.update(issue=None, duplicate_candidates=[])
        event = {
            "action": operation["kind"],
            "request_uid": payload["request_uid"],
            "result": result,
        }
        if operation.get("audit"):
            event["decision"] = operation["audit"]
        if operation["kind"] == "register":
            movement = uuid(result["movement_uid"])
            linked = self.store.one(
                select(BankCharge.uid, BankCharge.owner_uid).where(
                    BankCharge.movement_uid == movement
                )
            )
            if linked and str(linked["uid"]) != str(row["uid"]):
                values.update(state="merged")
                if str(linked["owner_uid"]) == str(actor):
                    values["merged_into_uid"] = uuid(linked["uid"])
            else:
                values.update(
                    state="vendor_review",
                    movement_uid=movement,
                    movement_version=result["movement_version"],
                )
        else:
            unallocated = result["unallocated_amount"]
            values.update(
                state="partial" if Decimal(unallocated) else "allocated",
                payment_uid=uuid(result["payment_uid"]),
                remaining=unallocated,
                movement_version=result["movement_version"],
            )
            context.update(
                candidate_bills=[], candidate_payments=[], next_cursor=None, proposal=None
            )
        if current["changed_evidence"]:
            values["state"] = "source_review"
        return self.change(current, connection, values=values, context=context, event=event)

    def analyze(self, actor, connection_uid, uid, command, *, scheduled=False, decision=None):
        connection, source, enrolled, row = self.actionable(
            actor,
            connection_uid,
            uid,
            command.expected_version,
            scheduled=scheduled,
            pending=True,
        )
        if row["pending"]:
            row = self.dispatch(actor, connection, row, scheduled=scheduled)
            if row["state"] in TERMINAL or row["pending"] or row["state"] == "source_review":
                return self.detail(row, source)
            if (self.review(row) or {}).get("context", {}).get("issue"):
                return self.detail(row, source)

        if (
            row["identity_kind"] == "provisional"
            or row["changed_evidence"]
            or row["evidence"]["finance"]["transaction"].get("correction")
            or (row["state"] == "source_review" and not decision)
        ):
            return self.detail(row, source)

        if not row["movement_uid"]:
            evidence = row["evidence"]["finance"]
            if (
                evidence["connection_uid"] != str(connection["uid"])
                or evidence["generation"] != connection["generation"]
                or evidence["binding_generation"] != connection["binding_generation"]
            ):
                raise BankingError(
                    409, "grant_changed", "Sync this booking again under the current bank consent."
                )
            mapping = enrolled["mapping_version"] if scheduled else self.discovery(actor, source)
            payload = {
                "request_uid": str(uuid4()),
                "binding": BINDING,
                "expected_mapping_version": mapping,
                "evidence": evidence,
            }
            if decision:
                payload["duplicate_resolution"] = decision
            row = self.dispatch(
                actor,
                connection,
                row,
                {
                    "kind": "register",
                    "path": "/bank-movements/register/",
                    "payload": payload,
                    "audit": decision,
                },
                scheduled=scheduled,
            )
            if row["state"] != "vendor_review":
                return self.detail(row, source)

        context = (self.review(row) or {}).get("context", {})
        selected = context.get("vendor")
        alias = self.alias(row, source)
        if command.party_uid and (
            not selected or str(command.party_uid) != str(selected["party_uid"])
        ):
            raise BankingError(409, "stale_review", "Confirm this vendor in the review first.")
        party = None if command.merchant_query else selected or alias
        query = (
            {"party_uid": str(party["party_uid"])}
            if party
            else ({"merchant_query": command.merchant_query} if command.merchant_query else {})
        )
        if command.cursor and (
            command.cursor != context.get("next_cursor") or query != context.get("query")
        ):
            raise BankingError(
                409, "stale_review", "Load candidates again before requesting the next page."
            )
        try:
            row = self.candidates(
                actor, connection, source, row, query, command.cursor, scheduled=scheduled
            )
        except BankingError as exc:
            if exc.status < 500 and exc.code != "stale_review":
                raise
            values = {
                "retry_at": now() + timedelta(minutes=5),
                "state": "retry" if exc.status >= 500 else row["state"],
            }
            if exc.details.get("movement_version"):
                values["movement_version"] = exc.details["movement_version"]
            row = self.change(
                row,
                connection,
                values=values,
                context={
                    "vendor": selected,
                    "issue": exc.code,
                },
            )
            return self.detail(row, source)
        if scheduled and enrolled["mode"] == "automatic" and party:
            row = self.automatic(actor, connection, source, row)
        return self.detail(row, source)

    def candidates(self, actor, connection, source, row, query, cursor, *, scheduled=False):
        context = (self.review(row) or {}).get("context", {})
        result = self.base.erp.finance(
            "POST",
            self.finance_path(row, "candidates"),
            actor,
            scheduled=scheduled,
            payload={
                "scope": scope_for(connection, source),
                "expected_movement_version": row["movement_version"],
                **query,
                "cursor": cursor,
            },
        )
        changed = {**context, "issue": None, "query": query, "next_cursor": result["next_cursor"]}
        for collection, key in CANDIDATES.items():
            prior = context.get(collection, []) if cursor else []
            changed[collection] = list(
                {item[key]: item for item in [*prior, *result[collection]]}.values()
            )
        if query.get("party_uid"):
            changed["vendor"] = next(
                (
                    party
                    for party in result["candidate_parties"]
                    if party["party_uid"] == query["party_uid"]
                ),
                None,
            )
        elif query.get("merchant_query"):
            changed["vendor"] = None
        state = "vendor_review"
        if changed.get("vendor"):
            state = (
                "ready"
                if changed["candidate_bills"] or changed["candidate_payments"]
                else "awaiting_bill"
            )
        values = {}
        if payment_uid := result.get("payment_uid"):
            linked = self.candidate(changed, "candidate_payments", payment_uid)
            values.update(payment_uid=uuid(payment_uid), remaining=linked["remaining"])
            state = "partial" if Decimal(linked["remaining"]) else "allocated"
        values.update(
            state=state,
            retry_at=now() + timedelta(hours=6)
            if state in ("partial", "awaiting_bill", "vendor_review")
            else None,
        )
        changed["proposal"] = self.proposal({**row, **values}, changed)
        return self.change(row, connection, context=changed, values=values)

    def choose_vendor(self, actor, connection_uid, uid, command):
        connection, source, _, row = self.actionable(
            actor, connection_uid, uid, command.expected_version
        )
        context = (self.review(row) or {}).get("context", {})
        vendor = self.candidate(context, "candidate_parties", command.party_uid)
        if row["payment_uid"] or row["state"] == "source_review":
            raise BankingError(409, "review_required", "The vendor cannot change for this charge.")
        extra = []
        if command.remember:
            key = self.alias_scope(row, source)
            if not key["descriptor"] or key["descriptor"] in PROCESSOR_NAMES:
                raise BankingError(
                    422,
                    "merchant_not_specific",
                    "This descriptor is too generic to remember. Confirm this charge only.",
                )
            existing = self.alias(row, source)
            if existing and str(existing["party_uid"]) != str(command.party_uid):
                raise BankingError(
                    409, "alias_conflict", "Review the current merchant mapping before changing it."
                )
            if not existing:
                extra.append(
                    insert(MerchantAlias).values(
                        uid=uuid4(),
                        **key,
                        example=row["merchant_descriptor"],
                        party_uid=command.party_uid,
                        party_label=vendor["label"],
                        actor_uid=actor,
                        confirmed_at=now(),
                        version=1,
                    )
                )
        row = self.change(
            row,
            connection,
            context={"vendor": vendor},
            values={"state": "awaiting_bill", "retry_at": now()},
            event={"action": "confirm_vendor", "party": vendor, "remember": command.remember},
            extra=extra,
        )
        from .charge_contracts import AnalyzeCharge

        return self.analyze(
            actor, connection_uid, uid, AnalyzeCharge(expected_version=row["version"])
        )

    def correct_alias(self, actor, connection_uid, alias_uid, command):
        connection, source = self.active(actor, connection_uid)
        row = self.get(actor, source, command.charge_uid)
        alias = self.alias(row, source)
        if (
            not alias
            or uuid(alias["uid"]) != alias_uid
            or alias["version"] != command.expected_version
        ):
            raise BankingError(409, "stale_review", "The merchant mapping changed. Reload it.")
        vendor = self.candidate(
            (self.review(row) or {}).get("context", {}), "candidate_parties", command.party_uid
        )
        self.base.transact(
            [
                self.connection_guard(connection),
                guarded(
                    update(MerchantAlias)
                    .where(
                        MerchantAlias.uid == alias_uid,
                        MerchantAlias.version == command.expected_version,
                    )
                    .values(
                        party_uid=command.party_uid,
                        party_label=vendor["label"],
                        actor_uid=actor,
                        confirmed_at=now(),
                        version=MerchantAlias.version + 1,
                    )
                    .returning(MerchantAlias.uid),
                    "merchant_mapping",
                ),
            ]
        )
        return self.alias(row, source)

    @staticmethod
    def candidate(context, name, uid):
        key = CANDIDATES[name]
        match = next((item for item in context.get(name, []) if str(item[key]) == str(uid)), None)
        if not match:
            raise BankingError(
                409, "stale_review", "Choose a candidate from the current Finance review."
            )
        return match

    def settlement(
        self, connection, source, row, request_uid, party_uid, payment_choice, allocations
    ):
        return {
            "kind": "settle",
            "path": self.finance_path(row, "vendor-payment"),
            "payload": {
                "request_uid": str(request_uid),
                "scope": scope_for(connection, source),
                "expected_movement_version": row["movement_version"],
                "party_uid": str(party_uid),
                "payment_choice": payment_choice,
                "allocations": allocations,
            },
        }

    def confirm(self, actor, connection_uid, uid, command):
        connection, source, _, row = self.actionable(
            actor, connection_uid, uid, command.expected_version
        )
        context = (self.review(row) or {}).get("context", {})
        vendor = context.get("vendor")
        if row["state"] not in ("ready", "partial") or not vendor or context.get("issue"):
            raise BankingError(
                409, "stale_review", "Recheck bills before confirming the allocation."
            )
        if row["payment_uid"] and not command.allocations:
            raise BankingError(
                422, "allocation_required", "Enter an allocation for the linked payment."
            )
        choice = {"mode": "create"}
        payment_remaining = abs(Decimal(row["signed_amount"]))
        if command.payment_uid:
            payment = self.candidate(context, "candidate_payments", command.payment_uid)
            if payment["party_uid"] != vendor["party_uid"] or (
                row["payment_uid"] and uuid(row["payment_uid"]) != command.payment_uid
            ):
                raise BankingError(
                    409, "stale_review", "Select a payment for this vendor and charge."
                )
            choice = {
                "mode": "use_existing",
                "payment_uid": str(command.payment_uid),
                "expected_payment_version": payment["version"],
            }
            payment_remaining = Decimal(payment["remaining"])
        elif row["payment_uid"]:
            raise BankingError(
                409, "stale_review", "Select the payment already linked to this charge."
            )
        allocations = []
        for line in command.allocations:
            bill = self.candidate(context, "candidate_bills", line.invoice_uid)
            if bill["party_uid"] != vendor["party_uid"] or Decimal(line.amount) > Decimal(
                bill["remaining"]
            ):
                raise BankingError(
                    422, "invalid_amount", "An allocation exceeds the bill’s outstanding balance."
                )
            allocations.append(
                {
                    "invoice_uid": str(line.invoice_uid),
                    "expected_version": bill["version"],
                    "amount": line.amount,
                }
            )
        if sum(Decimal(line["amount"]) for line in allocations) > payment_remaining:
            raise BankingError(
                422, "invalid_amount", "Allocations exceed the payment’s available balance."
            )
        row = self.dispatch(
            actor,
            connection,
            row,
            self.settlement(
                connection,
                source,
                row,
                command.request_uid,
                vendor["party_uid"],
                choice,
                allocations,
            ),
        )
        return self.detail(row, source)

    @staticmethod
    def proposal(row, context):
        if context["next_cursor"] or not context.get("vendor"):
            return None
        transaction = row["evidence"]["finance"]["transaction"]
        refs = {
            transaction[key].strip().casefold()
            for key in ("structured_reference", "end_to_end_reference")
            if transaction.get(key)
        }
        description = (transaction.get("remittance_text") or "").casefold()
        candidates = context["candidate_bills"]
        exact = [
            bill for bill in candidates if bill["supplier_reference"].strip().casefold() in refs
        ]
        matched = exact or [
            bill
            for bill in candidates
            if len(reference := bill["supplier_reference"].strip().casefold()) >= 3
            and re.search(r"(?<![\w-])" + re.escape(reference) + r"(?![\w-])", description)
        ]
        if len(matched) != 1:
            return None
        bill = matched[0]
        available = (
            Decimal(row["remaining"])
            if row["remaining"] is not None
            else abs(Decimal(row["signed_amount"]))
        )
        return {
            "invoice_uid": bill["invoice_uid"],
            "version": bill["version"],
            "trusted": bool(exact),
            "amount": str(min(available, Decimal(bill["remaining"]))),
            "full_balance": Decimal(bill["remaining"]) == available,
        }

    def automatic(self, actor, connection, source, row):
        if row["state"] != "ready" or row["payment_uid"]:
            return row
        context = self.review(row)["context"]
        proposal = context.get("proposal")
        if (
            proposal
            and proposal["trusted"]
            and proposal["full_balance"]
            and not context["candidate_payments"]
        ):
            operation = self.settlement(
                connection,
                source,
                row,
                uuid4(),
                context["vendor"]["party_uid"],
                {"mode": "create"},
                [
                    {
                        "invoice_uid": proposal["invoice_uid"],
                        "expected_version": proposal["version"],
                        "amount": proposal["amount"],
                    }
                ],
            )
            return self.dispatch(actor, connection, row, operation, scheduled=True)
        return row

    def resolve_source(self, actor, connection_uid, uid, command):
        from .charge_contracts import AnalyzeCharge

        connection, source, _, row = self.actionable(
            actor, connection_uid, uid, command.expected_version
        )
        context = (self.review(row) or {}).get("context", {})
        if row["state"] != "source_review":
            raise BankingError(409, "review_required", "This charge has no open source decision.")
        if command.mode == "merge_provisional" and row["identity_kind"] == "provisional":
            target = self.get(actor, source, command.movement_uid)
            if (
                target["identity_kind"] == "provider_transaction"
                and target["movement_uid"]
                and all(
                    row[key] == target[key]
                    for key in ("signed_amount", "booking_date", "currency_code")
                )
            ):
                row = self.change(
                    row,
                    connection,
                    values={"state": "merged", "merged_into_uid": uuid(target["uid"])},
                    event={
                        "action": "merge_provisional",
                        "charge_uid": str(target["uid"]),
                        "reason": command.reason,
                    },
                )
                return self.detail(row, source)
        if command.mode == "acknowledge_correction" and (
            row["changed_evidence"]
            or row["evidence"]["finance"]["transaction"].get("correction")
            or context.get("issue") == "correction_review"
        ):
            if row["payment_uid"]:
                raise BankingError(
                    409,
                    "finance_review_required",
                    "The correction needs review in Finance because a payment is linked.",
                )
            return self.disposition(actor, connection_uid, uid, command, kind="correction")
        if context.get("issue") != "duplicate_candidate":
            raise BankingError(
                409, "review_required", "Finance needs a stable, uncorrected source identity."
            )
        decision = {"mode": command.mode}
        if command.mode == "link_existing":
            candidate = next(
                (
                    item
                    for item in context.get("duplicate_candidates", [])
                    if uuid(item["movement_uid"]) == command.movement_uid
                ),
                None,
            )
            if not candidate:
                raise BankingError(
                    409, "stale_review", "Select a duplicate from the current review."
                )
            decision.update(
                movement_uid=str(command.movement_uid),
                expected_movement_version=candidate["movement_version"],
            )
        elif command.mode == "register_distinct":
            decision["reason"] = command.reason
        else:
            raise BankingError(409, "review_required", "Choose a duplicate decision.")
        return self.analyze(
            actor,
            connection_uid,
            uid,
            AnalyzeCharge(expected_version=row["version"]),
            decision=decision,
        )

    def merge_candidates(self, actor, source, row):
        if row["identity_kind"] != "provisional" or row["state"] != "source_review":
            return []
        return [
            self.public_row(item)
            for item in self.store.rows(
                select(BankCharge.__table__)
                .where(
                    *self.owner_scope(actor, source),
                    BankCharge.identity_kind == "provider_transaction",
                    BankCharge.movement_uid.is_not(None),
                    BankCharge.booking_date == date.fromisoformat(str(row["booking_date"])),
                    BankCharge.signed_amount == row["signed_amount"],
                    BankCharge.currency_code == row["currency_code"],
                )
                .order_by(BankCharge.uid),
                20,
            )
        ]

    def disposition(self, actor, connection_uid, uid, command, *, kind=None):
        connection, source, _, row = self.actionable(
            actor, connection_uid, uid, command.expected_version
        )
        if row["payment_uid"]:
            raise BankingError(
                409,
                "finance_review_required",
                "A linked vendor payment must be reviewed in Finance.",
            )
        reason = command.reason.strip()
        if not reason:
            raise BankingError(422, "reason_required", "Enter a reason for this decision.")
        if not row["movement_uid"] and row["state"] == "queued":
            from .charge_contracts import AnalyzeCharge

            self.analyze(actor, connection_uid, uid, AnalyzeCharge(expected_version=row["version"]))
            row = self.get(actor, source, uid)
            if not row["movement_uid"]:
                return self.detail(row, source)
        context = {"disposition": {"kind": kind or command.kind, "reason": reason}}
        row = self.change(
            row,
            connection,
            context=context,
            event={"action": "disposition", **context["disposition"]},
            values={"state": "other", "retry_at": None},
        )
        return self.detail(row, source)

    def analyze_account(self, actor, connection_uid):
        from .charge_contracts import AnalyzeCharge

        _, source = self.active(actor, connection_uid)
        rows = self.store.rows(
            select(BankCharge.__table__)
            .where(
                *self.owner_scope(actor, source),
                BankCharge.state.in_(("queued", "awaiting_bill", "retry", "partial")),
            )
            .order_by(BankCharge.retry_at, BankCharge.uid),
            1,
        )
        if not rows:
            return {"charge": None}
        row = rows[0]
        return {
            "charge": self.analyze(
                actor,
                connection_uid,
                uuid(row["uid"]),
                AnalyzeCharge(expected_version=row["version"]),
            )
        }

    def scheduled_query(self):
        return (
            select(BankCharge.__table__, SourceConnection.uid.label("connection_uid"))
            .join(
                SourceConnection,
                (SourceConnection.source_uid == BankCharge.source_uid)
                & (SourceConnection.actor_uid == BankCharge.owner_uid),
            )
            .join(
                ChargeEnrollment,
                (ChargeEnrollment.connection_uid == SourceConnection.uid)
                & (ChargeEnrollment.generation == SourceConnection.generation)
                & (ChargeEnrollment.binding_generation == SourceConnection.binding_generation),
            )
            .where(
                BankCharge.environment_uid == self.base.config.scope,
                SourceConnection.state == "active",
                ChargeEnrollment.mode.in_(("register", "automatic")),
                BankCharge.state.in_(ACTIVE),
                BankCharge.retry_at <= now(),
                or_(BankCharge.lease_until.is_(None), BankCharge.lease_until <= now()),
            )
            .order_by(BankCharge.retry_at, BankCharge.uid)
        )

    def scheduled(self, limit=3):
        from .charge_contracts import AnalyzeCharge

        rows = self.store.rows(self.scheduled_query(), limit)
        for row in rows:
            try:
                self.analyze(
                    uuid(row["owner_uid"]),
                    uuid(row["connection_uid"]),
                    uuid(row["uid"]),
                    AnalyzeCharge(expected_version=row["version"]),
                    scheduled=True,
                )
            except BankingError as exc:
                log.info("Scheduled vendor review deferred (%s)", exc.code)
                self.base.transact(
                    [self.charge_update(row).values(retry_at=now() + timedelta(hours=6))]
                )
            except Exception:
                log.exception("Scheduled vendor review could not complete")
                self.base.transact(
                    [self.charge_update(row).values(retry_at=now() + timedelta(minutes=5))]
                )
        return len(rows) == limit
