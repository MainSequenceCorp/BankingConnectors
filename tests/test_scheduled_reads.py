from datetime import UTC, datetime
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from jobs.transaction_sync import hosted_batch
from jobs.transaction_sync import main as run_sync_job
from pydantic import ValidationError
from sqlalchemy import create_engine, insert, update

from src.banking_connectors.contracts import BINDING
from src.banking_connectors.models import Base, SourceAccount, SourceConnection
from src.banking_connectors.runtime import BankingError
from src.banking_connectors.schedule import ScheduleChange, after_window, proposed, public_schedule
from src.banking_connectors.scheduled_reads import ScheduledRead, required_sync_job, run_batch


def stamp(day, hour=0, minute=0):
    return datetime(2026, 11, day, hour, minute, tzinfo=UTC)


class SubscriptionTests(TestCase):
    def test_hosted_job_calls_its_branch_api_with_the_platform_assigned_name(self):
        branch = str(uuid4())
        release = Mock(code_repository_branch_uid=branch, release_kind="fastapi")
        release.name = "app"
        release.request.return_value.json.return_value = {"completed": 0, "cursor": None}
        context = SimpleNamespace(is_authenticated_runtime=True, code_repository_branch_uid=branch)
        with (
            patch("src.banking_connectors.connector_base.require_job_context", return_value=(context, str(uuid4()))),
            patch("mainsequence.client.ResourceRelease.filter", return_value=[release]) as resolve,
        ):
            self.assertEqual(hosted_batch()(None)["completed"], 0)
            resolve.assert_called_once_with(release_kind="fastapi", timeout=12)
            self.assertEqual(release.request.call_args.args, ("POST", "/api/connector/v1/scheduled-reads/run/"))
            resolve.return_value = [release, release]
            with self.assertRaisesRegex(RuntimeError, "resolve the Banking API"):
                hosted_batch()

    def test_job_lookup_requires_a_verified_release_when_context_comes_from_git(self):
        branch, scope, api_uid, actor_uid = (str(uuid4()) for _ in range(4))
        ctx = SimpleNamespace(code_repository_branch_uid=branch, organization_environment_uid=scope,
                              is_authenticated_runtime=False)
        caller = SimpleNamespace(identity_type="workload", is_active=True, uid=actor_uid, resource_release_uid=api_uid)
        release = SimpleNamespace(uid=api_uid, workload_user_uid=actor_uid, code_repository_branch_uid=branch)
        job = SimpleNamespace(code_repository_branch_uid=branch, organization_environment_uid=scope,
                              execution_path="jobs/transaction_sync.py", workload_user_uid=str(uuid4()), image_status="ready",
                              task_schedule=SimpleNamespace(schedule=SimpleNamespace(expression="0 0 * * *")))
        with (
            patch("mainsequence.code_repository_context.require_code_repository_branch_context", return_value=ctx),
            patch("mainsequence.client.User.get_authenticated_user_details", return_value=caller),
            patch("mainsequence.client.ResourceRelease.filter", return_value=[release]),
            patch("mainsequence.client.Job.filter", return_value=[job]) as find_job,
        ):
            self.assertIs(required_sync_job(), job)
            find_job.assert_called_once_with(name="Banking transaction sync", timeout=10)
            with patch.object(release, "workload_user_uid", str(uuid4())), self.assertRaises(BankingError):
                required_sync_job()

    def test_release_check_reads_only_the_readiness_endpoint(self):
        release = Mock()
        release.request.return_value.json.return_value = {"ready": True}
        with patch("sys.argv", ["transaction_sync.py"]), patch("jobs.transaction_sync.banking_release", return_value=release):
            run_sync_job()
        release.request.assert_called_once()
        self.assertEqual(release.request.call_args.args, ("GET", "/api/connector/v1/scheduled-reads/readiness/"))

    def test_one_runner_reads_only_due_subscriptions(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        db = self.enterContext(engine.begin())

        def rows(query, limit=1):
            return [dict(row) for row in db.execute(query.limit(limit)).mappings()]

        store = SimpleNamespace(rows=rows, one=lambda query: next(iter(rows(query)), None))
        base = SimpleNamespace(store=store, config=SimpleNamespace(scope=uuid4()))
        source_ids = {}
        for frequency in ("daily", "weekly", "off"):
            source = uuid4()
            db.execute(
                insert(SourceAccount).values(
                    uid=source,
                    environment_uid=base.config.scope,
                    installation_uid=uuid4(),
                    company_uid=uuid4(),
                    adapter_key="distyra_connect_v1",
                    fingerprint=source.hex,
                    masked_label="Checking",
                    currency_code="EUR",
                )
            )
            state = {}
            if frequency != "off":
                plan, start, due = proposed({}, frequency, stamp(27, 12))
                state = dict(sync_plan=plan, sync_start=start, sync_due=due, sync_revision=uuid4())
            uid = source_ids[frequency] = uuid4()
            db.execute(
                insert(SourceConnection).values(
                    uid=uid,
                    source_uid=source,
                    actor_uid=uuid4(),
                    generation=1,
                    binding_generation=1,
                    state="active",
                    open_request_uid=uuid4(),
                    destination_uid=uuid4(),
                    **state,
                )
            )
        called = []

        def completed(actor, uid, work):
            called.append(uid)
            db.execute(
                update(SourceConnection).where(*work.guard()).values(**work.completion(uuid4()))
            )

        provider = SimpleNamespace(sync=completed)
        for day in (28, 29, 30):
            called.clear()
            with patch("src.banking_connectors.scheduled_reads.now", return_value=stamp(day, 0, 7)):
                result = run_batch(base, lambda key: provider)
                self.assertEqual(result["deferred"], 0)
                self.assertCountEqual(
                    called,
                    [source_ids["daily"], source_ids["weekly"]]
                    if day == 30
                    else [source_ids["daily"]],
                )
                self.assertEqual(run_batch(base, lambda key: provider)["completed"], 0)

    def test_shared_midnight_with_independent_daily_and_monday_subscriptions(self):
        for frequency, start, end in (("daily", 24, 25), ("weekly", 23, 30)):
            with self.subTest(frequency=frequency):
                plan, lower, upper = proposed({}, frequency, stamp(24, 13))
                self.assertEqual((lower, upper), (stamp(start), stamp(end)))
                self.assertEqual(plan["rule"]["time_zone"], "UTC")
                self.assertEqual(plan["rule"]["cadence"]["local_time"], "00:00")

    def test_late_job_and_retry_use_same_identity_and_period(self):
        plan, start, end = proposed({}, "daily", stamp(23, 22))
        row = dict(uid=uuid4(), generation=2, sync_start=start, sync_due=end, sync_plan=plan)
        first, retry = ScheduledRead.from_row(row), ScheduledRead.from_row(row)
        self.assertEqual(first.request_uid, retry.request_uid)
        self.assertEqual(first.end, stamp(24))
        next_window = first.completion(uuid4())
        self.assertEqual(next_window["sync_start"], stamp(24))
        self.assertEqual(next_window["sync_due"], stamp(25))

    def test_edit_keeps_missed_windows_then_bridges_to_weekly(self):
        original, start, due = proposed({}, "daily", stamp(22, 19))
        row = dict(sync_plan=original, sync_start=start, sync_due=due)
        changed, start, due = proposed(row, "weekly", stamp(24, 13))
        self.assertEqual((start, due), (stamp(22), stamp(23)))
        self.assertEqual(
            public_schedule({**row, "sync_plan": changed})["cadence"]["kind"], "weekly"
        )
        changed, next_due = after_window(changed, due)
        self.assertEqual(next_due, stamp(24))
        changed, next_due = after_window(changed, next_due)
        self.assertEqual(next_due, stamp(30))
        self.assertEqual(changed["rule"]["cadence"]["kind"], "weekly")

    def test_users_can_only_select_a_subscription(self):
        payload = dict(
            binding=BINDING, expected_generation=1, expected_revision=None, request_uid=uuid4()
        )
        for extra in (
            {"frequency": "hourly"},
            {"frequency": "daily", "time_zone": "UTC"},
            {"frequency": "weekly", "local_time": "20:00"},
            {"frequency": "daily", "date_from": "2026-11-01"},
        ):
            with self.assertRaises(ValidationError):
                ScheduleChange(**payload, **extra)
        for frequency in ("off", "daily", "weekly"):
            self.assertEqual(ScheduleChange(**payload, frequency=frequency).frequency, frequency)
