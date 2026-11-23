"""Purge a bounded batch of expired observations from verified local SQLite."""

from .runtime import ERP, Config, Store
from .service import Service


def main():
    config = Config.load(local=True)
    service = Service(config, Store(config), ERP(config))
    count = service.purge_expired()
    print(
        f"Purged {count} expired statement imports and {service.purge_provider_runs()} expired provider pulls"
    )


if __name__ == "__main__":
    main()
