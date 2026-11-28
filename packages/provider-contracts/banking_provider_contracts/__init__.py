"""Provider interfaces consumed by BankingConnectors and its optional wheels."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal, Protocol

ProviderMode = Literal["sandbox", "live"]


@dataclass(frozen=True)
class ProviderFailure:
    http_status: int | None
    code: str | None = None
    request_id: str | None = None
    confirmed_rejection: bool = False


class ProviderError(Exception):
    def __init__(self, status: int, code: str, message: str, *, failure: ProviderFailure | None = None):
        super().__init__(message)
        self.status, self.code = status, code
        self.failure = failure


@dataclass(frozen=True)
class Account:
    reference: str
    stable_key: str | None
    stable_basis: str | None
    label: str | None
    currency: str | None
    masked_identifier: str | None
    ambiguous: bool
    account_kind: str | None = None
    holder_type: Literal["personal", "business"] | None = None


@dataclass(frozen=True)
class Consent:
    reference: str
    bank: str
    status: str
    expires_at: datetime | None
    bank_name: str | None = None


@dataclass(frozen=True)
class Authorization:
    reference: str
    url: str


@dataclass(frozen=True)
class Observation:
    identity: str | None
    transaction: dict | None
    diagnostic: str | None = None


@dataclass(frozen=True)
class Page:
    observations: tuple[Observation, ...]
    continuation: str | None
    complete: bool
    incomplete: bool
    remaining: int | None


class BankAdapterV1(Protocol):
    contract_major: int
    key: str
    adapter_key: str
    label: str
    key_env: str
    authorization_hosts: tuple[str, ...]

    @staticmethod
    def credential_mode(value: str) -> ProviderMode | None: ...

    def banks(self, country: str) -> list[dict]: ...
    def start(self, country: str, bank: str, request_id: str) -> Authorization: ...
    def consent(self, reference: str, country: str, bank: str) -> Consent: ...
    def accounts(self, reference: str) -> list[Account]: ...
    def transactions(
        self, reference: str, account: str, start: date, through: date, continuation: str | None
    ) -> Page: ...
    def revoke(self, reference: str, request_id: str) -> None: ...
