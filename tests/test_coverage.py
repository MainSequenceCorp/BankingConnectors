import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from api.app.main import ROOT, create_local_app
from src.banking_connectors.coverage import COVERAGE_URL, _fetch_coverage
from src.banking_connectors.runtime import BankingError

PATH = ROOT + "/banking/coverage/"


class BusinessBankCoverageTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        _fetch_coverage.cache_clear()
        self.addCleanup(_fetch_coverage.cache_clear)
        self.actor = uuid4()
        config = SimpleNamespace(seal_key=bytes(32))
        stack.enter_context(patch("api.app.main.Config.load", return_value=config))
        stack.enter_context(patch("api.app.main.Store"))
        self.erp = stack.enter_context(patch("api.app.main.ERP")).return_value
        identity = SimpleNamespace(uid=self.actor, is_active=True, identity_type="human")
        stack.enter_context(patch("api.app.main.User.get_authenticated_user_details", return_value=identity))
        self.providers = stack.enter_context(patch("api.app.main.configured_providers"))
        stack.enter_context(patch("src.banking_connectors.coverage.monotonic", return_value=0))
        self.client = stack.enter_context(TestClient(
            create_local_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000)
        ))
        self.upstream = stack.enter_context(patch("src.banking_connectors.coverage.httpx.stream"))

    def reply_from_vendor(self, response: httpx.Response):
        def reply(request: httpx.Request):
            self.assertEqual(str(request.url), COVERAGE_URL)
            self.assertNotIn("Authorization", request.headers)
            return response

        client = httpx.Client(transport=httpx.MockTransport(reply))
        self.addCleanup(client.close)
        self.upstream.side_effect = lambda method, url, **kwargs: client.stream(method, url)

    def test_lists_public_business_banks_without_a_configured_provider(self):
        self.reply_from_vendor(httpx.Response(200, json={
            "psu_type": "business",
            "countries": [{"country": "DE"}, {"country": "AT"}],
            "banks": [
                {"name": "Erste Bank", "country": "AT", "bank_id": "id"},
                {"name": "Erste Bank", "country": "AT", "bank_id": None},
                {"name": "Addiko Bank", "country": "AT"},
                {"name": "German bank", "country": "DE"},
            ],
        }))
        countries = self.client.get(PATH)
        austria = self.client.get(PATH, params={"country": "AT"})
        self.assertEqual(countries.status_code, 200)
        self.assertEqual(countries.json(), {"countries": ["AT", "DE"], "items": []})
        self.assertEqual(austria.status_code, 200)
        self.assertEqual(austria.json(), {
            "countries": ["AT", "DE"],
            "items": [{"name": "Addiko Bank"}, {"name": "Erste Bank"}],
        })
        self.upstream.assert_called_once_with("GET", COVERAGE_URL, timeout=5, trust_env=False)
        self.erp.admit.assert_called_with(self.actor)
        self.assertEqual(self.erp.admit.call_count, 2)
        self.providers.assert_not_called()

    def test_rejects_invalid_country_and_denied_actor_before_upstream_request(self):
        invalid = self.client.get(PATH, params={"country": "at"})
        self.assertEqual(invalid.status_code, 422)
        self.erp.admit.assert_not_called()
        self.erp.admit.side_effect = BankingError(403, "erp_admission", "Banking is unavailable")
        denied = self.client.get(PATH, params={"country": "AT"})
        self.assertEqual(denied.status_code, 403)
        self.upstream.assert_not_called()

    def test_returns_safe_error_for_invalid_vendor_response(self):
        self.reply_from_vendor(httpx.Response(200, content="Unexpected upstream response"))
        response = self.client.get(PATH)
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["error"]["code"], "coverage_response")
