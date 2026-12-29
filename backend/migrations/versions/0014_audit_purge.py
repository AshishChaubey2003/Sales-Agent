"""app_maintenance may delete expired audit_events rows, nothing else

Trigger hi niyam hai: DELETE sirf app_maintenance se, sirf `app.audit_purge = on`
wali transaction me, aur sirf tenant ki retention (kam se kam 365 din) se purani
row. UPDATE aur TRUNCATE sabke liye band rehte hain. Role 0012 ne banaya tha;
login aur password db-bootstrap deta hai (APP_MAINTENANCE_PASSWORD).

Revision ID: 0014
Revises: 0013
"""

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

# Setting kam ho tab bhi isse nayi row kabhi nahi jati (owner ka faisla, 2026-12-29).
RETENTION_FLOOR_DAYS = 365

# tenant_settings yahan app_maintenance ke naam se padhi jati hai (SECURITY DEFINER
# nahi), to RLS lagti hai: app.tenant_id set na ho ya settings row na ho, to
# retention NULL rehti hai aur DELETE mana ho jata hai.
GUARDED_MUTATION = f"""
CREATE OR REPLACE FUNCTION forbid_audit_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    retention integer;
BEGIN
    IF TG_OP = 'DELETE' AND current_user = 'app_maintenance'
       AND current_setting('app.audit_purge', true) = 'on' THEN
        SELECT greatest(retention_audit_days, {RETENTION_FLOOR_DAYS}) INTO retention
        FROM tenant_settings WHERE tenant_id = OLD.tenant_id;
        IF retention IS NOT NULL
           AND OLD.created_at < now() - make_interval(days => retention) THEN
            RETURN OLD;
        END IF;
    END IF;
    RAISE EXCEPTION 'audit_events is append-only';
END
$$;
"""

# 0005 ka body, akshar-akshar wahi: downgrade ke baad 0012 ka fingerprint milna chahiye.
ORIGINAL_MUTATION = """
CREATE OR REPLACE FUNCTION forbid_audit_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_events is append-only';
END
$$;
"""

GRANTS = (
    "GRANT SELECT (id, status) ON tenants TO app_maintenance",
    "GRANT SELECT (tenant_id, retention_audit_days) ON tenant_settings "
    "TO app_maintenance",
    "GRANT SELECT (id, tenant_id, created_at), DELETE ON audit_events "
    "TO app_maintenance",
    # Purge ka apna record. id aur created_at par haq nahi.
    "GRANT INSERT (tenant_id, actor_type, actor_user_id, action, resource_type, "
    "resource_id, outcome, request_id, detail) ON audit_events TO app_maintenance",
)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(GUARDED_MUTATION)
    for grant in GRANTS:
        op.execute(grant)
    # Saare tenants dekhne ke liye; tenant_settings aur audit_events par
    # tenant_isolation hi lagti hai, ek tenant ek baar.
    op.execute(
        "CREATE POLICY maintenance_reads_tenants ON tenants FOR SELECT "
        "TO app_maintenance USING (true)"
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("DROP POLICY maintenance_reads_tenants ON tenants")
    op.execute(
        "REVOKE ALL ON tenants, tenant_settings, audit_events FROM app_maintenance"
    )
    op.execute(ORIGINAL_MUTATION)
