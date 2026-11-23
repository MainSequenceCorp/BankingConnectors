"""Apply this connector's migrations on the verified deployment DataSource."""

from src.banking_connectors.connector_base import migrate_hosted


def main() -> None:
    migrate_hosted("src.banking_connectors.migrations:migration", "BANKING_METATABLES_SOURCE_UID")


if __name__ == "__main__":
    main()
