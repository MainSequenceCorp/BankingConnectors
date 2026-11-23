"""Read the due subscriptions for this Banking environment."""

import argparse


def local_batch():
    from src.banking_connectors.providers import ProviderService, configured_providers
    from src.banking_connectors.runtime import ERP, Config, Store
    from src.banking_connectors.scheduled_reads import run_batch
    from src.banking_connectors.service import Service

    config = Config.load(local=True)
    base = Service(config, Store(config), ERP(config))

    def provider_for(key):
        catalog = configured_providers(True)
        provider = catalog.get(key)
        if not provider:
            from src.banking_connectors.runtime import BankingError

            raise BankingError(503, "provider_unavailable", "Bank connection unavailable")
        return ProviderService(base, key, provider.factory, configuration=provider, local=True)

    return lambda cursor: run_batch(base, provider_for, cursor)


def banking_release():
    from mainsequence.client import ResourceRelease
    from src.banking_connectors.connector_base import require_job_context

    ctx, _ = require_job_context("Scheduled Banking Job")
    releases = ResourceRelease.filter(code_repository_branch_uid=ctx.code_repository_branch_uid,
                                      release_kind="fastapi", timeout=12)
    matched = [
        r
        for r in releases
        if r.code_repository_branch_uid == ctx.code_repository_branch_uid
        and r.release_kind == "fastapi"
    ]
    if len(matched) != 1:
        raise RuntimeError("Could not resolve the Banking API on the Job branch")

    return matched[0]


def hosted_batch():
    release = banking_release()

    def read(cursor):
        response = release.request(
            "POST",
            "/api/connector/v1/scheduled-reads/run/",
            json={"cursor": cursor},
            timeout=450,
            ready_timeout=60,
            idempotent=True,
            allow_redirects=False,
        )
        response.raise_for_status()
        return response.json()

    return read


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--local", action="store_true")
    mode.add_argument("--sync", action="store_true", help="Process the shared schedule's due accounts")
    args = parser.parse_args()
    if not args.local and not args.sync:
        response = banking_release().request(
            "GET", "/api/connector/v1/scheduled-reads/readiness/", timeout=180, ready_timeout=60,
            idempotent=True, allow_redirects=False,
        )
        response.raise_for_status()
        if response.json() != {"ready": True}:
            raise RuntimeError("Banking did not confirm Job readiness")
        print("Banking Job verified its API and storage access.", flush=True)
        return
    read = local_batch() if args.local else hosted_batch()
    cursor = None
    completed = deferred = 0
    while True:
        result = read(cursor)
        completed += result["completed"]
        deferred += result["deferred"]
        cursor = result["cursor"]
        if not cursor:
            break
    print(f"Completed scheduled windows: {completed}", flush=True)
    if deferred:
        raise RuntimeError("Account reads deferred. Pending periods are retained.")


if __name__ == "__main__":
    main()
