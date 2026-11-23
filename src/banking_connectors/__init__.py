"""Make the connector's private packages available in a source-only platform image."""

import sys
from importlib.util import find_spec
from pathlib import Path

_vendor = Path(__file__).resolve().parents[2] / "vendor"
for _module, _version in (
    ("erp_connector_base", "0.1.4"),
    ("banking_provider_contracts", "1.1.0"),
    ("banking_provider_distyra", "0.2.0"),
):
    if find_spec(_module) is None:
        _wheel = _vendor / f"{_module}-{_version}-py3-none-any.whl"
        if not _wheel.is_file():
            raise ImportError(f"Missing connector dependency: {_wheel.name}")
        sys.path.insert(0, str(_wheel))
