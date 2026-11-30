"""Authenticated queue and versioned Banking reconciliation actions."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request

from src.banking_connectors.charge_contracts import (
    AnalyzeCharge,
    ConfirmAllocation,
    CorrectAlias,
    Enrollment,
    RecordDisposition,
    ResolveSource,
    SelectVendor,
    State,
)
from src.banking_connectors.charges import Charges


def router(root, current, identify, provider_for):
    result = APIRouter(prefix=root + "/reconciliation/{connection_uid}")

    def charges(service):
        return Charges(
            service,
            verify_consent=lambda actor, connection, source: provider_for(
                source["provider"]
            ).verify_charge_consent(actor, connection, source),
        )

    def read(request, connection_uid):
        service, actor = current(), identify(request)
        _, source = service.connection(actor, connection_uid)
        return charges(service), actor, source

    @result.get("/settings/")
    def settings(request: Request, connection_uid: UUID):
        return charges(current()).settings(identify(request), connection_uid)

    @result.post("/settings/")
    def set_settings(request: Request, connection_uid: UUID, command: Enrollment):
        return charges(current()).set_mode(identify(request), connection_uid, command)

    @result.post("/analyze/")
    def analyze_account(request: Request, connection_uid: UUID):
        return charges(current()).analyze_account(identify(request), connection_uid)

    @result.get("/charges/")
    def queue(
        request: Request,
        connection_uid: UUID,
        state: State | Literal["open", "completed", "all"] = "open",
        page_index: int = Query(0, ge=0, le=100000),
        page_size: int = Query(25, ge=1, le=50),
    ):
        review, actor, source = read(request, connection_uid)
        return review.queue(actor, source, state, page_index, page_size)

    @result.get("/charges/{uid}/")
    def detail(request: Request, connection_uid: UUID, uid: UUID):
        review, actor, source = read(request, connection_uid)
        return review.detail(review.get(actor, source, uid), source)

    @result.post("/charges/{uid}/analyze/")
    def analyze(request: Request, connection_uid: UUID, uid: UUID, command: AnalyzeCharge):
        return charges(current()).analyze(identify(request), connection_uid, uid, command)

    @result.post("/charges/{uid}/vendor/")
    def vendor(request: Request, connection_uid: UUID, uid: UUID, command: SelectVendor):
        return charges(current()).choose_vendor(identify(request), connection_uid, uid, command)

    @result.post("/charges/{uid}/confirm/")
    def confirm(request: Request, connection_uid: UUID, uid: UUID, command: ConfirmAllocation):
        return charges(current()).confirm(identify(request), connection_uid, uid, command)

    @result.post("/charges/{uid}/source/")
    def source_decision(request: Request, connection_uid: UUID, uid: UUID, command: ResolveSource):
        return charges(current()).resolve_source(identify(request), connection_uid, uid, command)

    @result.post("/charges/{uid}/disposition/")
    def disposition(request: Request, connection_uid: UUID, uid: UUID, command: RecordDisposition):
        return charges(current()).disposition(identify(request), connection_uid, uid, command)

    @result.get("/merchant-mappings/")
    def aliases(
        request: Request, connection_uid: UUID, page_index: int = Query(0, ge=0, le=100000)
    ):
        review, _, source = read(request, connection_uid)
        return review.alias_list(source, page_index, 25)

    @result.post("/merchant-mappings/{uid}/")
    def alias(request: Request, connection_uid: UUID, uid: UUID, command: CorrectAlias):
        return charges(current()).correct_alias(identify(request), connection_uid, uid, command)

    return result
