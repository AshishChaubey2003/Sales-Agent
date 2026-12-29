"""separate database role for the platform admin endpoints

Revision ID: 0010
Revises: 0009
"""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

# Role bina password ke banta hai, isliye abhi koi login nahi kar sakta.
# Password `app.database.provision` set karta hai (APP_PLATFORM_PASSWORD).
CREATE_ROLE = """
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_platform') THEN
        CREATE ROLE app_platform LOGIN
            NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
    EXECUTE 'GRANT CONNECT ON DATABASE '
        || quote_ident(current_database()) || ' TO app_platform';
END
$$;
"""

DROP_ROLE = """
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_platform') THEN
        DROP OWNED BY app_platform;
        DROP ROLE app_platform;
    END IF;
END
$$;
"""

AUDIT_COLUMNS = (
    "tenant_id, actor_type, actor_user_id, action, resource_type, resource_id, "
    "outcome, request_id, detail"
)
# 0006 wala flag. Downgrade me wapas chahiye.
PLATFORM_FLAG = "current_setting('app.platform_admin', true) = 'on'"


def upgrade() -> None:
    op.execute(CREATE_ROLE)
    op.execute("GRANT USAGE ON SCHEMA public TO app_platform")
    op.execute("GRANT SELECT (id, slug, name, status) ON tenants TO app_platform")
    op.execute("GRANT INSERT (slug, name) ON tenants TO app_platform")
    # audit_events ki tenant_isolation policy is role par bhi lagti hai.
    op.execute(f"GRANT INSERT ({AUDIT_COLUMNS}) ON audit_events TO app_platform")

    # Flag wali policy hatao: app_runtime use khud on kar sakta tha.
    op.execute("DROP POLICY platform_admin_access ON tenants")
    op.execute(
        "CREATE POLICY platform_read ON tenants FOR SELECT TO app_platform USING (true)"
    )
    op.execute(
        "CREATE POLICY platform_create ON tenants "
        "FOR INSERT TO app_platform WITH CHECK (true)"
    )
    op.execute("REVOKE INSERT ON tenants FROM app_runtime")


def downgrade() -> None:
    op.execute("GRANT INSERT ON tenants TO app_runtime")
    op.execute("DROP POLICY platform_create ON tenants")
    op.execute("DROP POLICY platform_read ON tenants")
    op.execute(
        "CREATE POLICY platform_admin_access ON tenants FOR ALL "
        f"USING ({PLATFORM_FLAG}) WITH CHECK ({PLATFORM_FLAG})"
    )
    op.execute(DROP_ROLE)
