from metatables.migrations import (
    build_alembic_version_metatable,
    build_metatable_migration_provider,
    build_metatable_model_registry,
)

from ..models import MODELS, NAMESPACE, Base

package = "src.banking_connectors"
version = build_alembic_version_metatable(
    class_name="BankingConnectorAlembicVersion",
    namespace=NAMESPACE,
    identifier="banking_connectors.alembic_version",
    schema=None,
    table_name="banking_connectors__alembic_version",
)
migration = build_metatable_migration_provider(
    package=package,
    migration_namespace=NAMESPACE,
    script_location=package + ".migrations:",
    version_location_prefix=package + ".migrations:versions",
    target_metadata=Base.metadata,
    alembic_registry=version,
    metatable_models=build_metatable_model_registry(list(MODELS), base=Base),
)
