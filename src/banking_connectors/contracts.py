"""Bank-independent HTTP and evidence contracts."""

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

CAPABILITY = "banking.transactions"
CONNECTOR = "banking"
BINDING = "banking.finance.bank-reconciliation"
DIGEST = Annotated[str, Field(pattern="^[0-9a-f]{64}$")]
MONEY = Annotated[str, Field(pattern=r"^-?(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,12})?$", strict=True)]
CURRENCY = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
TOKEN = Annotated[str, Field(min_length=32, max_length=4096)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Transaction(Input):
    booking_status: Literal["booked", "pending"]
    booking_date: date | None
    value_date: date | None = None
    signed_amount: MONEY
    currency_code: CURRENCY
    structured_reference: str | None = Field(default=None, max_length=140)
    end_to_end_reference: str | None = Field(default=None, max_length=140)
    remittance_text: str | None = Field(default=None, max_length=1024)
    counterparty_name: str | None = Field(default=None, max_length=250)
    counterparty_fingerprint: DIGEST | None = None
    correction: Literal["reversal", "correction"] | None = None

    @model_validator(mode="after")
    def booked_amount(self):
        if not Decimal(self.signed_amount) or (
            self.booking_status == "booked" and self.booking_date is None
        ):
            raise ValueError("Require a nonzero amount and a booking date for booked movements")
        return self


class AccountInput(Input):
    binding: Literal[BINDING]
    operating_company_uid: UUID
    adapter_key: str = Field(min_length=1, max_length=64)
    account_identifier: str = Field(min_length=10, max_length=80)
    currency_code: CURRENCY
    label: str = Field(min_length=1, max_length=100)


class ConnectionInput(Input):
    binding: Literal[BINDING]
    source_account_uid: UUID
    request_uid: UUID


class CloseInput(Input):
    binding: Literal[BINDING]
    expected_generation: int = Field(strict=True, ge=1)
    request_uid: UUID


class PreviewInput(Input):
    binding: Literal[BINDING]
    connection_uid: UUID
    statement_uid: UUID
    cursor: TOKEN | None = None
    limit: int = Field(default=25, strict=True, ge=1, le=50)


class RedeemInput(Input):
    binding: Literal[BINDING]
    actor_uid: UUID
    claim_token: TOKEN
    purpose: Literal["resolve", "commit"]
