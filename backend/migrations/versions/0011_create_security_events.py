"""append-only security_events for denied requests

Revision ID: 0011
Revises: 0010
"""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

TARGET_MATCH = (
    "target_tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"
)

FORBID_MUTATION = """
CREATE FUNCTION forbid_security_event_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'security_events is append-only';
END
$$;
"""


def upgrade() -> None:
    # target_tenant_id client ne maanga tha: tenant ho bhi sakta hai aur nahi bhi.
    # Isliye FK nahi. user_id bhi soft hai, record user se zyada jeeta hai.
    op.create_table(
        "security_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("target_tenant_id", sa.Uuid(), nullable=False),
        sa.Column("permission", sa.Text(), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="security_events_pkey"),
    )
    op.execute(
        "CREATE INDEX security_events_created_idx ON security_events (created_at)"
    )
    op.execute("ALTER TABLE security_events ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE security_events FORCE ROW LEVEL SECURITY")
    # Sirf INSERT ki policy. SELECT/UPDATE/DELETE ki koi policy nahi hai.
    op.execute(
        "CREATE POLICY security_events_insert ON security_events "
        f"FOR INSERT TO app_runtime WITH CHECK ({TARGET_MATCH})"
    )
    op.execute(FORBID_MUTATION)
    op.execute(
        "CREATE TRIGGER security_events_immutable "
        "BEFORE UPDATE OR DELETE ON security_events "
        "FOR EACH ROW EXECUTE FUNCTION forbid_security_event_mutation()"
    )
    op.execute(
        "CREATE TRIGGER security_events_no_truncate "
        "BEFORE TRUNCATE ON security_events "
        "FOR EACH STATEMENT EXECUTE FUNCTION forbid_security_event_mutation()"
    )
    # id aur created_at par haq nahi: API time ya number jhootha nahi likh sakti.
    op.execute(
        "GRANT INSERT (user_id, target_tenant_id, permission, request_id) "
        "ON security_events TO app_runtime"
    )


def downgrade() -> None:
    # Dhyan: ye saare security records hata deta hai. Sirf local dev me chalao.
    op.drop_table("security_events")
    op.execute("DROP FUNCTION forbid_security_event_mutation()")
