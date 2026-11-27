import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from jobs import register_connector


class Registration(unittest.TestCase):
    def test_publishes_banking_site_and_api(self):
        branch, environment, api, workload, site, revision = map(str, (uuid4() for _ in range(6)))
        context = SimpleNamespace(code_repository_branch_uid=branch, organization_environment_uid=environment)
        site_details = SimpleNamespace(uid=site, active_revision=revision, public_url="https://banking.example")
        api_details = SimpleNamespace(uid=api, active_revision=revision, workload_user_uid=workload)
        erp = object()
        with (
            patch.object(register_connector, "require_code_repository_branch_context", return_value=context),
            patch.object(register_connector, "current_site", return_value=site_details) as find_site,
            patch.object(register_connector, "banking_api_release", return_value=api_details) as find_api,
            patch.object(register_connector, "erp_release", return_value=erp) as find_erp,
            patch.object(register_connector, "optional_references", return_value={}),
            patch.object(register_connector, "register", return_value=1) as publish,
        ):
            register_connector.main()
        find_site.assert_called_once_with(branch, "Banking configuration")
        find_api.assert_called_once_with(branch)
        find_erp.assert_called_once_with(environment)
        publish.assert_called_once_with(erp, "banking", {
            "site_release_uid": site, "site_revision_uid": revision, "site_origin": site_details.public_url,
            "api_release_uid": api, "api_workload_uid": workload, "required_module_keys": ["finance"],
        })
