"""create append-only audit_events

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

TENANT_MATCH = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"

FORBID_MUTATION = """
CREATE FUNCTION forbid_audit_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_events is append-only';
END
$$;
"""


def upgrade() -> None:
    # tenant_id soft reference hai (FK nahi): audit tenant se zyada jeeta hai.
    op.create_table(
        "audit_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("actor_type", sa.Text(), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("resource_type", sa.Text(), nullable=False),
        sa.Column("resource_id", sa.Text(), nullable=True),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=True),
        sa.Column("ip_hash", sa.Text(), nullable=True),
        sa.Column(
            "detail",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="audit_events_pkey"),
        sa.CheckConstraint(
            "actor_type IN ('user', 'widget', 'system', 'ai', 'platform_admin')",
            name="audit_events_actor_type_check",
        ),
        sa.CheckConstraint(
            "outcome IN ('success', 'denied', 'failure')",
            name="audit_events_outcome_check",
        ),
    )
    op.execute(
        "CREATE INDEX audit_events_tenant_created_idx "
        "ON audit_events (tenant_id, created_at DESC)"
    )
    op.execute("ALTER TABLE audit_events ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE audit_events FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON audit_events "
        f"USING ({TENANT_MATCH}) WITH CHECK ({TENANT_MATCH})"
    )
    # Append-only: UPDATE, DELETE aur TRUNCATE owner ke liye bhi band.
    op.execute(FORBID_MUTATION)
    op.execute(
        "CREATE TRIGGER audit_events_immutable "
        "BEFORE UPDATE OR DELETE ON audit_events "
        "FOR EACH ROW EXECUTE FUNCTION forbid_audit_mutation()"
    )
    op.execute(
        "CREATE TRIGGER audit_events_no_truncate "
        "BEFORE TRUNCATE ON audit_events "
        "FOR EACH STATEMENT EXECUTE FUNCTION forbid_audit_mutation()"
    )
    # Runtime ko sirf INSERT. SELECT, UPDATE, DELETE kuch nahi.
    op.execute("GRANT INSERT ON audit_events TO app_runtime")


def downgrade() -> None:
    # Dhyan: ye audit history hata deta hai. Sirf local dev me chalao.
    op.drop_table("audit_events")
    op.execute("DROP FUNCTION forbid_audit_mutation()")
