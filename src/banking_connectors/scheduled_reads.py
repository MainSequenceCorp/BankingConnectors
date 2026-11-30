"""Run the same due-account operation from the local service and platform Job."""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select, update

from .models import SourceAccount, SourceConnection
from .runtime import BankingError, uuid
from .schedule import after_window, proposed, public_schedule, utc
from .service import guarded, now

log = logging.getLogger(__name__)


def required_sync_job():
    from mainsequence.client import Job, ResourceRelease, User
    from mainsequence.code_repository_context import require_code_repository_branch_context

    try:
        ctx = require_code_repository_branch_context("Banking transaction sync")
        if not ctx.is_authenticated_runtime:
            caller = User.get_authenticated_user_details()
            if not caller.uid or caller.is_active is False:
                raise ValueError("A hosted Banking API workload is required")
            releases = ResourceRelease.filter(release_kind="fastapi", timeout=10)
            if not any(r.workload_user_uid == caller.uid and r.code_repository_branch_uid == ctx.code_repository_branch_uid for r in releases):
                raise ValueError("The API workload does not own this Banking release")
        jobs = Job.filter(
            name="Banking transaction sync",
            timeout=10,
        )
        matches = [
            job
            for job in jobs
            if job.organization_environment_uid == ctx.organization_environment_uid
            and job.code_repository_branch_uid == ctx.code_repository_branch_uid
            and job.execution_path == "jobs/transaction_sync.py"
            and job.workload_user_uid
            and job.image_status == "ready"
            and job.task_schedule
            and getattr(job.task_schedule.schedule, "expression", None) == "0 0 * * *"
        ]
        if len(matches) == 1:
            return matches[0]
    except Exception as exc:
        log.warning("Could not resolve the Banking transaction sync Job (%s)", type(exc).__name__)
    raise BankingError(
        503, "schedule_unavailable", "Automatic sync is unavailable in this environment."
    )


def revision_guard(row):
    revision = row.get("sync_revision")
    return SourceConnection.sync_revision == (uuid(revision) if revision else None)


def row_guard(row):
    return (
        SourceConnection.uid == uuid(row["uid"]),
        SourceConnection.generation == row["generation"],
        SourceConnection.state == "active",
        revision_guard(row),
    )


def settings(provider, actor, uid, command, *, preview=False):
    provider.base.erp.admit(actor, configure=True)
    row, _ = provider.base.connection(actor, uid)
    if row["generation"] != command.expected_generation:
        raise BankingError(
            409, "grant_changed", "This account was reconnected. Reopen its settings."
        )
    current_revision = uuid(row["sync_revision"]) if row.get("sync_revision") else None
    if current_revision == command.request_uid and not preview:
        current = public_schedule(row)
        if current.get("cadence", {}).get("kind", "off") != command.frequency:
            raise BankingError(
                409,
                "schedule_changed",
                "A saved change cannot be reused for a different frequency.",
            )
        return current
    if command.expected_revision != current_revision:
        raise BankingError(409, "schedule_changed", "The schedule changed. Reload its settings.")
    values = dict(sync_plan=None, sync_start=None, sync_due=None, sync_issue=None, sync_retry=None)
    if command.frequency != "off":
        provider.active(actor, uid)
        plan, start, end = proposed(row, command.frequency, now())
        values.update(sync_plan=plan, sync_start=start, sync_due=end)
    if not preview:
        values["sync_revision"] = command.request_uid
        provider.base.transact(
            [
                guarded(
                    update(SourceConnection)
                    .where(
                        *row_guard(row),
                        SourceConnection.sync_due
                        == (utc(row["sync_due"]) if row.get("sync_due") else None),
                    )
                    .values(**values)
                    .returning(SourceConnection.uid),
                    "bank_schedule_edit",
                )
            ]
        )
    return public_schedule({**row, **values})


@dataclass(frozen=True)
class ScheduledRead:
    row: dict
    start: datetime
    end: datetime
    request_uid: UUID

    @classmethod
    def from_row(cls, row):
        start, end = utc(row["sync_start"]), utc(row["sync_due"])
        key = f"banking/{row['uid']}/{row['generation']}/{start.isoformat()}/{end.isoformat()}"
        return cls(row, start, end, uuid5(NAMESPACE_URL, key))

    @property
    def date_from(self):
        # Include late bookings on the previous bank day and both boundary dates.
        return self.start.astimezone(
            ZoneInfo(self.row["sync_plan"]["rule"]["time_zone"])
        ).date() - timedelta(days=1)

    @property
    def date_through(self):
        return self.end.astimezone(ZoneInfo(self.row["sync_plan"]["rule"]["time_zone"])).date()

    def guard(self):
        return (*row_guard(self.row), SourceConnection.sync_due == self.end)

    def completion(self, run_uid):
        plan, due = after_window(self.row["sync_plan"], self.end)
        return dict(
            sync_start=self.end,
            sync_due=due,
            sync_plan=plan,
            sync_retry=None,
            sync_issue=None,
            last_window={
                "start": self.start.isoformat(),
                "end": self.end.isoformat(),
                "run_uid": str(run_uid),
            },
        )


def due_accounts(base, after_uid=None, limit=50):
    stamp = now()
    query = (
        select(SourceConnection.__table__, SourceAccount.adapter_key)
        .join(SourceAccount, SourceAccount.uid == SourceConnection.source_uid)
        .where(
            SourceAccount.environment_uid == base.config.scope,
            SourceConnection.state == "active",
            SourceConnection.sync_due <= stamp,
            or_(SourceConnection.sync_issue.is_(None), SourceConnection.sync_issue != "renew"),
            or_(SourceConnection.sync_retry.is_(None), SourceConnection.sync_retry <= stamp),
        )
        .order_by(SourceConnection.uid)
    )
    if after_uid:
        query = query.where(SourceConnection.uid > uuid(after_uid))
    return base.store.rows(query, limit)


def run_batch(base, provider_for, after_uid=None, *, limit=5):
    """Visit each subscriber once per pass, oldest unfinished window first."""
    from .charges import Charges

    page = due_accounts(base, after_uid, limit)
    completed = deferred = 0
    for row in page:
        uid, actor = uuid(row["uid"]), uuid(row["actor_uid"])
        for _ in range(4):
            work = ScheduledRead.from_row(row)
            try:
                provider = provider_for("distyra")
                provider.sync(actor, uid, work)
            except BankingError as exc:
                if exc.code in {"source_changed", "sync_in_progress"}:
                    break
                issue = "retry"
                if exc.code == "provider_quota":
                    issue = "quota"
                elif exc.code == "provider_consent" or exc.status == 403:
                    issue = "renew"
                defer_read(base, work, issue)
                deferred += 1
                break
            except Exception:
                log.exception("Scheduled bank read could not finish")
                defer_read(base, work, "retry")
                deferred += 1
                break
            completed += 1
            row = base.store.one(
                select(SourceConnection.__table__).where(
                    SourceConnection.uid == uid,
                    SourceConnection.state == "active",
                    SourceConnection.generation == row["generation"],
                    SourceConnection.sync_due <= now(),
                )
            )
            if not row:
                break
        else:
            # The grant allows four unattended reads per day. Keep the rest due.
            defer_read(base, ScheduledRead.from_row(row), "quota")
    review = Charges(base, verify_consent=lambda actor, connection, source:
                     provider_for(source["provider"]).verify_charge_consent(actor, connection, source))
    return {
        "reconciliation_due": review.scheduled(),
        "completed": completed,
        "deferred": deferred,
        "cursor": str(page[-1]["uid"]) if len(page) == limit else None,
    }


def defer_read(base, work, issue):
    stamp = now()
    retry = (stamp + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    base.transact(
        [update(SourceConnection).where(*work.guard()).values(sync_retry=retry, sync_issue=issue)]
    )
