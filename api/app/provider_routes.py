"""Operator and preview endpoints for installed bank providers."""

from datetime import date, timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import Field, model_validator

from src.banking_connectors.contracts import BINDING, TOKEN, ConnectionInput, Input
from src.banking_connectors.providers import now


class StartConsent(Input):
    binding: Literal[BINDING]
    operating_company_uid: UUID
    request_uid: UUID
    country: str = Field(pattern="^[A-Z]{2}$")
    bank: str = Field(min_length=1, max_length=128)


class SelectAccount(Input):
    binding: Literal[BINDING]
    account_key: str = Field(min_length=1, max_length=256)


class LinkAccount(Input):
    binding: Literal[BINDING]
    account_key: str | None = Field(default=None, min_length=1, max_length=256)
    bank_account_uid: UUID | None
    request_uid: UUID


class CancelConsent(Input):
    binding: Literal[BINDING]
    request_uid: UUID


class ResumeConsent(Input):
    binding: Literal[BINDING]


class SyncInput(Input):
    binding: Literal[BINDING]
    request_uid: UUID
    date_from: date
    date_through: date

    @model_validator(mode="after")
    def bounded_range(self):
        if not self.date_from <= self.date_through <= now().date() or (
            self.date_through - self.date_from > timedelta(days=30)
        ):
            raise ValueError("Select at most 31 days ending today or earlier")
        return self


class RunPreview(Input):
    binding: Literal[BINDING]
    connection_uid: UUID
    cursor: TOKEN | None = None
    limit: int = Field(default=25, strict=True, ge=1, le=50)


def router(root, provider_for, identify):
    routes = APIRouter(prefix=root)

    @routes.get("/banking/providers/{key}/banks/")
    def banks(key: str, request: Request, binding: Literal[BINDING], operating_company_uid: UUID, country: str = "AT"):
        return {"items": provider_for(key).banks(identify(request), operating_company_uid, country)}

    @routes.get("/banking/providers/{key}/authorizations/")
    def pending(key: str, request: Request, binding: Literal[BINDING], operating_company_uid: UUID):
        return {"attempt": provider_for(key).pending(identify(request), operating_company_uid)}

    @routes.post("/banking/providers/{key}/authorizations/", status_code=201)
    def start(key: str, request: Request, command: StartConsent):
        return provider_for(key).start(identify(request), command)

    @routes.get("/banking/providers/{key}/authorizations/{attempt_uid}/")
    def status(key: str, attempt_uid: UUID, request: Request, binding: Literal[BINDING]):
        return provider_for(key).status(identify(request), attempt_uid)

    @routes.post("/banking/providers/{key}/authorizations/{attempt_uid}/resume/")
    def resume(key: str, attempt_uid: UUID, request: Request, command: ResumeConsent):
        return provider_for(key).resume(identify(request), attempt_uid)

    @routes.post("/banking/providers/{key}/authorizations/{attempt_uid}/cancel/")
    def cancel(key: str, attempt_uid: UUID, request: Request, command: CancelConsent):
        return provider_for(key, cleanup=True).cancel(identify(request), attempt_uid, command.request_uid)

    @routes.post("/banking/providers/{key}/authorizations/{attempt_uid}/account/", status_code=201)
    def approve(key: str, attempt_uid: UUID, request: Request, command: SelectAccount):
        return provider_for(key).approve(identify(request), attempt_uid, command.account_key)

    @routes.get("/banking/providers/{key}/authorizations/{attempt_uid}/link-options/")
    def link_options(key: str, attempt_uid: UUID, request: Request, binding: Literal[BINDING]):
        return provider_for(key).link_options(identify(request), attempt_uid)

    @routes.post("/banking/providers/{key}/authorizations/{attempt_uid}/link/")
    def link_account(key: str, attempt_uid: UUID, request: Request, command: LinkAccount):
        return provider_for(key).link(identify(request), attempt_uid, command)

    @routes.post("/banking/providers/{key}/authorizations/{attempt_uid}/grant/")
    def open_grant(key: str, attempt_uid: UUID, request: Request, command: ConnectionInput):
        return provider_for(key).open(identify(request), attempt_uid, command)

    @routes.post("/banking/providers/{key}/connections/{connection_uid}/sync/", status_code=201)
    def sync(key: str, connection_uid: UUID, request: Request, command: SyncInput):
        return provider_for(key).sync(identify(request), connection_uid, command)

    @routes.post("/banking/providers/{key}/sync/{run_uid}/preview/")
    def preview(key: str, run_uid: UUID, request: Request, command: RunPreview):
        return provider_for(key).preview(
            identify(request),
            command.connection_uid,
            run_uid,
            command.cursor,
            command.limit,
        )

    return routes
