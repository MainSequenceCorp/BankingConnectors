"""Run the embedded Banking flow using Finance's isolated SQLite and bank fixture."""

import argparse
import os
import subprocess
import sys
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
TEST = "tests/erp/finance/test_banking_pilot_live.py::test_erp_banking_end_to_end[finance]"
DROP_RESPONSE = """
import sys
import os
from pathlib import Path

if Path.cwd() == Path(os.environ["BANKING_RECONCILIATION_CHECKOUT"]):
    sys.path.insert(0, str(Path.cwd()))
    from src.banking_connectors.runtime import BankingError, ERP
    finance = ERP.finance
    def call(self, method, path, actor, **kwargs):
        result = finance(self, method, path, actor, **kwargs)
        if method == "POST" and path.endswith(("/register/", "/vendor-payment/")):
            operation = path.rsplit("/", 2)[1]
            marker = Path(__file__).with_name("lost-" + operation)
            if not marker.exists():
                marker.write_text(str(kwargs["payload"]["request_uid"]))
                raise BankingError(503, "finance_unavailable", "Local fixture dropped the Finance response")
        return result
    ERP.finance = call
"""


def main(finance_checkout, scenario):
    finance = Path(finance_checkout).resolve(strict=True)
    os.chdir(finance)
    sys.path.insert(0, str(finance))
    os.environ["ERP_BANKING_CONNECTOR_PROJECT"] = str(ROOT)
    os.environ["BANKING_RECONCILIATION_CHECKOUT"] = str(ROOT)

    import pytest

    fixture = import_module("tests.erp.finance.distyra_checks")

    def verify(bank, erp, provider, seed, invoice, restart, schedule, evidence, headers):
        del invoice, restart, schedule, evidence
        body, api, fin, binding = fixture.body, fixture.BANK, fixture.FIN, fixture.BINDING
        prefix = api + "/banking/providers/distyra"
        attempt = body(
            bank.post(
                prefix + "/authorizations/",
                json={
                    "binding": binding,
                    "operating_company_uid": seed["company"],
                    "country": "AT",
                    "bank": "bnk_fixture",
                    "request_uid": str(uuid4()),
                },
            ),
            201,
        )
        authorization = prefix + "/authorizations/" + attempt["uid"] + "/"
        upstream = body(provider.get("/fixture/last"))["id"]
        body(provider.post(f"/fixture/{upstream}/approve"))
        body(bank.get(authorization, params={"binding": binding}))
        grant = body(
            bank.post(
                authorization + "link/",
                json={
                    "binding": binding,
                    "account_key": "fixture-account",
                    "bank_account_uid": None,
                    "request_uid": str(uuid4()),
                },
            )
        )
        [account] = body(erp.get(fin + "/bank-accounts/"))["items"]
        supplier = body(
            erp.post(
                "/api/base/v1/parties/",
                json={
                    "name": "OpenAI fixture vendor",
                    "kind": "organization",
                },
            ),
            201,
        )
        subprocess.run(
            [
                "node",
                "tests/reconciliation.browser.mjs",
                str(bank.base_url).rstrip("/"),
                str(erp.base_url).rstrip("/"),
                grant["uid"],
                seed["company"],
                seed["currency"],
                supplier["uid"],
                account["uid"],
                scenario,
            ],
            cwd=ROOT,
            check=True,
            timeout=210,
        )
        for operation in ("register", "vendor-payment"):
            request_uid = (Path(hooks) / ("lost-" + operation)).read_text()
            path = fin + f"/intake/operations/{request_uid}/"
            result = body(erp.get(path, headers=headers, params={"binding": binding}))
            assert result["movement_uid"]
            body(erp.get(path, params={"binding": binding}), 403)
        close = api + f"/connections/{grant['uid']}/disconnect/"
        assert (
            body(
                bank.post(
                    close,
                    json={
                        "binding": binding,
                        "expected_generation": grant["generation"],
                        "request_uid": str(uuid4()),
                    },
                )
            )["state"]
            == "closed"
        )
        denied = body(bank.post(api + f"/reconciliation/{grant['uid']}/analyze/", json={}), 409)
        assert denied["error"]["code"] == "grant_closed"

    with TemporaryDirectory(prefix="banking-local-recovery-") as hooks:
        (Path(hooks) / "sitecustomize.py").write_text(DROP_RESPONSE)
        extra = os.environ.get("PYTHONPATH")
        path = os.pathsep.join([hooks, *([extra] if extra else [])])
        with (
            patch.dict(os.environ, {"PYTHONPATH": path}),
            patch.object(fixture, "verify_provider", verify),
        ):
            return pytest.main(["-q", "-s", "--tb=short", TEST])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("finance_checkout")
    parser.add_argument("--scenario", choices=("single", "split"), default="single")
    args = parser.parse_args()
    raise SystemExit(main(args.finance_checkout, args.scenario))
