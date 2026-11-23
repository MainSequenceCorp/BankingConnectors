"""Read-only coverage from Distyra's public business bank directory."""

from functools import lru_cache
from time import monotonic
from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, Field, StringConstraints, ValidationError

from .runtime import BankingError

COVERAGE_URL = "https://api.distyra.com/v1/connect/coverage"
COUNTRY_PATTERN = r"^[A-Z]{2}$"
MAX_COVERAGE_BYTES = 1024 * 1024
CACHE_SECONDS = 300


class CoverageCountry(BaseModel):
    country: str = Field(pattern=COUNTRY_PATTERN)


class CoverageBank(CoverageCountry):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class BusinessCoverage(BaseModel):
    psu_type: Literal["business"]
    countries: list[CoverageCountry] = Field(max_length=249)
    banks: list[CoverageBank] = Field(max_length=10_000)


@lru_cache(maxsize=1)
def _fetch_coverage(_cache_window: int) -> BusinessCoverage:
    try:
        with httpx.stream("GET", COVERAGE_URL, timeout=5, trust_env=False) as response:
            response.raise_for_status()
            payload = bytearray()
            for chunk in response.iter_bytes(chunk_size=64 * 1024):
                payload.extend(chunk)
                if len(payload) > MAX_COVERAGE_BYTES:
                    raise BankingError(502, "coverage_response", "The bank directory returned an unexpected response")
    except httpx.HTTPError as exc:
        raise BankingError(503, "coverage_unavailable", "The bank directory is temporarily unavailable") from exc
    try:
        return BusinessCoverage.model_validate_json(payload)
    except ValidationError as exc:
        raise BankingError(502, "coverage_response", "The bank directory returned an unexpected response") from exc


def business_bank_coverage(country: str | None):
    coverage = _fetch_coverage(int(monotonic() // CACHE_SECONDS))
    countries = sorted({row.country for row in coverage.countries})
    names = {bank.name for bank in coverage.banks if bank.country == country}
    return {
        "countries": countries,
        "items": [{"name": name} for name in sorted(names, key=lambda name: (name.casefold(), name))],
    }
