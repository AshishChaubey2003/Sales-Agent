"""allow app_runtime to create tenants

Revision ID: 0004
Revises: 0003
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Sirf INSERT. UPDATE/DELETE runtime ko nahi milta.
    op.execute("GRANT INSERT ON tenants TO app_runtime")


def downgrade() -> None:
    op.execute("REVOKE INSERT ON tenants FROM app_runtime")
