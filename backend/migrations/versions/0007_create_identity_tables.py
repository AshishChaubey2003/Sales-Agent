"""identity tables: users, roles, permissions, role_permissions, memberships

Revision ID: 0007
Revises: 0006
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

CURRENT_TENANT = "nullif(current_setting('app.tenant_id', true), '')::uuid"
TENANT_MATCH = f"tenant_id = {CURRENT_TENANT}"
# role_permissions me tenant_id nahi hai. Row tabhi dikhe jab uska role dikhe
# (subquery par roles ki apni RLS lagti hai).
ROLE_VISIBLE = "EXISTS (SELECT 1 FROM roles r WHERE r.id = role_permissions.role_id)"

# Shuruaati catalogue. Koi role inhe abhi nahi paata, to isse koi access nahi milta.
PERMISSIONS = (
    "tenant.read",
    "tenant_settings.read",
    "tenant_settings.update",
    "members.read",
    "members.manage",
    "leads.read",
)

# Membership ka role usi tenant ka ho, ya system role (tenant_id NULL).
# Role na mile (ya RLS se na dikhe) to bhi mana: fail closed.
CHECK_ROLE_TENANT = """
CREATE FUNCTION check_membership_role_tenant() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE
    role_tenant uuid;
BEGIN
    SELECT tenant_id INTO role_tenant FROM public.roles WHERE id = NEW.role_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'role is not available for this membership'
            USING ERRCODE = 'check_violation';
    END IF;
    IF role_tenant IS NOT NULL AND role_tenant <> NEW.tenant_id THEN
        RAISE EXCEPTION 'role belongs to another tenant'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$
"""

# Role ka tenant baad me badle to purani memberships cross-tenant ho jayengi.
FORBID_ROLE_TENANT_CHANGE = """
CREATE FUNCTION forbid_role_tenant_change() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
    IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id THEN
        RAISE EXCEPTION 'roles.tenant_id cannot be changed'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$
"""


def _id() -> sa.Column:
    return sa.Column(
        "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
    )


def _created_at() -> sa.Column:
    return sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        server_default=sa.text("now()"),
        nullable=False,
    )


def _enable_rls(table: str, expression: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table} "
        f"USING ({expression}) WITH CHECK ({expression})"
    )


def upgrade() -> None:
    # users global hai (tenant_id nahi). Email columns khaali rahenge jab tak
    # field encryption (P5-1) nahi aata. Plaintext email yahan kabhi nahi.
    op.create_table(
        "users",
        _id(),
        sa.Column("issuer", sa.Text(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("email_ciphertext", sa.LargeBinary(), nullable=True),
        sa.Column("email_blind_index", sa.LargeBinary(), nullable=True),
        sa.Column("key_id", sa.Text(), nullable=True),
        _created_at(),
        sa.PrimaryKeyConstraint("id", name="users_pkey"),
        sa.UniqueConstraint("issuer", "subject", name="users_issuer_subject_key"),
        sa.CheckConstraint(
            "issuer <> '' AND subject <> ''", name="users_identity_check"
        ),
    )
    op.create_table(
        "roles",
        _id(),
        sa.Column("tenant_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.Text(), nullable=False),
        _created_at(),
        sa.PrimaryKeyConstraint("id", name="roles_pkey"),
        sa.UniqueConstraint("tenant_id", "id", name="roles_tenant_id_id_key"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name="roles_tenant_fk", ondelete="CASCADE"
        ),
        sa.CheckConstraint("name <> ''", name="roles_name_check"),
    )
    op.execute(
        "CREATE UNIQUE INDEX roles_tenant_name_key ON roles "
        "(coalesce(tenant_id, '00000000-0000-0000-0000-000000000000'::uuid), name)"
    )
    op.create_table(
        "permissions",
        _id(),
        sa.Column("code", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="permissions_pkey"),
        sa.UniqueConstraint("code", name="permissions_code_key"),
    )
    op.create_table(
        "role_permissions",
        sa.Column("role_id", sa.Uuid(), nullable=False),
        sa.Column("permission_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint(
            "role_id", "permission_id", name="role_permissions_pkey"
        ),
        sa.ForeignKeyConstraint(
            ["role_id"],
            ["roles.id"],
            name="role_permissions_role_fk",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["permission_id"],
            ["permissions.id"],
            name="role_permissions_permission_fk",
            ondelete="CASCADE",
        ),
    )
    op.create_table(
        "memberships",
        _id(),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("role_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.Text(), server_default="invited", nullable=False),
        _created_at(),
        sa.PrimaryKeyConstraint("id", name="memberships_pkey"),
        sa.UniqueConstraint("tenant_id", "id", name="memberships_tenant_id_id_key"),
        sa.UniqueConstraint("tenant_id", "user_id", name="memberships_tenant_user_key"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="memberships_tenant_fk",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="memberships_user_fk", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["role_id"], ["roles.id"], name="memberships_role_fk"),
        sa.CheckConstraint(
            "status IN ('invited', 'active', 'suspended')",
            name="memberships_status_check",
        ),
    )
    op.execute("CREATE INDEX memberships_user_id_idx ON memberships (user_id)")

    op.execute(CHECK_ROLE_TENANT)
    op.execute(
        "CREATE TRIGGER memberships_role_tenant "
        "BEFORE INSERT OR UPDATE OF tenant_id, role_id ON memberships "
        "FOR EACH ROW EXECUTE FUNCTION check_membership_role_tenant()"
    )
    op.execute(FORBID_ROLE_TENANT_CHANGE)
    op.execute(
        "CREATE TRIGGER roles_tenant_immutable BEFORE UPDATE OF tenant_id ON roles "
        "FOR EACH ROW EXECUTE FUNCTION forbid_role_tenant_change()"
    )

    _enable_rls("roles", TENANT_MATCH)
    _enable_rls("memberships", TENANT_MATCH)
    _enable_rls("role_permissions", ROLE_VISIBLE)

    # Sirf padhne ka haq. Likhne ke grants un APIs ke saath aayenge jinhe chahiye.
    # users par abhi koi grant nahi (global table, login flow P2-5 me).
    op.execute("GRANT SELECT ON roles, memberships TO app_runtime")
    op.execute("GRANT SELECT ON permissions, role_permissions TO app_runtime")

    permissions = sa.table("permissions", sa.column("code", sa.Text()))
    op.bulk_insert(permissions, [{"code": code} for code in PERMISSIONS])


def downgrade() -> None:
    op.drop_table("memberships")
    op.drop_table("role_permissions")
    op.drop_table("permissions")
    op.drop_table("roles")
    op.drop_table("users")
    op.execute("DROP FUNCTION check_membership_role_tenant()")
    op.execute("DROP FUNCTION forbid_role_tenant_change()")
