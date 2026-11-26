import unittest
from unittest.mock import patch

from jobs import register_connector


class Registration(unittest.TestCase):
    def test_publishes_banking_site(self):
        with patch.object(register_connector, "publish_deployment") as publish:
            register_connector.main()
        publish.assert_called_once_with(
            connector_key="banking", site_name="Banking configuration", required_module_keys=["finance"],
        )
