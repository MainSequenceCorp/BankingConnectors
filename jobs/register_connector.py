"""Publish Banking's configuration site and API to ERP."""

import json
from pathlib import Path

from erp_connector_base.registration import current_site, erp_release, optional_references, register

from mainsequence.code_repository_context import require_code_repository_branch_context
from src.banking_connectors.connector_base import banking_api_release


def main() -> None:
    declaration_file = Path(__file__).resolve().parents[1] / "erp-connector.json"
    declaration = json.loads(declaration_file.read_text(encoding="utf-8"))
    context = require_code_repository_branch_context("ERP connector registration")
    branch_uid = context.code_repository_branch_uid
    site = current_site(branch_uid, declaration["site_name"])
    api = banking_api_release(branch_uid)
    if not api.active_revision or not api.workload_user_uid:
        raise RuntimeError("The Banking API must be active before registration")
    erp = erp_release(context.organization_environment_uid)
    connector_key = declaration["connector_key"]
    payload = {
        "site_origin": site.public_url,
        "site_release_uid": str(site.uid),
        "site_revision_uid": str(site.active_revision),
        "api_release_uid": str(api.uid),
        "api_workload_uid": str(api.workload_user_uid),
        "required_module_keys": declaration["required_module_keys"],
    }
    version = register(erp, connector_key, payload)
    print(f"ERP Banking configuration and API registration version {version} is ready.")

    references = optional_references()
    if references:
        version = register(erp, connector_key, {**payload, **references, "expected_version": version})
        print(f"ERP optional Banking references registration version {version} is ready.")


if __name__ == "__main__":
    main()
