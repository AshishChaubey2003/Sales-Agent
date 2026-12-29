"""Tables ka owner kaun hai: sirf catalog padhne wali jaanch."""

from sqlalchemy import Connection, text

# 0012 ne inhi ka owner badla tha.
CORE_TABLES = (
    "alembic_version",
    "audit_events",
    "memberships",
    "permissions",
    "role_permissions",
    "roles",
    "security_events",
    "tenant_settings",
    "tenants",
    "users",
)

OWNER_COUNT = (
    "SELECT count(*) FROM pg_catalog.pg_class c "
    "JOIN pg_catalog.pg_roles r ON r.oid = c.relowner "
    "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = 'public' AND c.relname = ANY(:tables) "
    "AND r.rolname = 'app_owner'"
)
# app_owner ke alawa kisi aur ke tables, views, sequences aur functions.
FOREIGN_OBJECTS = (
    "SELECT c.relname::text FROM pg_catalog.pg_class c "
    "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
    "JOIN pg_catalog.pg_roles r ON r.oid = c.relowner "
    "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f') "
    "AND r.rolname <> 'app_owner' UNION ALL "
    "SELECT p.oid::pg_catalog.regprocedure::text FROM pg_catalog.pg_proc p "
    "JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
    "JOIN pg_catalog.pg_roles r ON r.oid = p.proowner "
    "WHERE n.nspname = 'public' AND r.rolname <> 'app_owner' ORDER BY 1"
)


def core_tables_owned(connection: Connection) -> int:
    """CORE_TABLES me se kitni app_owner ki hain: 0 = abhi 0012 se pehle."""
    query = text(OWNER_COUNT)
    return connection.execute(query, {"tables": list(CORE_TABLES)}).scalar_one()


def objects_with_another_owner(connection: Connection) -> list[str]:
    return list(connection.execute(text(FOREIGN_OBJECTS)).scalars())
