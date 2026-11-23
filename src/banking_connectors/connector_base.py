"""Shared connector operations used by the platform API and Job entry points."""

from erp_connector_base.manifest import connector_manifest
from erp_connector_base.migrations import migrate_hosted
from erp_connector_base.registration import authenticated_workload_user, publish_deployment, require_job_context

__all__ = ["authenticated_workload_user", "connector_manifest", "migrate_hosted", "publish_deployment", "require_job_context"]
