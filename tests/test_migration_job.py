import unittest
from unittest.mock import patch

from jobs import migrate


class MigrationJob(unittest.TestCase):
    def test_uses_banking_provider_and_pin(self):
        with patch.object(migrate, "migrate_hosted") as upgrade:
            migrate.main()
        upgrade.assert_called_once_with("src.banking_connectors.migrations:migration", "BANKING_METATABLES_SOURCE_UID")
