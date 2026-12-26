"""row level security on tenants

Revision ID: 0006
Revises: 0005
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

OWN_TENANT = "id = nullif(current_setting('app.tenant_id', true), '')::uuid"
PLATFORM_ADMIN = "current_setting('app.platform_admin', true) = 'on'"


def upgrade() -> None:
    op.execute("ALTER TABLE tenants ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE tenants FORCE ROW LEVEL SECURITY")
    # Tenant ke context me sirf apni row dikhe. Insert tenant nahi kar sakta.
    op.execute(
        f"CREATE POLICY tenant_isolation ON tenants FOR SELECT USING ({OWN_TENANT})"
    )
    # Platform admin endpoints (tenant banana, slug se dhoondhna).
    op.execute(
        "CREATE POLICY platform_admin_access ON tenants FOR ALL "
        f"USING ({PLATFORM_ADMIN}) WITH CHECK ({PLATFORM_ADMIN})"
    )


def downgrade() -> None:
    op.execute("DROP POLICY platform_admin_access ON tenants")
    op.execute("DROP POLICY tenant_isolation ON tenants")
    op.execute("ALTER TABLE tenants NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE tenants DISABLE ROW LEVEL SECURITY")
