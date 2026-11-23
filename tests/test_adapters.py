import unittest
from hashlib import sha256
from pathlib import Path

from src.banking_connectors.adapters.registry import ADAPTERS, InvalidExport

FIXTURE = Path(__file__).parent / "fixtures/erste-george-json-v1.synthetic.json"
ADAPTER = ADAPTERS["erste_george_json_v1"]


def fingerprint(identifier):
    return sha256(identifier.encode()).hexdigest()


class StatementAdapters(unittest.TestCase):
    def test_erste_bookings_and_reversal(self):
        statement = ADAPTER.parse_statement(FIXTURE.read_bytes(), fingerprint)
        self.assertEqual(statement.account_identifier, "AT611904300234573201")
        self.assertEqual(
            [row.signed_amount for row in statement.transactions], ["120.00", "-20.00"]
        )
        self.assertEqual(statement.transactions[1].correction, "reversal")

    def test_unidentified_pending_row_keeps_exact_numeric_amount(self):
        statement = ADAPTER.parse_statement(
            b'{"transactions":[{"amount":0.10,"currency":"EUR","status":"pending"}]}',
            fingerprint,
        )
        self.assertIsNone(statement.account_identifier)
        self.assertEqual(statement.transactions[0].signed_amount, "0.10")
        self.assertIsNone(statement.transactions[0].booking_date)

    def test_invalid_and_summary_rows(self):
        for raw in (
            b'{"transactions":[]}',
            b'{"transactions":[],"transactions":[{}]}',
            b'{"transactions":[{"amount":120,"bookingDate":"2024-02-02","currency":"EUR","bulkSummary":true}]}',
            b'{"transactions":[{"amount":NaN,"bookingDate":"2024-02-02","currency":"EUR"}]}',
            b'{"transactions":[{"amount":10,"currency":"EUR"}]}',
        ):
            with self.subTest(raw=raw), self.assertRaises(InvalidExport):
                ADAPTER.parse_statement(raw, fingerprint)

    def test_csv_and_json_share_the_same_transaction_contract(self):
        csv = FIXTURE.with_name("reference-v1.synthetic.csv").read_bytes()
        statement = ADAPTERS["reference_csv_v1"].parse_statement(csv, fingerprint)
        self.assertEqual(
            statement.transactions[0],
            ADAPTER.parse_statement(FIXTURE.read_bytes(), fingerprint).transactions[0],
        )


if __name__ == "__main__":
    unittest.main()
