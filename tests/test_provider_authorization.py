import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hmac import digest as hmac_digest
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
from banking_provider_contracts import Account, Authorization, Consent, ProviderError, ProviderFailure
from banking_provider_distyra import Distyra
from metatables.compiled_sql.v1 import GuardedStatement
from sqlalchemy import create_engine, insert, select, update

from src.banking_connectors.contracts import BINDING, ConnectionInput
from src.banking_connectors.models import (
    Base,
    ProviderAuthorizationAttempt,
    ProviderCredential,
    ProviderGrant,
    SourceAccount,
    SourceConnection,
)
from src.banking_connectors.providers import ProviderService
from src.banking_connectors.runtime import FENCE_PATH, BankingError, ERP, canonical
from src.banking_connectors.service import Service, instant


class BankingConfigurationAccessTests(TestCase):
    def test_unregistered_workflow_loads_configuration_without_admitting_actions(self):
        actor = uuid4()
        erp = ERP(SimpleNamespace(scope=uuid4(), erp_release=uuid4(), local_origin=None))
        peer = Mock()
        peer.request.return_value.status_code = 404
        peer.request.return_value.json.return_value = {"error": {"code": "integration_not_found"}}
        with patch("src.banking_connectors.runtime.ResourceRelease.by_uid", return_value=peer):
            self.assertEqual(erp.configuration_access(actor), {
                "can_read": False, "can_configure": False, "erp_status": "inactive",
            })
            peer.request.assert_called_once()
            with self.assertRaises(BankingError) as denied:
                erp.admit(actor, configure=True)
        self.assertEqual(denied.exception.status, 404)

    def test_erp_timeout_loads_configuration_without_configure_access(self):
        erp = ERP(SimpleNamespace(scope=uuid4(), erp_release=uuid4(), local_origin=None))
        with patch("src.banking_connectors.runtime.ResourceRelease.by_uid", side_effect=TimeoutError):
            self.assertEqual(erp.configuration_access(uuid4()), {
                "can_read": False, "can_configure": False, "erp_status": "unavailable",
            })

    def test_requester_handoff_matches_the_inbound_person(self):
        actor = uuid4()
        with patch("src.banking_connectors.runtime.User.get_logged_user", return_value=SimpleNamespace(uid=actor)):
            self.assertTrue(ERP.acts_for_requester("/admission/", {"actor_uid": str(actor)}))
            self.assertFalse(ERP.acts_for_requester("/admission/", {"actor_uid": str(uuid4())}))
            self.assertFalse(ERP.acts_for_requester(FENCE_PATH, {"actor_uid": str(actor), "action": "close"}))

    def test_hosted_admission_waits_for_erp_with_the_signed_requester(self):
        actor, scope, installation = uuid4(), uuid4(), uuid4()
        erp = ERP(SimpleNamespace(scope=scope, erp_release=uuid4(), local_origin=None))
        peer = Mock()
        peer.request.return_value.status_code = 200
        peer.request.return_value.json.return_value = {
            "binding": BINDING,
            "environment_uid": str(scope),
            "binding_generation": 1,
            "installation_uid": str(installation),
        }
        with (
            patch("src.banking_connectors.runtime.ResourceRelease.by_uid", return_value=peer),
            patch("src.banking_connectors.runtime.User.get_logged_user", return_value=SimpleNamespace(uid=actor)),
        ):
            self.assertEqual(erp.admit(actor, configure=True), (installation, 1))
        self.assertEqual(peer.request.call_args.kwargs["timeout"], 25)
        self.assertIs(peer.request.call_args.kwargs["act_for_requester"], True)

    def test_operating_company_lookup_preserves_the_requester_with_a_longer_timeout(self):
        actor = uuid4()
        erp = ERP(SimpleNamespace(erp_release=uuid4(), local_origin=None))
        peer = Mock()
        peer.request.return_value.status_code = 200
        peer.request.return_value.json.return_value = {"items": []}
        with (
            patch("src.banking_connectors.runtime.ResourceRelease.by_uid", return_value=peer),
            patch("src.banking_connectors.runtime.User.get_logged_user", return_value=SimpleNamespace(uid=actor)),
        ):
            self.assertEqual(erp.operating_companies(actor), {"items": []})
        self.assertEqual(peer.request.call_args.kwargs["timeout"], 25)
        self.assertEqual(peer.request.call_args.kwargs["ready_timeout"], 30)
        self.assertIs(peer.request.call_args.kwargs["act_for_requester"], True)


class AuthorizationRecoveryTests(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, clear=True))
        config = SimpleNamespace(scope=uuid4(), seal_key=bytes(32))
        factory = SimpleNamespace(authorization_hosts=("bank.example",))
        self.service = ProviderService(Service(config, Mock(), Mock()), "distyra", factory, local=True)
        self.attempt = {
            "uid": uuid4(),
            "request_uid": uuid4(),
            "country": "AT",
            "bank": "fixture-bank",
            "state": "creating",
            "provider_reference": None,
            "encrypted_url": None,
            "expires_at": datetime.now(UTC) + timedelta(minutes=20),
        }
        self.credential = {"mode": "live"}
        self.redirect = Authorization(str(uuid4()), "https://authorize.bank.example/consent?state=fixture")
        self.provider = self.enterContext(patch.object(self.service, "call", return_value=self.redirect))

    def test_rejected_hostname_reuses_sealed_authorization_after_exact_allowlisting(self):
        with self.assertLogs("src.banking_connectors.providers", level="WARNING") as logs:
            with self.assertRaises(BankingError) as blocked:
                self.service.complete_start(self.attempt, self.credential)

        self.assertEqual(blocked.exception.code, "authorization_origin")
        [write] = self.service.store.write.call_args.args[0]
        stored = write.statement.compile().params
        self.assertEqual(stored["provider_reference"], self.redirect.reference)
        self.assertNotIn(self.redirect.url, stored.values())
        self.assertNotIn(self.redirect.url, blocked.exception.message)
        self.assertNotIn(self.redirect.url, "\n".join(logs.output))
        self.assertEqual(
            self.service.unseal(stored["encrypted_url"], "url", self.attempt["uid"]), self.redirect.url
        )
        persisted = self.attempt | {
            "provider_reference": stored["provider_reference"],
            "encrypted_url": stored["encrypted_url"],
        }
        self.assertNotIn("authorization_url", self.service.public_attempt(persisted, include_link=True))
        actor = uuid4()
        with patch.object(self.service, "attempt", return_value=(persisted, self.credential)) as lookup:
            with patch.dict(os.environ, BANKING_PROVIDER_DISTYRA_AUTH_HOSTS="authorize.bank.example"):
                pending = self.service.resume(actor, self.attempt["uid"])

        lookup.assert_called_once_with(actor, self.attempt["uid"])
        self.assertEqual(pending, {
            "uid": self.attempt["uid"], "state": "pending", "authorization_url": self.redirect.url,
        })
        self.provider.assert_called_once_with(
            self.credential, "start", "AT", "fixture-bank", str(self.attempt["request_uid"])
        )

    def test_existing_reference_without_sealed_url_does_not_start_another_authorization(self):
        self.attempt["provider_reference"] = self.redirect.reference
        with self.assertRaises(BankingError) as blocked:
            self.service.complete_start(self.attempt, self.credential)

        self.assertEqual(blocked.exception.status, 409)
        self.provider.assert_not_called()
        self.service.store.write.assert_not_called()

    def test_authorization_status_returns_display_metadata_for_account_selection(self):
        row = self.attempt | {"state": "pending", "selected": None}
        consent = Consent(self.redirect.reference, "test-bank", "active", row["expires_at"], "Example Bank")
        account = Account(
            "selection-key", "private-stable-key", "iban", "Example holder",
            "EUR", "•••• 7201", False, "current", "personal",
        )
        self.enterContext(patch.object(self.service, "attempt", return_value=(row, self.credential)))
        self.enterContext(patch.object(self.service, "active_accounts", return_value=(consent, [account])))

        status = self.service.status(uuid4(), row["uid"])

        self.assertEqual(status["bank_name"], "Example Bank")
        self.assertEqual(status["accounts"], [{
            "key": "selection-key",
            "masked_label": "•••• 7201",
            "currency_code": "EUR",
            "holder_name": "Example holder",
            "account_kind": "current",
            "holder_type": "personal",
        }])


class DistyraFailureTests(TestCase):
    def test_rejection_keeps_the_provider_code_and_header_request_id(self):
        response = httpx.Response(402, json={
            "error": "insufficient_credit", "request_id": "req_body", "detail": "private diagnostics",
        }, headers={"X-Request-Id": "req_header"})
        with httpx.Client(base_url=Distyra.origin, transport=httpx.MockTransport(lambda _: response)) as client:
            adapter = Distyra("sk_test_fixture", client=client)
            with self.assertRaises(ProviderError) as blocked:
                adapter.start("AT", "fixture-bank", str(uuid4()))
            with self.assertRaises(ProviderError) as read_blocked:
                adapter.accounts(str(uuid4()))

        self.assertEqual(blocked.exception.code, "provider_billing")
        self.assertEqual(blocked.exception.failure, ProviderFailure(402, "insufficient_credit", "req_header", True))
        self.assertNotIn("private diagnostics", str(blocked.exception))
        self.assertFalse(read_blocked.exception.failure.confirmed_rejection)

    def test_in_flight_reply_preserves_body_id_and_stays_uncertain(self):
        response = httpx.Response(409, json={
            "error": "idempotency_key_in_flight", "request_id": "req_in_flight",
        })
        with httpx.Client(base_url=Distyra.origin, transport=httpx.MockTransport(lambda _: response)) as client:
            with self.assertRaises(ProviderError) as busy:
                Distyra("sk_test_fixture", client=client).start("AT", "fixture-bank", str(uuid4()))
        self.assertEqual(busy.exception.failure, ProviderFailure(409, "idempotency_key_in_flight", "req_in_flight"))


class ExpiredSetupTests(TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 23, 19, 22, tzinfo=UTC)
        self.enterContext(patch("src.banking_connectors.providers.now", return_value=self.now))
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)

        self.actor, self.company, installation = uuid4(), uuid4(), uuid4()
        config = SimpleNamespace(
            scope=uuid4(), seal_key=bytes(32), legacy_local_key=None, erp_release=uuid4(), local_origin=None,
        )
        erp = Mock()
        erp.admit.return_value = (installation, 2)
        store = Mock(rows=Mock(side_effect=self.rows), one=Mock(side_effect=self.one), write=Mock(side_effect=self.write))
        self.service = ProviderService(
            Service(config, store, erp),
            "distyra",
            SimpleNamespace(adapter_key="distyra_connect_v1"),
            configuration=SimpleNamespace(mode="live"),
            local=True,
        )
        self.attempt_uid = uuid4()
        self.reference = "existing-consent"
        self.credential = {
            "uid": uuid4(),
            "environment_uid": config.scope,
            "installation_uid": installation,
            "company_uid": self.company,
            "provider": "distyra",
            "mode": "live",
            "key_id": "fixture",
            "encrypted_key": "fixture",
        }
        self.write([
            insert(ProviderCredential).values(**self.credential),
            insert(ProviderAuthorizationAttempt).values(
                uid=self.attempt_uid, credential_uid=self.credential["uid"], request_uid=uuid4(),
                actor_uid=self.actor, binding_generation=2, state="pending", country="AT", bank="fixture-bank",
                provider_reference=self.reference, expires_at=self.now - timedelta(minutes=1), selected=None,
                encrypted_url=self.service.seal(
                    "https://bank.example/expired", "url", self.attempt_uid,
                ),
            ),
        ])
        self.account = Account("account-one", "stable-one", "iban", "Account holder", "EUR", "•••• 7201", False)
        self.consent_expires_at = self.now + timedelta(days=30)
        self.consent = Consent(
            self.reference, "fixture-bank", "active", self.consent_expires_at, "Example Bank",
        )
        self.provider = self.enterContext(patch.object(self.service, "call", side_effect=self.call_provider))

    def rows(self, query, limit=1):
        with self.engine.connect() as db:
            return [dict(row) for row in db.execute(query.limit(limit)).mappings()]

    def one(self, query):
        rows = self.rows(query)
        return rows[0] if rows else None

    def write(self, statements):
        with self.engine.begin() as db:
            for statement in statements:
                if isinstance(statement, GuardedStatement):
                    result = db.execute(statement.statement)
                    self.assertEqual(len(result.all()), statement.expect_rows)
                else:
                    db.execute(statement)

    def call_provider(self, credential, method, reference, *args):
        self.assertEqual(credential["uid"], self.credential["uid"])
        self.assertEqual(reference, self.reference)
        if method == "consent":
            self.assertEqual(args, ("AT", "fixture-bank"))
            return self.consent
        self.assertEqual(method, "accounts")
        return [self.account]

    def unstarted_attempt(self):
        attempt = ProviderAuthorizationAttempt
        self.write([update(attempt).where(attempt.uid == self.attempt_uid).values(
            state="creating", provider_reference=None, encrypted_url=None,
            expires_at=self.now + timedelta(minutes=10),
        )])
        return self.one(select(attempt.__table__).where(attempt.uid == self.attempt_uid))

    def test_rejected_attempt_is_recorded_and_replays_without_contacting_provider(self):
        attempt = self.unstarted_attempt()
        self.provider.side_effect = BankingError(
            409, "provider_billing", "Billing declined",
            provider_failure=ProviderFailure(402, "insufficient_credit", "req_fixture", True),
        )
        with self.assertRaises(BankingError) as first:
            self.service.resume(self.actor, self.attempt_uid)

        self.assertIsNone(self.service.pending(self.actor, self.company))
        response = self.service.status(self.actor, self.attempt_uid)
        self.assertEqual(response["state"], "rejected")
        self.assertEqual(response["error"], {
            "code": "provider_billing", "message": "Billing declined",
            "provider_code": "insufficient_credit", "provider_request_id": "req_fixture",
            "authorization_outcome": "rejected",
        })
        stored = self.one(select(ProviderAuthorizationAttempt.__table__))
        self.assertIsNone(stored["start_lease_until"])
        self.assertIsNone(stored["provider_reference"])
        self.assertEqual(stored["provider_failure"]["provider"]["http_status"], 402)

        command = SimpleNamespace(operating_company_uid=self.company, request_uid=attempt["request_uid"],
                                  country="AT", bank="fixture-bank")
        with self.assertRaises(BankingError) as replay:
            self.service.start(self.actor, command)
        self.assertEqual(replay.exception.error_document(), first.exception.error_document())
        self.provider.assert_called_once()

    def test_ambiguous_reply_is_recoverable_with_the_same_provider_request_key(self):
        attempt = self.unstarted_attempt()
        self.service.factory.authorization_hosts = ("bank.example",)
        self.provider.side_effect = [
            BankingError(502, "provider_rejected", "Request outcome unknown",
                         provider_failure=ProviderFailure(503, "idempotency_unavailable", "req_uncertain")),
            Authorization(str(uuid4()), "https://bank.example/approved"),
        ]
        with self.assertRaises(BankingError) as rejected:
            self.service.resume(self.actor, self.attempt_uid)
        self.assertNotIn("authorization_outcome", rejected.exception.error_document())
        self.assertEqual(self.service.pending(self.actor, self.company)["state"], "creating")
        stored = self.one(select(ProviderAuthorizationAttempt.__table__))
        self.assertIsNone(stored["start_lease_until"])
        self.assertEqual(stored["provider_failure"]["provider"]["request_id"], "req_uncertain")

        resumed = self.service.resume(self.actor, self.attempt_uid)
        self.assertEqual(resumed["state"], "pending")
        self.assertEqual([call.args[-1] for call in self.provider.call_args_list], [str(attempt["request_uid"])] * 2)

    def test_active_consent_survives_expired_setup_through_connection(self):
        recovered = self.service.pending(self.actor, self.company)
        self.assertIsNotNone(recovered)
        self.assertEqual(recovered["uid"], self.attempt_uid)
        self.assertEqual(recovered["state"], "active")
        self.assertEqual(recovered["bank_name"], "Example Bank")
        self.assertEqual([account["key"] for account in recovered["accounts"]], [self.account.reference])
        self.assertNotIn("authorization_url", recovered)
        with self.assertRaises(BankingError):
            self.service.resume(self.actor, self.attempt_uid)

        reviewed = self.service.status(self.actor, self.attempt_uid)
        self.assertEqual(reviewed["state"], "active")
        self.assertEqual([account["key"] for account in reviewed["accounts"]], [self.account.reference])
        approved = self.service.approve(self.actor, self.attempt_uid, self.account.reference)
        approved_attempt = self.service.pending(self.actor, self.company)
        self.assertEqual(approved_attempt["uid"], self.attempt_uid)
        self.assertEqual(approved_attempt["state"], "approved")
        self.assertEqual(str(approved_attempt["approved_source_uid"]), str(approved["uid"]))
        self.assertNotIn("authorization_url", approved_attempt)
        command = ConnectionInput(binding=BINDING, source_account_uid=approved["uid"], request_uid=uuid4())
        opened = self.service.open(self.actor, self.attempt_uid, command)

        self.assertEqual(opened["state"], "active")
        [listed] = self.service.base.connections(self.actor)
        self.assertEqual(listed["bank_name"], "Example Bank")
        self.assertNotIn("approved_account", listed)
        self.assertEqual(opened["sync_configuration"], {"mode": "manual"})
        self.assertEqual(listed["sync_configuration"], opened["sync_configuration"])
        grant = self.one(select(ProviderGrant.__table__))
        self.assertEqual(grant["attempt_uid"], self.attempt_uid)
        self.assertEqual(instant(grant["expires_at"]), self.consent_expires_at)
        self.assertIsNone(self.service.pending(self.actor, self.company))
        self.assertEqual(len(self.rows(select(ProviderAuthorizationAttempt.__table__), 2)), 1)

    def test_reconnect_matches_provider_identity_across_consent_references(self):
        first = self.service.approve(self.actor, self.attempt_uid, self.account.reference)
        template = self.one(select(ProviderAuthorizationAttempt.__table__))
        for stable_key, same_source in ((self.account.stable_key, True), ("different-account", False)):
            self.attempt_uid = uuid4()
            self.reference = str(uuid4())
            self.account = replace(self.account, reference=str(uuid4()), stable_key=stable_key)
            self.consent = replace(self.consent, reference=self.reference)
            self.write([insert(ProviderAuthorizationAttempt).values({
                **template, "uid": self.attempt_uid, "request_uid": uuid4(), "selected": None,
                "provider_reference": self.reference, "state": "pending",
            })])
            linked = self.service.approve(self.actor, self.attempt_uid, self.account.reference)
            self.assertEqual(linked["uid"] == first["uid"], same_source)

    def test_upgrade_reuses_legacy_finance_reference(self):
        config = self.service.config
        config.legacy_local_key = b"A" * 32
        installation = self.credential["installation_uid"]
        parts = ["live", str(installation), self.consent.bank, self.account.currency, self.account.stable_key]
        fingerprint = hmac_digest(config.legacy_local_key, canonical(parts), "sha256").hex()
        source_uid = uuid4()
        self.write([insert(SourceAccount).values(
            uid=source_uid, environment_uid=config.scope, company_uid=self.company,
            installation_uid=installation, adapter_key=self.service.factory.adapter_key,
            currency_code=self.account.currency, fingerprint=fingerprint, masked_label="Bank account",
        )])
        self.service.approve(self.actor, self.attempt_uid, self.account.reference)
        config.legacy_local_key = None
        self.service.approve(self.actor, self.attempt_uid, self.account.reference)
        [source] = self.rows(select(SourceAccount.__table__), 2)
        self.assertEqual(source["uid"], source_uid)
        self.assertEqual(source["fingerprint"], fingerprint)
        self.assertEqual(source["provider_account_key"], self.account.stable_key)

    def test_expired_setup_requires_active_unexpired_provider_consent(self):
        for state, deadline in (
            ("pending", None),
            ("revoked", None),
            ("active", self.now),
            ("active", None),
        ):
            with self.subTest(state=state, deadline=deadline):
                self.consent = Consent(self.reference, "fixture-bank", state, deadline)
                self.provider.reset_mock()
                self.assertIsNone(self.service.pending(self.actor, self.company))
                status = self.service.status(self.actor, self.attempt_uid)
                self.assertEqual(status["state"], "revoked" if state == "revoked" else "expired")
                self.assertFalse(status.get("accounts"))
                with self.assertRaises(BankingError):
                    self.service.approve(self.actor, self.attempt_uid, self.account.reference)
                self.assertTrue(self.provider.called)
                self.assertTrue(all(call.args[1] == "consent" for call in self.provider.call_args_list))
                self.assertIsNone(self.one(select(SourceAccount.__table__)))

    def test_expired_setup_keeps_actor_company_and_generation_scope(self):
        self.assertIsNone(self.service.pending(uuid4(), self.company))
        self.assertIsNone(self.service.pending(self.actor, uuid4()))
        self.service.base.erp.admit.return_value = (self.credential["installation_uid"], 3)
        self.assertIsNone(self.service.pending(self.actor, self.company))
        with self.assertRaises(BankingError) as conflict:
            self.service.status(self.actor, self.attempt_uid)
        self.assertEqual(conflict.exception.code, "grant_changed")
        self.provider.assert_not_called()

    def test_finish_rechecks_recovered_consent_after_account_selection(self):
        approved = self.service.approve(self.actor, self.attempt_uid, self.account.reference)
        self.consent = Consent(self.reference, "fixture-bank", "revoked", None)
        self.provider.reset_mock()
        command = ConnectionInput(binding=BINDING, source_account_uid=approved["uid"], request_uid=uuid4())

        with self.assertRaises(BankingError):
            self.service.open(self.actor, self.attempt_uid, command)

        self.assertEqual([call.args[1] for call in self.provider.call_args_list], ["consent"])
        self.service.base.erp.fence.assert_not_called()
        self.assertIsNone(self.one(select(SourceConnection.__table__)))
        self.assertIsNone(self.one(select(ProviderGrant.__table__)))

    def test_link_retries_activation_with_the_same_finance_account(self):
        erp = self.service.base.erp
        erp.fence.side_effect = [BankingError(503, "erp_unavailable", "Try again"), None]
        finance_uid = uuid4()
        erp.bank_account_options.return_value = {
            "items": [{"uid": finance_uid, "display_name": "Operating account"}],
            "currency_code": "EUR",
            "linked_account_uid": finance_uid,
        }
        command = SimpleNamespace(
            account_key=self.account.reference, bank_account_uid=finance_uid, request_uid=uuid4(),
        )
        with self.assertRaises(BankingError):
            self.service.link(self.actor, self.attempt_uid, command)
        self.assertIsNone(self.one(select(ProviderGrant.__table__)))

        pending = self.service.link_options(self.actor, self.attempt_uid)
        self.assertEqual(pending["linked_account_uid"], finance_uid)
        self.assertEqual(pending["approved_account_key"], self.account.reference)
        self.assertEqual(pending["approved_account_label"], "Bank account •••• 7201")
        self.assertEqual(pending["approved_account_currency_code"], "EUR")
        first_link = erp.link_bank_account.call_args
        command.account_key = None
        connection = self.service.link(self.actor, self.attempt_uid, command)

        self.assertEqual(connection["state"], "active")
        self.assertEqual(erp.link_bank_account.call_args, first_link)
        self.assertEqual(erp.link_bank_account.call_count, 2)
        self.assertEqual(self.one(select(SourceConnection.__table__))["open_request_uid"], command.request_uid)
        self.assertEqual(self.one(select(ProviderGrant.__table__))["attempt_uid"], self.attempt_uid)

    def test_link_does_not_map_a_preselected_account_after_revocation(self):
        self.service.approve(self.actor, self.attempt_uid, self.account.reference)
        self.consent = Consent(self.reference, "fixture-bank", "revoked", None)
        command = SimpleNamespace(account_key=None, bank_account_uid=None, request_uid=uuid4())

        with self.assertRaises(BankingError) as refused:
            self.service.link(self.actor, self.attempt_uid, command)

        self.assertEqual(refused.exception.code, "provider_consent")
        self.service.base.erp.link_bank_account.assert_not_called()
        self.service.base.erp.fence.assert_not_called()
