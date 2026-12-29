"""runtime role can read system roles and look up users

Revision ID: 0008
Revises: 0007
"""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

CURRENT_TENANT = "nullif(current_setting('app.tenant_id', true), '')::uuid"

# System role = tenant_id NULL. Tenant context ke bina ye bhi nahi dikhte.
SYSTEM_ROLE = f"tenant_id IS NULL AND {CURRENT_TENANT} IS NOT NULL"

# 0007 wala expression: "role dikhta hai to uski permissions bhi".
ROLE_VISIBLE = "EXISTS (SELECT 1 FROM roles r WHERE r.id = role_permissions.role_id)"
OWN_ROLE = (
    "EXISTS (SELECT 1 FROM roles r WHERE r.id = role_permissions.role_id "
    f"AND r.tenant_id = {CURRENT_TENANT})"
)


def upgrade() -> None:
    # tenant_isolation likhne par bhi lagti hai. System roles dikhne lagenge, to
    # purane expression se unki permissions likhna bhi allowed ho jata. Isliye
    # pehle use sirf apne tenant ke roles tak rakhte hain.
    op.execute(
        "ALTER POLICY tenant_isolation ON role_permissions "
        f"USING ({OWN_ROLE}) WITH CHECK ({OWN_ROLE})"
    )
    op.execute(
        "CREATE POLICY system_roles_read ON roles "
        f"FOR SELECT TO app_runtime USING ({SYSTEM_ROLE})"
    )
    # Subquery par roles ki RLS lagti hai, to dusre tenant ke roles yahan nahi aate.
    op.execute(
        "CREATE POLICY system_roles_read ON role_permissions "
        f"FOR SELECT TO app_runtime USING ({ROLE_VISIBLE})"
    )
    # Token (issuer, subject) se user id dhoondhne ke liye. Email columns nahi.
    op.execute("GRANT SELECT (id, issuer, subject) ON users TO app_runtime")


def downgrade() -> None:
    op.execute("REVOKE SELECT (id, issuer, subject) ON users FROM app_runtime")
    op.execute("DROP POLICY system_roles_read ON role_permissions")
    op.execute("DROP POLICY system_roles_read ON roles")
    op.execute(
        "ALTER POLICY tenant_isolation ON role_permissions "
        f"USING ({ROLE_VISIBLE}) WITH CHECK ({ROLE_VISIBLE})"
    )
