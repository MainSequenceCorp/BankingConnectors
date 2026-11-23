from datetime import date
from decimal import Decimal
from unittest import TestCase
from uuid import uuid4

import httpx
from banking_provider_contracts import ProviderError
from banking_provider_distyra import Distyra, normalize


class DistyraAdapterTests(TestCase):
    def test_only_test_keys_are_accepted(self):
        self.assertTrue(Distyra.valid_sandbox_key("sk_test_synthetic"))
        self.assertFalse(Distyra.valid_sandbox_key("sk_live_synthetic"))
        self.assertFalse(Distyra.valid_sandbox_key("sk_test_"))

    def test_booked_debit_preserves_amount_and_entry_reference(self):
        row = {
            "status": "BOOK",
            "booking_date": "2024-02-05",
            "credit_debit": "DBIT",
            "amount": Decimal("-7.10"),
            "currency": "EUR",
            "id_source": "entry_reference",
            "entry_reference": "fixture-bank-entry",
        }
        observed = normalize(row)
        self.assertEqual(observed.identity, "fixture-bank-entry")
        self.assertEqual(observed.transaction["signed_amount"], "-7.10")
        self.assertEqual(
            normalize({**row, "id_source": "transaction_id"}).diagnostic, "unstable_identity"
        )
        self.assertEqual(normalize({**row, "credit_debit": None}).diagnostic, "unknown_amount")

    def test_transaction_response_must_match_the_approved_account(self):
        def respond(request):
            self.assertEqual(request.url.params["account_id"], "approved")
            self.assertEqual(request.url.params["enrich"], "false")
            return httpx.Response(200, json={"transactions": [{"account_id": "different"}]})

        with httpx.Client(
            base_url="https://example.invalid", transport=httpx.MockTransport(respond)
        ) as client:
            day = date(2024, 2, 5)
            with self.assertRaises(ProviderError) as rejected:
                Distyra("sk_test_synthetic", client=client).transactions(
                    str(uuid4()), "approved", day, day, None
                )
            self.assertEqual(rejected.exception.code, "provider_response")
