import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from api.app.main import ROOT, create_local_app
from src.banking_connectors.contracts import BINDING, CAPABILITY


class StatementRetirement(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.actor = uuid4()
        self.installation = uuid4()
        config = SimpleNamespace(
            seal_key=bytes(32), scope=uuid4(), erp_release=uuid4(), erp_workload=uuid4()
        )
        stack.enter_context(patch("api.app.main.Config.load", return_value=config))
        self.store = stack.enter_context(patch("api.app.main.Store")).return_value
        self.erp = stack.enter_context(patch("api.app.main.ERP")).return_value
        self.erp.admit.return_value = self.installation, 3
        identity = SimpleNamespace(uid=self.actor, is_active=True, identity_type="human")
        stack.enter_context(
            patch("api.app.main.User.get_authenticated_user_details", return_value=identity)
        )
        distyra = SimpleNamespace(
            key="distyra", adapter_key="distyra_connect_v1", label="Distyra Connect"
        )
        configuration = SimpleNamespace(factory=distyra, mode="sandbox")
        stack.enter_context(
            patch("api.app.main.configured_providers", return_value={"distyra": configuration})
        )
        self.installed_providers = stack.enter_context(patch("api.app.main.installed_providers"))
        self.client = stack.enter_context(
            TestClient(create_local_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
        )

    def test_manifest_advertises_online_provider_without_file_upload(self):
        response = self.client.get(ROOT + "/manifest/")
        self.assertEqual(response.status_code, 200)
        manifest = response.json()
        self.assertEqual(manifest["adapters"], [])
        self.assertEqual([provider["key"] for provider in manifest["providers"]], ["distyra"])
        self.assertEqual(
            manifest["capabilities"][CAPABILITY]["operations"], ["preview", "resolve", "commit"]
        )

    def test_legacy_file_write_routes_return_gone_before_accessing_storage(self):
        for adapter_key in ("erste_george_json_v1", "reference_csv_v1"):
            commands = {
                "/banking/source-accounts/": {
                    "json": {
                        "binding": BINDING,
                        "operating_company_uid": str(uuid4()),
                        "adapter_key": adapter_key,
                        "account_identifier": "AT611904300234573201",
                        "currency_code": "EUR",
                        "label": "Fixture account",
                    }
                },
                "/connections/": {
                    "json": {
                        "binding": BINDING,
                        "source_account_uid": str(uuid4()),
                        "request_uid": str(uuid4()),
                    }
                },
                "/banking/statements/": {
                    "data": {"connection_uid": str(uuid4()), "adapter_key": adapter_key},
                    "files": {"file": ("statement", b"fixture", "application/octet-stream")},
                },
            }
            for path, arguments in commands.items():
                with self.subTest(adapter_key=adapter_key, path=path):
                    response = self.client.post(ROOT + path, **arguments)
                    self.assertEqual(response.status_code, 410)
                    self.assertEqual(response.json()["error"]["code"], "statement_upload_retired")
        self.assertEqual(self.erp.admit.call_count, 6)
        self.store.one.assert_not_called()
        self.store.write.assert_not_called()

    def test_existing_statement_can_still_be_read_and_previewed(self):
        source = {
            "uid": uuid4(),
            "installation_uid": self.installation,
            "adapter_key": "erste_george_json_v1",
        }
        connection = {
            "uid": uuid4(),
            "source_uid": source["uid"],
            "state": "active",
            "generation": 2,
            "binding_generation": 3,
        }
        statement = {
            "uid": uuid4(),
            "attempt_uid": uuid4(),
            "state": "ready",
            "row_count": 1,
            "sha256": "a" * 64,
        }
        booking = {
            "booking_status": "booked",
            "booking_date": "2024-02-02",
            "signed_amount": "120.00",
            "currency_code": "EUR",
        }
        self.store.one.side_effect = [connection, source, statement] * 2
        self.store.rows.return_value = [
            {"row_locator": 1, "payload": booking, "evidence_sha256": "b" * 64}
        ]

        response = self.client.get(
            ROOT + f"/banking/statements/{statement['uid']}/",
            params={"connection_uid": str(connection["uid"])},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["state"], "ready")
        preview = self.client.post(
            ROOT + "/sources/banking.transactions/preview/",
            json={
                "binding": BINDING,
                "connection_uid": str(connection["uid"]),
                "statement_uid": str(statement["uid"]),
            },
        )
        self.assertEqual(preview.status_code, 200)
        [item] = preview.json()["items"]
        self.assertEqual({key: item[key] for key in booking}, booking)
        self.assertTrue(item["claim_token"])
        self.assertTrue(item["commit_claim_token"])
        self.store.write.assert_not_called()

    def test_existing_file_grant_can_still_be_closed(self):
        source = {"uid": uuid4(), "adapter_key": "reference_csv_v1"}
        connection = {
            "uid": uuid4(),
            "source_uid": source["uid"],
            "state": "active",
            "generation": 2,
        }
        self.store.one.side_effect = [connection, source] * 2
        response = self.client.post(
            ROOT + f"/connections/{connection['uid']}/disconnect/",
            json={
                "binding": BINDING,
                "expected_generation": connection["generation"],
                "request_uid": str(uuid4()),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["state"], "closed")
        self.assertEqual(self.store.write.call_count, 2)
        self.assertEqual(self.erp.fence.call_args.args[-1], "close")
        self.installed_providers.assert_not_called()
