"""create tenant_settings with row level security

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

# Row tabhi dikhegi jab uska tenant_id transaction ke tenant se match kare.
# Context set na ho to nullif(...) NULL deta hai, aur koi row match nahi hoti.
TENANT_MATCH = (
    "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"
)


def _days_column(name: str, default: int) -> sa.Column:
    return sa.Column(name, sa.Integer(), server_default=str(default), nullable=False)


def upgrade() -> None:
    op.create_table(
        "tenant_settings",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        _days_column("retention_messages_days", 180),
        _days_column("retention_widget_sessions_days", 30),
        _days_column("retention_ai_traces_days", 30),
        _days_column("retention_voice_events_days", 30),
        _days_column("retention_audit_days", 365),
        sa.Column(
            "voice_recording_enabled",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("default_language", sa.Text(), server_default="en", nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("tenant_id", name="tenant_settings_pkey"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="tenant_settings_tenant_fk",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "retention_messages_days > 0", name="tenant_settings_messages_days_check"
        ),
        sa.CheckConstraint(
            "retention_voice_events_days <= retention_messages_days",
            name="tenant_settings_voice_days_check",
        ),
    )
    op.execute("ALTER TABLE tenant_settings ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE tenant_settings FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON tenant_settings "
        f"USING ({TENANT_MATCH}) WITH CHECK ({TENANT_MATCH})"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON tenant_settings TO app_runtime")


def downgrade() -> None:
    op.drop_table("tenant_settings")
