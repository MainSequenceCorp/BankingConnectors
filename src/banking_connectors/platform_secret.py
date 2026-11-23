"""Resolve Banking credentials inside the current platform Environment."""

from functools import lru_cache
from time import monotonic
from uuid import UUID

from mainsequence.client import Secret
from mainsequence.code_repository_context import resolve_organization_environment_uid

_CACHE_SECONDS = 60
_REQUEST_TIMEOUT = 8


def _matches(secret: Secret, uid: str, name: str, environment_uid: str) -> bool:
    return (
        secret.uid == uid
        and secret.name == name
        and secret.organization_environment_uid == environment_uid
    )


@lru_cache(maxsize=16)
def _read_secret(uid: str, name: str, environment_uid: str, _cache_window: int) -> str:
    metadata = Secret.filter(uid=uid, name=name, timeout=_REQUEST_TIMEOUT)
    if len(metadata) != 1 or not _matches(metadata[0], uid, name, environment_uid):
        raise ValueError

    secret = Secret.get(pk=uid, timeout=_REQUEST_TIMEOUT)
    if not _matches(secret, uid, name, environment_uid) or secret.value is None:
        raise ValueError
    value = secret.value.get_secret_value()
    if not value.strip():
        raise ValueError
    return value


def platform_secret_uid(name: str) -> str:
    """Resolve a workflow-granted secret by its exact Environment and name."""
    try:
        scope = resolve_organization_environment_uid("Banking credential")
        matches = [secret for secret in Secret.filter(name=name, timeout=_REQUEST_TIMEOUT)
                   if secret.name == name and secret.organization_environment_uid == scope]
        if len(matches) == 1:
            return str(UUID(matches[0].uid))
    except Exception:
        pass
    raise ValueError(f"Banking could not resolve the configured {name} secret.")


def read_platform_secret(secret_uid: str, name: str) -> str:
    """Resolve the expected secret in the SDK's current Environment and read its value."""
    try:
        uid = str(UUID(secret_uid))
        environment_uid = resolve_organization_environment_uid("Banking provider credential")
        return _read_secret(uid, name, environment_uid, int(monotonic()) // _CACHE_SECONDS)
    except Exception:
        raise ValueError("The configured platform credential is unavailable.") from None
