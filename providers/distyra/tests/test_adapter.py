from datetime import date
from decimal import Decimal
from unittest import TestCase
from uuid import uuid4

import httpx
from banking_provider_contracts import ProviderError
from banking_provider_distyra import Distyra, normalize


class DistyraAdapterTests(TestCase):
    def test_distyra_distinguishes_live_and_sandbox_credentials(self):
        live_key = "sk_" + "A" * 32
        self.assertEqual(Distyra.credential_mode(live_key), "live")
        self.assertEqual(Distyra.credential_mode("sk_test_" + "A" * 32), "sandbox")
        for invalid in ("", "sk_test_", "sk_", "sk_credential with whitespace"):
            with self.subTest(invalid=invalid):
                self.assertIsNone(Distyra.credential_mode(invalid))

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

    def test_authorized_current_accounts_are_independent_of_holder_annotation(self):
        connection = str(uuid4())
        current = {
            "cash_account_type": "CACC",
            "currency": "EUR",
            "account_key_basis": "iban",
            "holder_name": "Example account holder",
            "iban_masked": "•••• 7201",
        }

        def respond(request):
            self.assertEqual(request.url.path, f"/v1/connect/connections/{connection}/accounts")
            self.assertEqual(request.url.params["balances"], "false")
            return httpx.Response(200, json={"accounts": [
                {**current, "account_id": "personal", "account_key": "a", "account_type": "personal"},
                {**current, "account_id": "business", "account_key": "b", "account_type": "business"},
                {**current, "account_id": "unannotated", "account_key": "c"},
                {**current, "account_id": "savings", "account_key": "d", "cash_account_type": "SVGS"},
                {**current, "account_id": "duplicate", "account_key": "e", "account_key_basis": "duplicate"},
                {**current, "account_id": "shared", "account_key": "f", "shares_iban": True},
            ]})

        with httpx.Client(
            base_url="https://example.invalid", transport=httpx.MockTransport(respond)
        ) as client:
            accounts = Distyra("sk_test_synthetic", client=client).accounts(connection)

        self.assertEqual(
            [(account.reference, account.ambiguous, account.holder_type) for account in accounts],
            [("personal", False, "personal"), ("business", False, "business"),
             ("unannotated", False, None), ("duplicate", True, None), ("shared", True, None)],
        )
        self.assertTrue(all(account.account_kind == "current" for account in accounts))
        self.assertEqual(accounts[0].label, "Example account holder")
        self.assertEqual(accounts[0].masked_identifier, "•••• 7201")

    def test_consent_includes_reported_bank_name(self):
        connection = str(uuid4())

        def respond(request):
            self.assertEqual(request.url.path, f"/v1/connect/connections/{connection}")
            return httpx.Response(200, json={
                "id": connection, "bank_id": "test-bank", "aspsp_name": " Example Bank ",
                "country": "AT", "mode": "own", "psu_type": "business", "status": "active",
            })

        with httpx.Client(
            base_url="https://example.invalid", transport=httpx.MockTransport(respond)
        ) as client:
            consent = Distyra("sk_test_synthetic", client=client).consent(connection, "AT", "test-bank")

        self.assertEqual(consent.bank_name, "Example Bank")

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
