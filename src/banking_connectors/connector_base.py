"""Shared connector operations used by the platform API and Job entry points."""

from erp_connector_base.manifest import connector_manifest
from erp_connector_base.migrations import migrate_hosted
from erp_connector_base.registration import (
    current_site,
    erp_release,
    optional_references,
    register,
    require_job_context as _require_job_context,
    worker_run_receipt,
)

from mainsequence.client import ResourceRelease


def banking_api_release(branch_uid):
    releases = ResourceRelease.filter(release_kind="fastapi", timeout=12)
    matched = [
        release for release in releases
        if release.code_repository_branch_uid == branch_uid and release.release_kind == "fastapi"
    ]
    if len(matched) != 1 or not matched[0].uid:
        raise RuntimeError("Could not resolve the Banking API on the Job branch")
    return matched[0]


def require_job_context(operation):
    return _require_job_context(operation, readiness_path="/api/connector/v1/scheduled-reads/readiness/")


__all__ = [
    "banking_api_release",
    "connector_manifest",
    "current_site",
    "erp_release",
    "migrate_hosted",
    "optional_references",
    "register",
    "require_job_context",
    "worker_run_receipt",
]
