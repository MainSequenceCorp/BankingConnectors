import base64
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from banking_provider_contracts import Consent
from fastapi.testclient import TestClient
from pydantic import SecretStr

from api.app.main import ROOT, create_local_app
from src.banking_connectors.platform_secret import _read_secret, read_platform_secret
from src.banking_connectors.providers import (
    PLATFORM_SECRET_REFERENCE,
    ProviderService,
    configured_providers,
)
from src.banking_connectors.runtime import BankingError, Config
from src.banking_connectors.service import Service

LIVE_KEY = "sk_" + "A" * 32
SANDBOX_KEY = "sk_test_" + "B" * 32
DISTYRA = SimpleNamespace(
    key="distyra",
    adapter_key="distyra_connect_v1",
    label="Distyra Connect",
    key_env="DYSTRA_API_KEY",
    credential_mode={LIVE_KEY: "live", SANDBOX_KEY: "sandbox"}.get,
)


class ProviderConfigurationTests(TestCase):
    def setUp(self):
        self.enterContext(
            patch("src.banking_connectors.providers.installed_providers", return_value={"distyra": DISTYRA})
        )
        self.enterContext(patch.dict(os.environ, clear=True))

    def provider_service(self, key):
        with patch.dict(os.environ, DYSTRA_API_KEY=key):
            configuration = configured_providers(True)["distyra"]
        return self.service_for(configuration)

    def service_for(self, configuration):
        config = SimpleNamespace(scope=uuid4(), seal_key=bytes(32), legacy_local_key=None)
        return ProviderService(
            Service(config, Mock(), Mock()), "distyra", configuration.factory,
            configuration=configuration, local=True,
        )

    def test_local_manifest_advertises_actual_mode_and_omits_credential(self):
        for key, mode in ((LIVE_KEY, "live"), (SANDBOX_KEY, "sandbox")):
            with self.subTest(mode=mode), patch.dict(os.environ, DYSTRA_API_KEY=key):
                with TestClient(
                    create_local_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000)
                ) as client:
                    response = client.get(ROOT + "/manifest/")
                self.assertEqual(response.status_code, 200)
                [provider] = response.json()["providers"]
                self.assertEqual(provider["mode"], mode)
                self.assertNotIn(key, response.text)

    def test_private_live_key_file_and_expected_mode(self):
        with TemporaryDirectory() as directory:
            keyfile = Path(directory, "bank-key")
            keyfile.write_text(LIVE_KEY)
            keyfile.chmod(0o600)
            os.environ.update(
                DYSTRA_API_KEY=SANDBOX_KEY,
                BANKING_PROVIDER_DISTYRA_KEY_FILE=str(keyfile),
                BANKING_PROVIDER_DISTYRA_EXPECTED_MODE="live",
            )
            self.assertEqual(configured_providers(True)["distyra"].mode, "live")
            os.environ["BANKING_PROVIDER_DISTYRA_EXPECTED_MODE"] = "sandbox"
            self.assertEqual(configured_providers(True), {})

    def test_existing_sandbox_key_file_remains_supported(self):
        with TemporaryDirectory() as directory:
            keyfile = Path(directory, "bank-key")
            keyfile.write_text(SANDBOX_KEY)
            keyfile.chmod(0o600)
            os.environ["BANKING_PROVIDER_DISTYRA_SANDBOX_KEY_FILE"] = str(keyfile)
            self.assertEqual(configured_providers(True)["distyra"].mode, "sandbox")

    def test_live_key_cannot_run_against_loopback_fixture(self):
        os.environ.update(
            BANKING_PROVIDER_DISTYRA_FIXTURE_ORIGIN="http://127.0.0.1:49999",
            DYSTRA_API_KEY=LIVE_KEY,
        )
        self.assertEqual(configured_providers(True), {})
        os.environ["DYSTRA_API_KEY"] = SANDBOX_KEY
        self.assertEqual(configured_providers(True)["distyra"].mode, "sandbox")

    def test_live_credential_is_scoped_and_encrypted(self):
        live = self.provider_service(LIVE_KEY)
        live.store.one.side_effect = [None, {"mode": "live"}]
        self.assertEqual(live.credential(uuid4(), uuid4()), {"mode": "live"})
        for query in live.store.one.call_args_list:
            self.assertEqual(query.args[0].compile().params["mode_1"], "live")

        insert = live.store.write.call_args.args[0][0].compile().params
        self.assertEqual(insert["mode"], "live")
        self.assertNotIn(LIVE_KEY, insert.values())
        self.assertEqual(live.unseal(insert["encrypted_key"], "credential", insert["uid"]), LIVE_KEY)

    def test_platform_secret_identity_is_sealed_and_mode_checked_at_use(self):
        secret_uid = str(uuid4())
        os.environ["BANKING_PROVIDER_DISTYRA_PLATFORM_SECRET_UID"] = secret_uid
        with patch("src.banking_connectors.providers.read_platform_secret", return_value=LIVE_KEY) as read:
            service = self.service_for(configured_providers(True)["distyra"])
            service.store.one.side_effect = [None, {"mode": "live"}]
            service.credential(uuid4(), uuid4())
            insert = service.store.write.call_args.args[0][0].compile().params
            self.assertEqual(
                service.unseal(insert["encrypted_key"], "credential", insert["uid"]),
                PLATFORM_SECRET_REFERENCE + secret_uid,
            )

            read.return_value = SANDBOX_KEY
            with self.assertRaises(BankingError) as mismatch:
                service.call(insert, "banks", "AT")
            self.assertEqual(mismatch.exception.code, "provider_key_invalid")
            self.assertEqual(read.call_count, 2)
            read.assert_called_with(secret_uid, "DYSTRA_API_KEY")

    def test_hosted_workload_resolves_its_environment_provider_secret(self):
        secret_uid = str(uuid4())
        with (
            patch.dict(os.environ, MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID=str(uuid4())),
            patch("src.banking_connectors.providers.platform_secret_uid", return_value=secret_uid) as resolve,
            patch("src.banking_connectors.providers.read_platform_secret", return_value=LIVE_KEY) as read,
        ):
            configuration = configured_providers(False)["distyra"]
            self.assertEqual(configuration.mode, "live")
            self.assertEqual(configuration.key, PLATFORM_SECRET_REFERENCE + secret_uid)
            resolve.assert_called_once_with("DYSTRA_API_KEY")
            read.assert_called_once_with(secret_uid, "DYSTRA_API_KEY")

    def test_hosted_banking_requires_only_the_claim_secret(self):
        settings = {
            name: str(uuid4()) for name in (
                "MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID", "ERP_BANKING_ERP_RELEASE_UID",
                "ERP_BANKING_ERP_WORKLOAD_UID", "BANKING_METATABLES_SOURCE_UID",
            )
        }
        encoded = base64.urlsafe_b64encode(bytes(range(32))).decode()
        with (
            patch.dict(os.environ, settings),
            patch("src.banking_connectors.runtime.platform_secret_uid", return_value="claim") as lookup,
            patch("src.banking_connectors.runtime.read_platform_secret", return_value=encoded) as read,
        ):
            config = Config.load(local=False)
        lookup.assert_called_once_with("BANKING_CLAIM_KEY")
        read.assert_called_once_with("claim", "BANKING_CLAIM_KEY")
        self.assertIsNone(config.legacy_local_key)
        self.assertNotEqual(config.evidence_key, config.seal_key)

    def test_same_bank_identity_has_separate_live_and_sandbox_source_accounts(self):
        installation, company, actor, attempt_uid = (uuid4() for _ in range(4))
        attempt = {"selected": None, "bank": "bank-fixture", "state": "pending"}
        account = SimpleNamespace(
            stable_key="same-bank-account", reference="reference", currency="EUR", masked_identifier="•••• 3201"
        )
        consent = Consent("fixture-consent", attempt["bank"], "active", datetime.now(UTC) + timedelta(days=1))
        fingerprints = {}
        for key, mode in ((LIVE_KEY, "live"), (SANDBOX_KEY, "sandbox")):
            service = self.provider_service(key)
            service.store.one.return_value = None
            credential = {"company_uid": company, "installation_uid": installation, "mode": mode}
            with patch.object(service, "attempt", return_value=(attempt, credential)):
                with patch.object(service, "active_accounts", return_value=(consent, [account])):
                    service.approve(actor, attempt_uid, account.reference)
            inserted_account = service.store.write.call_args.args[0][0].compile().params
            fingerprints[mode] = inserted_account["fingerprint"]
            self.assertEqual(inserted_account["provider_account_key"], account.stable_key)
            self.assertEqual(inserted_account["provider_mode"], mode)
            self.assertEqual(inserted_account["provider"], "distyra")
            self.assertEqual(inserted_account["provider_bank"], attempt["bank"])
        self.assertNotEqual(fingerprints["sandbox"], fingerprints["live"])

    def test_live_mode_blocks_sandbox_access_but_owner_can_disconnect(self):
        live = self.provider_service(LIVE_KEY)
        actor, connection_uid, attempt_uid, credential_uid, upstream_uid = (uuid4() for _ in range(5))
        attempt = {"credential_uid": credential_uid, "provider_reference": str(upstream_uid)}
        live.store.one.side_effect = [attempt, None]
        with self.assertRaises(BankingError) as inaccessible:
            live.attempt(actor, attempt_uid, admitted=False, unexpired=False)
        self.assertEqual(inaccessible.exception.code, "provider_consent")
        self.assertEqual(live.store.one.call_args.args[0].compile().params["mode_1"], "live")

        live.factory = Mock(credential_mode=DISTYRA.credential_mode)
        live.base.connection = Mock(return_value=({"uid": connection_uid}, {}))
        live.base.provider_grant = Mock(
            return_value={"uid": uuid4(), "attempt_uid": attempt_uid, "revoked": False}
        )
        live.base.close = Mock(return_value={"state": "closed"})
        live.store.one.side_effect = [
            attempt,
            {
                "uid": credential_uid,
                "mode": "sandbox",
                "encrypted_key": live.seal(SANDBOX_KEY, "credential", credential_uid),
            },
        ]
        command = SimpleNamespace(request_uid=uuid4())
        self.assertEqual(live.close(actor, connection_uid, command), {"state": "closed"})
        self.assertNotIn("mode_1", live.store.one.call_args.args[0].compile().params)
        live.factory.assert_called_once_with(SANDBOX_KEY)
        live.factory.return_value.revoke.assert_called_once_with(str(upstream_uid), str(command.request_uid))


class PlatformCredentialTests(TestCase):
    def setUp(self):
        _read_secret.cache_clear()
        self.addCleanup(_read_secret.cache_clear)
        self.secret_uid, self.environment_uid = str(uuid4()), str(uuid4())
        self.secret = SimpleNamespace(
            uid=self.secret_uid,
            name="DYSTRA_API_KEY",
            organization_environment_uid=self.environment_uid,
            value=None,
        )
        self.enterContext(patch(
            "src.banking_connectors.platform_secret.resolve_organization_environment_uid",
            return_value=self.environment_uid,
        ))
        self.catalog = self.enterContext(patch(
            "src.banking_connectors.platform_secret.Secret.filter", return_value=[self.secret]
        ))
        self.detail = self.enterContext(patch(
            "src.banking_connectors.platform_secret.Secret.get", return_value=self.secret
        ))

    def test_checks_selected_secret_name_and_environment_before_reading_value(self):
        for wrong_field, wrong_value in (("name", "other-secret"), ("organization_environment_uid", str(uuid4()))):
            with self.subTest(wrong_field=wrong_field), patch.object(self.secret, wrong_field, wrong_value):
                with self.assertRaisesRegex(ValueError, "configured platform credential is unavailable"):
                    read_platform_secret(self.secret_uid, "DYSTRA_API_KEY")
        self.detail.assert_not_called()

    def test_reads_only_the_authorized_secret_by_id(self):
        self.secret.value = SecretStr(LIVE_KEY)
        self.assertEqual(read_platform_secret(self.secret_uid, "DYSTRA_API_KEY"), LIVE_KEY)
        self.assertEqual(self.catalog.call_args.kwargs["uid"], self.secret_uid)
        self.assertEqual(self.catalog.call_args.kwargs["name"], "DYSTRA_API_KEY")
        self.assertEqual(self.detail.call_args.kwargs["pk"], self.secret_uid)
