"""Banking review commands accept versioned choices from the saved Finance snapshot."""

from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

from .contracts import MONEY, Input

VERSION = Annotated[int, Field(strict=True, ge=1)]
Mode = Literal["off", "manual", "register", "automatic"]
State = Literal[
    "queued",
    "source_review",
    "vendor_review",
    "awaiting_bill",
    "ready",
    "retry",
    "partial",
    "allocated",
    "other",
    "merged",
]


class Enrollment(Input):
    mode: Mode
    expected_generation: VERSION


class AnalyzeCharge(Input):
    expected_version: VERSION
    party_uid: UUID | None = None
    merchant_query: str | None = Field(default=None, min_length=1, max_length=250)
    cursor: str | None = Field(default=None, max_length=500)


class SelectVendor(Input):
    expected_version: VERSION
    party_uid: UUID
    remember: bool = False


class AllocationChoice(Input):
    invoice_uid: UUID
    amount: MONEY


class ConfirmAllocation(Input):
    expected_version: VERSION
    request_uid: UUID
    payment_uid: UUID | None = None
    allocations: list[AllocationChoice] = Field(max_length=25)

    @model_validator(mode="after")
    def validate_amounts(self):
        if not self.allocations and not self.payment_uid:
            raise ValueError("Select at least one bill or an already allocated payment")
        if len({line.invoice_uid for line in self.allocations}) != len(self.allocations):
            raise ValueError("Select each bill only once")
        if any(Decimal(line.amount) <= 0 for line in self.allocations):
            raise ValueError("Allocations must be positive")
        return self


class ResolveSource(Input):
    expected_version: VERSION
    mode: Literal[
        "link_existing", "register_distinct", "merge_provisional", "acknowledge_correction"
    ]
    movement_uid: UUID | None = None
    reason: str | None = Field(default=None, min_length=1, max_length=500)

    @model_validator(mode="after")
    def validate_choice(self):
        movement = self.mode in ("link_existing", "merge_provisional")
        reason = self.mode != "link_existing"
        if movement != bool(self.movement_uid) or reason != bool(
            self.reason and self.reason.strip()
        ):
            raise ValueError("Select a duplicate or explain why the booking is distinct")
        return self


class RecordDisposition(Input):
    expected_version: VERSION
    kind: Literal["bank_fee", "internal_transfer", "other"]
    reason: str = Field(min_length=1, max_length=500)


class CorrectAlias(Input):
    expected_version: VERSION
    charge_uid: UUID
    party_uid: UUID
