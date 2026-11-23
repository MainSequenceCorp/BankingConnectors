"""Versioned file adapters. Finance consumes only the normalized transaction."""

import csv
import io
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from pydantic import ValidationError

from ..contracts import Transaction

MAX_BYTES = 10 * 1024 * 1024
MAX_ROWS = 10_000


class InvalidExport(ValueError):
    pass


@dataclass(frozen=True)
class Statement:
    account_identifier: str | None
    transactions: tuple[Transaction, ...]


class BankAdapterV1(Protocol):
    key: str
    format: str
    label: str

    def parse_statement(self, content: bytes, fingerprint) -> Statement: ...


def distinct_fields(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise InvalidExport("A JSON object contains a duplicate field")
    return values


def invalid_number(_):
    raise InvalidExport("Amounts must be finite decimal values")


def text_or_none(value):
    return value if value not in (None, "") else None


def normalize_row(row, fingerprint, position):
    if not isinstance(row, dict) or row.get("bulkSummary") not in (None, "", False):
        raise InvalidExport(f"Row {position} is not an individual booking")
    amount = row.get("amount")
    if type(amount) not in (Decimal, str, int):
        raise InvalidExport(f"Row {position} has an invalid amount")
    try:
        return Transaction(
            booking_status=row.get("status") or "booked",
            booking_date=text_or_none(row.get("bookingDate")),
            value_date=text_or_none(row.get("valueDate")),
            signed_amount=str(amount),
            currency_code=row.get("currency"),
            structured_reference=text_or_none(row.get("creditorReference")),
            end_to_end_reference=text_or_none(row.get("endToEndReference")),
            remittance_text=text_or_none(row.get("remittanceInformation")),
            counterparty_name=text_or_none(row.get("counterpartyName")),
            counterparty_fingerprint=(
                fingerprint(row["counterpartyIban"]) if row.get("counterpartyIban") else None
            ),
            correction=text_or_none(row.get("correction")),
        )
    except (ValidationError, ValueError, TypeError) as exc:
        raise InvalidExport(
            f"Row {position} has an invalid booking date, currency or amount"
        ) from exc


class ErsteGeorgeJSON:
    key = "erste_george_json_v1"
    format = "json"
    label = "Erste George Business JSON"

    def parse_statement(self, content, fingerprint):
        try:
            document = json.loads(
                content.decode("utf-8-sig"),
                parse_float=Decimal,
                parse_constant=invalid_number,
                object_pairs_hook=distinct_fields,
            )
        except (UnicodeError, ValueError, RecursionError) as exc:
            raise InvalidExport("Expected a supported George Business JSON profile") from exc
        if (
            not isinstance(document, dict)
            or set(document) - {"accountIban", "transactions"}
            or not isinstance(document.get("transactions"), list)
        ):
            raise InvalidExport("Unsupported George Business JSON profile")
        rows = document["transactions"]
        if not 0 < len(rows) <= MAX_ROWS:
            raise InvalidExport("A statement must contain between 1 and 10,000 bookings")
        identifier = document.get("accountIban")
        if identifier is not None and not isinstance(identifier, str):
            raise InvalidExport("The exported account identifier is invalid")
        return Statement(
            identifier,
            tuple(normalize_row(row, fingerprint, index) for index, row in enumerate(rows, 1)),
        )


class ReferenceCSV:
    key = "reference_csv_v1"
    format = "csv"
    label = "Reference CSV"

    def parse_statement(self, content, fingerprint):
        try:
            reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
            if not reader.fieldnames or not {
                "accountIban",
                "bookingDate",
                "amount",
                "currency",
            } <= set(reader.fieldnames):
                raise InvalidExport("Unsupported reference CSV profile")
            rows = []
            identifier = None
            for position, row in enumerate(reader, 1):
                if position > MAX_ROWS or None in row or not row["accountIban"]:
                    raise InvalidExport("Invalid reference CSV row or statement size")
                identifier = identifier or row["accountIban"]
                if fingerprint(identifier) != fingerprint(row["accountIban"]):
                    raise InvalidExport("A statement must contain a single source account")
                rows.append(normalize_row(row, fingerprint, position))
        except (UnicodeError, csv.Error) as exc:
            raise InvalidExport("Invalid reference CSV") from exc
        if not rows:
            raise InvalidExport("A statement needs at least one booking")
        return Statement(identifier, tuple(rows))


ADAPTERS: dict[str, BankAdapterV1] = {
    adapter.key: adapter for adapter in (ErsteGeorgeJSON(), ReferenceCSV())
}
