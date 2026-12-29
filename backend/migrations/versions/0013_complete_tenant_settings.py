"""every tenant has settings; rights for the tenant APIs

app_owner se chalne wali pehli migration (dekho DATABASE_DESIGN.md section 27).

Revision ID: 0013
Revises: 0012
"""

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

# retention_messages_days ka check 0003 me hai.
POSITIVE_DAYS = {
    "tenant_settings_widget_sessions_days_check": "retention_widget_sessions_days",
    "tenant_settings_ai_traces_days_check": "retention_ai_traces_days",
    "tenant_settings_voice_events_days_check": "retention_voice_events_days",
    "tenant_settings_audit_days_check": "retention_audit_days",
}
# retention_audit_days aur voice_recording_enabled jaan boojh kar nahi: company ka
# admin apne audit records jaldi na mitwa sake, aur recording abhi approved nahi.
EDITABLE = (
    "default_language, retention_messages_days, retention_widget_sessions_days, "
    "retention_ai_traces_days, retention_voice_events_days, updated_at"
)
FORCED = ("tenants", "tenant_settings")

CHECK_EVERY_TENANT_HAS_SETTINGS = """
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM tenants t
        LEFT JOIN tenant_settings s ON s.tenant_id = t.id
        WHERE s.tenant_id IS NULL
    ) THEN
        RAISE EXCEPTION 'some tenants still have no settings';
    END IF;
END
$$
"""


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    # app_owner par bhi RLS lagti hai, isliye rows dekhne ke liye FORCE thodi der
    # hatate hain. Fail ho to poori transaction ke saath FORCE wapas aa jata hai.
    for table in FORCED:
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "INSERT INTO tenant_settings (tenant_id) SELECT id FROM tenants "
        "ON CONFLICT (tenant_id) DO NOTHING"
    )
    op.execute(CHECK_EVERY_TENANT_HAS_SETTINGS)
    for table in FORCED:
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")

    for name, column in POSITIVE_DAYS.items():
        op.execute(
            f"ALTER TABLE tenant_settings ADD CONSTRAINT {name} CHECK ({column} > 0)"
        )

    # Settings ki row ab tenant ke saath app_platform banata hai (baaki default).
    op.execute("GRANT INSERT (tenant_id) ON tenant_settings TO app_platform")
    op.execute("REVOKE INSERT, UPDATE ON tenant_settings FROM app_runtime")
    op.execute(f"GRANT UPDATE ({EDITABLE}) ON tenant_settings TO app_runtime")

    # Sirf status, aur sirf active <-> suspended. Deleted tenant yahan se na bane,
    # na wapas aaye.
    op.execute("GRANT UPDATE (status) ON tenants TO app_platform")
    op.execute(
        "CREATE POLICY platform_change_status ON tenants FOR UPDATE TO app_platform "
        "USING (status <> 'deleted') WITH CHECK (status IN ('active', 'suspended'))"
    )


def downgrade() -> None:
    # Bani hui settings rows rehti hain: unhe hatana data mitana hota.
    op.execute("DROP POLICY platform_change_status ON tenants")
    op.execute("REVOKE UPDATE (status) ON tenants FROM app_platform")
    op.execute(f"REVOKE UPDATE ({EDITABLE}) ON tenant_settings FROM app_runtime")
    op.execute("GRANT INSERT, UPDATE ON tenant_settings TO app_runtime")
    op.execute("REVOKE INSERT (tenant_id) ON tenant_settings FROM app_platform")
    for name in POSITIVE_DAYS:
        op.execute(f"ALTER TABLE tenant_settings DROP CONSTRAINT {name}")
