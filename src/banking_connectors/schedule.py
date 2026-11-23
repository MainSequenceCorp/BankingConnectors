"""Account schedule settings and window boundaries. All stored instants are UTC."""

from datetime import UTC, datetime, time, timedelta
from typing import Literal
from uuid import UUID

from pydantic import Field

from .contracts import BINDING, Input

SYNC_ZONE = "UTC"
SYNC_TIME = "00:00"


class ScheduleChange(Input):
    binding: Literal[BINDING]
    expected_generation: int = Field(ge=1)
    expected_revision: UUID | None
    request_uid: UUID
    frequency: Literal["off", "daily", "weekly"]


def utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def first_window(rule, stamp):
    day = utc(stamp).date()
    weekly = rule["cadence"]["kind"] == "weekly"
    if weekly:
        day -= timedelta(days=day.weekday())
    previous = datetime.combine(day, time.min, UTC)
    return previous, previous + timedelta(days=7 if weekly else 1)


def proposed(row, frequency, stamp):
    """Freeze already due windows. Subsequent revisions apply in time order."""
    rule = {"cadence": {"kind": frequency, "local_time": SYNC_TIME}, "time_zone": SYNC_ZONE}
    start, end = first_window(rule, stamp)
    current = row.get("sync_plan") or {}
    if row.get("sync_due") and utc(row["sync_due"]) <= stamp:
        changes = [*current.get("changes", []), {"at": stamp.isoformat(), "rule": rule}]
        return {**current, "changes": changes}, utc(row["sync_start"]), utc(row["sync_due"])
    if row.get("sync_due") and current.get("advanced"):
        start = utc(row["sync_start"])
    return (
        {"rule": rule, "advanced": bool(row.get("sync_due") and current.get("advanced"))},
        start,
        end,
    )


def after_window(plan, end):
    rule = plan["rule"]
    _, due = first_window(rule, end)
    pending = list(plan.get("changes", []))
    while pending and due > utc(pending[0]["at"]):
        change = pending.pop(0)
        rule = change["rule"]
        _, due = first_window(rule, utc(change["at"]))
    return {"rule": rule, "changes": pending, "advanced": True}, due


def public_schedule(row):
    if not row.get("sync_due") or not row.get("sync_plan"):
        return {"mode": "manual"}
    plan = row["sync_plan"]
    rule = plan["changes"][-1]["rule"] if plan.get("changes") else plan["rule"]
    return {
        **rule,
        "mode": "scheduled",
        "status": "paused" if row.get("sync_issue") == "renew" else "active",
        "next_run_at": utc(row["sync_due"]).isoformat(),
        "window_start": utc(row["sync_start"]).isoformat(),
        "issue": row.get("sync_issue"),
        "retry_at": utc(row["sync_retry"]).isoformat() if row.get("sync_retry") else None,
    }
