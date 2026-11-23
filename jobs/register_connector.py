"""Publish this connector's active configuration site to ERP."""

from src.banking_connectors.connector_base import publish_deployment


def main() -> None:
    publish_deployment("banking", "Banking configuration")


if __name__ == "__main__":
    main()
