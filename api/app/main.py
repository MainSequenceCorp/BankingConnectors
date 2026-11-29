"""BankingConnectors statement and provider API."""

import asyncio
import ipaddress
import logging
import sys
from contextlib import asynccontextmanager, suppress
from functools import lru_cache
from hmac import compare_digest
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from mainsequence.client import User
from mainsequence.client.exceptions import BadRequestError
from mainsequence.server.fastapi import install_request_identity
from src.banking_connectors.charges import Charges
from src.banking_connectors.connector_base import connector_manifest as build_manifest
from src.banking_connectors.contracts import (
    BINDING,
    CAPABILITY,
    CONNECTOR,
    DISTYRA_ADAPTER_KEY,
    LEGACY_FILE_ADAPTER_KEYS,
    CloseInput,
    PreviewInput,
    RedeemInput,
    Transaction,
)
from src.banking_connectors.connector_base import worker_run_receipt
from src.banking_connectors.coverage import COUNTRY_PATTERN, business_bank_coverage
from src.banking_connectors.providers import (
    ProviderService,
    configured_providers,
    installed_providers,
)
from src.banking_connectors.runtime import ERP, PEER_HEADER, BankingError, Config, Store, uuid
from src.banking_connectors.schedule import ScheduleChange
from src.banking_connectors.scheduled_reads import (
    due_accounts,
    required_sync_job,
    run_batch,
    settings,
)
from src.banking_connectors.service import Service

from .charge_routes import router as charge_routes
from .provider_routes import router as provider_routes

ROOT = "/api/connector/v1"


class ScheduledBatch(BaseModel):
    cursor: UUID | None = None


class SelectedBooking(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reference: UUID
    review: str = Field(min_length=32, max_length=4096)
    commit: str | None = Field(default=None, min_length=32, max_length=4096)


def loopback(request):
    try:
        origin = request.headers.get("origin")
        parsed = urlsplit(origin) if origin else None
        hosts = {"127.0.0.1", "::1", "localhost"}
        return (
            request.client is not None
            and ipaddress.ip_address(request.client.host).is_loopback
            and request.url.hostname in hosts
            and (
                parsed is None
                or (
                    parsed.scheme in {"http", "https"}
                    and parsed.hostname in hosts
                    and not (
                        parsed.path
                        or parsed.username
                        or parsed.password
                        or parsed.query
                        or parsed.fragment
                    )
                )
            )
        )
    except ValueError:
        return False


def create_app(*, local=False):
    async def local_schedule_loop():
        while True:
            await asyncio.sleep(15)
            try:
                if await asyncio.to_thread(lambda: due_accounts(current(), limit=1)
                                           or current().store.one(Charges(current()).scheduled_query())):
                    child = await asyncio.create_subprocess_exec(
                        sys.executable, "-m", "jobs.transaction_sync", "--local",
                    )
                    try:
                        await child.wait()
                    finally:
                        if child.returncode is None:
                            child.terminate()
                            await child.wait()
            except Exception:
                logging.getLogger(__name__).exception("Local banking scheduler could not check due accounts")

    @asynccontextmanager
    async def lifespan(_app):
        worker = asyncio.create_task(local_schedule_loop()) if local else None
        try:
            yield
        finally:
            if worker:
                worker.cancel()
                with suppress(asyncio.CancelledError):
                    await worker

    application = FastAPI(title="BankingConnectors", version="0.1.0", lifespan=lifespan)

    @lru_cache(maxsize=1)
    def current():
        try:
            config = Config.load(local=local)
        except (KeyError, ValueError, RuntimeError) as exc:
            raise BankingError(503, "runtime_unavailable", "Banking runtime is unavailable. Check the launcher logs.") from exc
        return Service(config, Store(config), ERP(config))

    def provider_catalog():
        return configured_providers(local)

    def provider_for(key, *, cleanup=False):
        configuration = None if cleanup else provider_catalog().get(key)
        factory = installed_providers().get(key) if cleanup else configuration and configuration.factory
        if not factory:
            raise BankingError(404, "provider_unavailable", "This banking provider is unavailable")
        return ProviderService(current(), key, factory, configuration=configuration, local=local)

    def identify(request, *, peer=False):
        if local:
            if not loopback(request) or request.headers.get("authorization"):
                raise BankingError(
                    403, "loopback_required", "Use the signed-in local BankingConnectors launcher"
                )
            if peer and not compare_digest(
                request.headers.get(PEER_HEADER, "").encode(), current().config.peer_token.encode()
            ):
                raise BankingError(403, "forbidden", "Connector peer authentication is required")
            identity = User.get_authenticated_user_details()
            if identity.is_active is False or getattr(identity, "identity_type", None) not in (
                None,
                "human",
            ):
                raise BankingError(403, "forbidden", "An active Main Sequence person is required")
            return uuid(identity.uid)
        config = current().config
        if getattr(request.state, "organization_environment_uid", None) != str(config.scope):
            raise BankingError(403, "forbidden", "Banking Environment mismatch")
        caller = User.get_logged_user()
        if peer:
            if uuid(caller.uid) != config.erp_workload:
                raise BankingError(403, "forbidden", "The approved ERP workload is required")
            return uuid(caller.uid)
        actor = User.get_requester() or caller
        if uuid(actor.uid) == config.erp_workload:
            raise BankingError(403, "forbidden", "A bank connection requires a person")
        return uuid(actor.uid)

    @application.exception_handler(BankingError)
    async def error(_request, exc):
        return JSONResponse({"error": exc.error_document()}, status_code=exc.status)

    @application.exception_handler(RequestValidationError)
    async def invalid(_request, _exc):
        return JSONResponse(
            {"error": {"code": "invalid_request", "message": "Invalid banking request"}},
            status_code=422,
        )

    @application.exception_handler(BadRequestError)
    async def constraint(_request, _exc):
        return JSONResponse(
            {
                "error": {
                    "code": "source_changed",
                    "message": "Banking state changed. Reload and retry.",
                }
            },
            status_code=409,
        )

    @application.get("/healthz")
    def health():
        return {"status": "running"}

    @application.get(ROOT + "/manifest/")
    def manifest(request: Request):
        if local and not loopback(request):
            raise BankingError(403, "loopback_required", "Connector metadata is loopback-only")
        return build_manifest(
            CONNECTOR,
            {
                CAPABILITY: {
                    "operations": ["preview", "resolve", "commit"],
                    "result_schema": Transaction.model_json_schema(),
                }
            },
            providers=[
                {
                    "key": provider.factory.key,
                    "adapter_key": provider.factory.adapter_key,
                    "label": provider.factory.label,
                    "mode": provider.mode,
                }
                for provider in provider_catalog().values()
            ],
            adapters=[],
        )

    @application.get(ROOT + "/configuration/")
    def configuration(request: Request):
        return current().erp.configuration_access(identify(request))

    @application.get(ROOT + "/operating-companies/")
    def operating_companies(request: Request, page_index: int = Query(0, ge=0, le=100000)):
        return current().erp.operating_companies(identify(request), page_index=page_index)

    @application.get(ROOT + "/banking/coverage/")
    def coverage(request: Request, country: str | None = Query(None, pattern=COUNTRY_PATTERN)):
        current().erp.admit(identify(request))
        return business_bank_coverage(country)

    @application.get(ROOT + "/banking/source-accounts/")
    def accounts(request: Request, binding: Literal[BINDING]):
        return {"items": current().accounts(identify(request))}

    @application.post(ROOT + "/banking/source-accounts/", status_code=410, include_in_schema=False)
    @application.post(ROOT + "/connections/", status_code=410, include_in_schema=False)
    @application.post(ROOT + "/banking/statements/", status_code=410, include_in_schema=False)
    def retired_file_workflow(request: Request):
        current().erp.admit(identify(request))
        raise BankingError(410, "statement_upload_retired", "Connect to your bank to bring in new transactions")

    @application.post(ROOT + "/banking/source-accounts/{source_uid}/deliver/")
    def deliver_source(request: Request, source_uid: UUID):
        actor = identify(request)
        service = current()
        installation, generation = service.erp.admit(actor, configure=True)
        source = service.source(source_uid)
        if uuid(source["installation_uid"]) != installation:
            raise BankingError(404, "unknown_source", "Bank source account is unavailable")
        evidence = {
            **service.public_account(source),
            "account_fingerprint": source["fingerprint"],
            "requires_existing_account": source["adapter_key"] not in (LEGACY_FILE_ADAPTER_KEYS | {DISTYRA_ADAPTER_KEY}),
        }
        return service.erp.deliver(actor, installation, generation, [
            {"purpose": "source", "reference": str(source_uid), "evidence": evidence},
        ])

    @application.get(ROOT + "/connections/")
    def connections(request: Request, binding: Literal[BINDING]):
        return {"items": current().connections(identify(request))}

    @application.post(ROOT + "/connections/{uid}/automatic-sync/preview/")
    def preview_schedule(request: Request, uid: UUID, command: ScheduleChange):
        return settings(provider_for("distyra", cleanup=command.frequency == "off"), identify(request), uid, command, preview=True)

    @application.get(ROOT + "/connections/{uid}/sync-history/")
    def sync_history(request: Request, uid: UUID, binding: Literal[BINDING]):
        return provider_for("distyra").scheduled_history(identify(request), uid)

    @application.post(ROOT + "/connections/{uid}/automatic-sync/")
    def save_schedule(request: Request, uid: UUID, command: ScheduleChange):
        actor = identify(request)
        if not local and command.frequency != "off":
            required_sync_job()
        return settings(provider_for("distyra", cleanup=command.frequency == "off"), actor, uid, command)

    def scheduled_service(request: Request):
        if local:
            raise BankingError(403, "forbidden", "The Banking Job workload is required")
        service = current()
        if getattr(request.state, "organization_environment_uid", None) != str(service.config.scope):
            raise BankingError(403, "forbidden", "The Banking Job workload is required")
        job = required_sync_job()
        if str(User.get_logged_user().uid) != str(job.workload_user_uid):
            raise BankingError(403, "forbidden", "The Banking Job workload is required")
        return service

    @application.get(ROOT + "/scheduled-reads/readiness/", include_in_schema=False)
    def scheduled_readiness(request: Request, job_run_uid: UUID | None = None):
        scheduled_service(request)
        return worker_run_receipt(required_sync_job(), job_run_uid) if job_run_uid else {"ready": True}

    @application.post(ROOT + "/scheduled-reads/run/", include_in_schema=False)
    def scheduled_reads(request: Request, command: ScheduledBatch):
        return run_batch(scheduled_service(request), provider_for, command.cursor, limit=1)

    @application.post(ROOT + "/connections/{uid}/disconnect/")
    def disconnect(request: Request, uid: UUID, command: CloseInput):
        actor = identify(request)
        service = current()
        connection, source = service.connection(actor, uid, admit=False)
        if source["adapter_key"] in LEGACY_FILE_ADAPTER_KEYS:
            return service.close(actor, uid, command)
        for key, provider in installed_providers().items():
            if provider.adapter_key == source["adapter_key"]:
                return ProviderService(service, key, provider, local=local).close(actor, uid, command)
        result = service.close(actor, uid, command)
        grant = service.provider_grant(connection)
        if result["state"] == "closed" and grant and not grant["revoked"]:
            return {**result, "state": "closing", "upstream_revocation_pending": True}
        return result

    @application.get(ROOT + "/banking/statements/{uid}/")
    def get_statement(request: Request, uid: UUID, connection_uid: UUID):
        _, _, row = current().statement(identify(request), connection_uid, uid)
        return current().public_statement(row)

    @application.post(ROOT + "/sources/banking.transactions/preview/")
    def preview(request: Request, command: PreviewInput):
        return current().preview(identify(request), command)

    @application.post(ROOT + "/banking/bookings/deliver/")
    def deliver_booking(request: Request, command: SelectedBooking):
        actor = identify(request)
        service = current()
        installation, generation = service.erp.admit(actor)
        items = []
        for purpose, token in (("resolve", command.review), ("commit", command.commit)):
            if token is None:
                continue
            claim = service.unseal(actor, purpose, token)
            provider = claim["context"].get("provider")
            evidence = provider_for(provider).redeem(actor, claim) if provider else service.redeem(
                actor, RedeemInput(binding=BINDING, actor_uid=actor, claim_token=token, purpose=purpose), claim=claim)
            if provider and Charges(service).protects(evidence):
                raise BankingError(409, "charge_review_required", "Open this booked debit in Banking Reconciliation.")
            if items and evidence != items[0]["evidence"]:
                raise BankingError(409, "stale_review", "The selected booking has changed")
            items.append({"purpose": purpose, "reference": str(command.reference), "evidence": evidence})
        return service.erp.deliver(actor, installation, generation, items)

    application.include_router(provider_routes(ROOT, provider_for, identify))
    application.include_router(charge_routes(ROOT, current, identify, provider_for))
    if not local:
        install_request_identity(application)
    return application


def create_local_app():
    return create_app(local=True)


app = create_app()
