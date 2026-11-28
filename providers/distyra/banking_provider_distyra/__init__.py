"""Distyra Connect read-only account information adapter."""

import json
import re
from datetime import datetime
from decimal import Decimal
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from banking_provider_contracts import (
    Account,
    Authorization,
    Consent,
    Observation,
    Page,
    ProviderError,
    ProviderFailure,
    ProviderMode,
)

CREATE_REJECTIONS = {
    "account_deletion_pending", "business_verification_pending", "business_verification_required",
    "connect_mode_unavailable", "connect_unconfigured", "connect_sandbox_unconfigured",
    "insufficient_scope", "invalid_bank_id", "invalid_country", "invalid_key", "invalid_request",
    "missing_authorization", "plan_upgrade_required", "suspended", "test_mode_unsupported",
    "unauthorized", "unknown_aspsp", "validation_failed",
}


def error_code(value):
    return value if isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", value) else None


def safe_request_id(value):
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value) and not value.startswith("sk_"):
        return value
    return None


def response_failure(response, *, creating=False):
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    code = error_code(payload.get("error"))
    status = response.status_code
    confirmed = creating and (
        status == 402 or (status in {400, 401, 403, 422} and code in CREATE_REJECTIONS)
    )
    return ProviderFailure(
        status, code,
        safe_request_id(response.headers.get("X-Request-Id")) or safe_request_id(payload.get("request_id")),
        confirmed_rejection=confirmed,
    )


class Distyra:
    contract_major = 1
    key = "distyra"
    adapter_key = "distyra_connect_v1"
    label = "Distyra Connect"
    origin = "https://api.distyra.com"
    key_env = "DYSTRA_API_KEY"
    authorization_hosts = (
        "api.distyra.com",
        "portal.distyra.com",
        "auth.enablebanking.com",
        "tilisy.enablebanking.com",
    )

    @staticmethod
    def credential_mode(value: str) -> ProviderMode | None:
        if value.startswith("sk_test_"):
            return "sandbox" if re.fullmatch(r"sk_test_[A-Za-z0-9_-]{8,248}", value) else None
        return "live" if re.fullmatch(r"sk_[A-Za-z0-9_-]{8,248}", value) else None

    def __init__(self, key, *, client=None):
        self.client = client
        self.key_value = key

    def request(self, method, path, **kwargs):
        headers = dict(kwargs.pop("headers", {}), Authorization=f"Bearer {self.key_value}")
        try:
            if self.client is None:
                with httpx.Client(base_url=self.origin, timeout=20, trust_env=False) as client:
                    response = client.request(
                        method, "/v1/connect/" + path, headers=headers, **kwargs
                    )
            else:
                response = self.client.request(
                    method, "/v1/connect/" + path, headers=headers, **kwargs
                )
        except httpx.RequestError as exc:
            raise ProviderError(
                503, "provider_unavailable", "The bank data service could not be reached"
            ) from exc
        if response.status_code not in {200, 201, 204}:
            status, code, message = {
                429: (429, "provider_quota", "The bank data fetch limit was reached"),
                402: (409, "provider_billing", "The bank data service declined this operation for billing"),
                409: (409, "provider_consent", "Check the bank connection or renew consent"),
            }.get(response.status_code, (502, "provider_rejected", "The bank data service rejected the request"))
            raise ProviderError(
                status, code, message, failure=response_failure(response, creating=method == "POST" and path == "connections")
            )
        try:
            body = (
                {}
                if response.status_code == 204
                else json.loads(response.content, parse_float=Decimal)
            )
            if not isinstance(body, dict):
                raise ValueError
        except ValueError as exc:
            raise ProviderError(
                502, "provider_response", "Unexpected bank data response", failure=response_failure(response)
            ) from exc
        return body, response.headers

    def banks(self, country):
        result, _ = self.request(
            "GET", "aspsps", params={"country": country, "psu_type": "business"}
        )
        rows = result.get("aspsps")
        if not isinstance(rows, list):
            raise ProviderError(502, "provider_response", "Unexpected bank listing")
        return [
            {"key": row["bank_id"], "name": row["name"]}
            for row in rows
            if row.get("bank_id") and row.get("name")
        ]

    def start(self, country, bank, request_id):
        data, headers = self.request(
            "POST",
            "connections",
            json={
                "country": country,
                "bank_id": bank,
                "psu_type": "business",
                "mode": "own",
            },
            headers={"Idempotency-Key": request_id},
        )
        try:
            url = data["authorization_url"]
            address = urlsplit(url)
            if (
                address.scheme != "https"
                or not address.hostname
                or address.username
                or address.password
            ):
                raise ValueError
            return Authorization(str(UUID(data["connection_id"])), url)
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError(
                502, "provider_response", "Unexpected bank authorization",
                failure=ProviderFailure(None, request_id=safe_request_id(headers.get("X-Request-Id"))),
            ) from exc

    def consent(self, reference, country, bank):
        data, _ = self.request("GET", f"connections/{UUID(reference)}")
        if (
            data.get("id") != reference
            or data.get("country") != country
            or data.get("bank_id") != bank
            or data.get("mode") != "own"
            or data.get("psu_type") != "business"
            or data.get("status") not in {"pending", "active", "error", "expired", "revoked"}
        ):
            raise ProviderError(
                502, "provider_response", "Bank authorization does not match the reviewed request"
            )
        expires_at = data.get("consent_expires_at")
        try:
            expiry = datetime.fromisoformat(expires_at) if expires_at else None
            if expiry is not None and expiry.utcoffset() is None:
                raise ValueError
        except (TypeError, ValueError) as exc:
            raise ProviderError(502, "provider_response", "Unexpected consent expiry") from exc
        bank_name = data.get("aspsp_name")
        name = bank_name.strip() if isinstance(bank_name, str) else ""
        return Consent(reference, bank, data["status"], expiry, bank_name=name or None)

    def accounts(self, reference):
        data, _ = self.request(
            "GET", f"connections/{UUID(reference)}/accounts", params={"balances": "false"}
        )
        return [
            Account(
                row["account_id"],
                row.get("account_key"),
                row.get("account_key_basis"),
                row.get("holder_name"),
                row.get("currency"),
                row.get("iban_masked"),
                row.get("account_key_basis") == "duplicate" or row.get("shares_iban") is True,
                account_kind="current",
                holder_type=row.get("account_type")
                if row.get("account_type") in ("personal", "business")
                else None,
            )
            for row in data.get("accounts", [])
            if row.get("account_id") and row.get("cash_account_type") == "CACC"
        ]

    def transactions(self, reference, account, start, through, continuation):
        query = (
            {"continuation": continuation}
            if continuation
            else {
                "account_id": account,
                "date_from": start.isoformat(),
                "date_to": through.isoformat(),
                "resumable": "true",
            }
        )
        data, headers = self.request(
            "GET",
            f"connections/{UUID(reference)}/transactions",
            params=dict(query, enrich="false"),
        )
        if not isinstance(data.get("transactions"), list) or any(
            row.get("account_id") != account for row in data["transactions"]
        ):
            raise ProviderError(
                502, "provider_response", "Transaction pull does not match the approved account"
            )
        remaining = headers.get("Connect-Fetch-Remaining", "")
        return Page(
            tuple(normalize(row) for row in data["transactions"]),
            data.get("continuation"),
            data.get("complete") is True,
            data.get("partial") is True or data.get("truncated") is True,
            int(remaining) if remaining.isdigit() else None,
        )

    def revoke(self, reference, request_id):
        self.request(
            "DELETE", f"connections/{UUID(reference)}", headers={"Idempotency-Key": request_id}
        )


def normalize(row):
    if row.get("status") != "BOOK" or not row.get("booking_date"):
        return Observation(None, None, "not_booked")
    direction, amount = row.get("credit_debit"), row.get("amount")
    if direction not in {"CRDT", "DBIT"} or type(amount) not in {int, Decimal}:
        return Observation(None, None, "unknown_amount")
    amount = Decimal(amount)
    if not amount.is_finite() or not amount or (amount > 0) != (direction == "CRDT"):
        return Observation(None, None, "unknown_amount")
    structured = row.get("structured_reference") or {}
    identity = row.get("entry_reference") if row.get("id_source") == "entry_reference" else None
    return Observation(
        identity,
        {
            "booking_status": "booked",
            "booking_date": row["booking_date"],
            "value_date": row.get("value_date"),
            "signed_amount": format(amount, "f"),
            "currency_code": row.get("currency"),
            "structured_reference": structured.get("reference"),
            "remittance_text": "\n".join(row.get("remittance_information", []))[:1024] or None,
            "counterparty_name": row.get("counterparty_name"),
            "counterparty_identifier": row.get("counterparty_iban"),
        },
        diagnostic=None if identity else "unstable_identity",
    )
