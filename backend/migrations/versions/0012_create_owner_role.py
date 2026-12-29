"""app_owner owns the schema, app_maintenance is reserved

Superuser se chalne wali AAKHRI migration. 0013 se aage sab app_owner se.
Rollback sirf `python -m app.database.provision --rollback-owner` se karo.

Revision ID: 0012
Revises: 0011
"""

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

TABLES = (
    "alembic_version",
    "audit_events",
    "memberships",
    "permissions",
    "role_permissions",
    "roles",
    "security_events",
    "tenant_settings",
    "tenants",
    "users",
)
FUNCTIONS = (
    "check_membership_role_tenant()",
    "forbid_audit_mutation()",
    "forbid_role_tenant_change()",
    "forbid_security_event_mutation()",
)
FLAGS = "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"

# Roles poore server ke hote hain, ek database ke nahi. Isliye pehle se ho sakte
# hain; tab unhe badalte nahi, sirf jaanchte hain.
CREATE_ROLES = f"""
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_owner') THEN
        CREATE ROLE app_owner LOGIN {FLAGS};
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_maintenance') THEN
        CREATE ROLE app_maintenance NOLOGIN {FLAGS};
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_roles
        WHERE rolname IN ('app_owner', 'app_maintenance')
        AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication
             OR rolbypassrls OR rolcanlogin <> (rolname = 'app_owner'))
    ) THEN
        RAISE EXCEPTION 'app_owner or app_maintenance has unexpected role flags';
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_auth_members
        WHERE member IN ('app_owner'::regrole, 'app_maintenance'::regrole)
        OR roleid IN ('app_owner'::regrole, 'app_maintenance'::regrole)
    ) THEN
        RAISE EXCEPTION 'app_owner or app_maintenance has role memberships';
    END IF;
    -- app_maintenance kahin bhi, aur app_owner is database me, khaali haath ho.
    IF EXISTS (
        SELECT 1 FROM pg_shdepend
        WHERE refclassid = 'pg_authid'::regclass
        AND (refobjid = 'app_maintenance'::regrole
             OR (refobjid = 'app_owner'::regrole AND dbid =
                 (SELECT oid FROM pg_database WHERE datname = current_database())))
    ) THEN
        RAISE EXCEPTION 'app_owner or app_maintenance already owns or can use objects';
    END IF;
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO app_owner', current_database());
END
$$;
"""

# Table ke saath uske index, identity sequence aur TOAST ka owner bhi badalta hai.
CHECK_OWNERSHIP = f"""
DO $$
DECLARE
    tables text[] := ARRAY[{", ".join(f"'{t}'" for t in TABLES)}];
    wrong text;
BEGIN
    SELECT string_agg(c.relname, ', ') INTO wrong
    FROM pg_class c
    LEFT JOIN pg_index i ON i.indexrelid = c.oid
    LEFT JOIN pg_depend d ON d.objid = c.oid AND d.classid = 'pg_class'::regclass
        AND d.refclassid = 'pg_class'::regclass AND d.deptype = 'i'
    JOIN pg_class t ON t.oid = coalesce(i.indrelid, d.refobjid, c.oid)
        OR t.reltoastrelid = c.oid
    WHERE t.relnamespace = 'public'::regnamespace AND t.relname = ANY(tables)
    AND c.relowner <> 'app_owner'::regrole;
    IF wrong IS NOT NULL THEN
        RAISE EXCEPTION 'not owned by app_owner: %', wrong;
    END IF;
END
$$;
"""


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(CREATE_ROLES)
    op.execute("GRANT USAGE, CREATE ON SCHEMA public TO app_owner")
    for table in TABLES:
        op.execute(f"ALTER TABLE public.{table} OWNER TO app_owner")
    for function in FUNCTIONS:
        op.execute(f"ALTER FUNCTION public.{function} OWNER TO app_owner")
    # Naya function har role chala sakta hai (PUBLIC). app_owner ke liye ye band.
    # Schema tak seemit karne se asar nahi hota, isliye global.
    op.execute(
        "ALTER DEFAULT PRIVILEGES FOR ROLE app_owner "
        "REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC"
    )
    op.execute(CHECK_OWNERSHIP)


def downgrade() -> None:
    # DROP OWNED kabhi nahi: wo app ki tables hi mita deta. app_owner ke paas kuch
    # aur bacha ho to DROP ROLE fail hota hai aur poora rollback wapas ho jata hai.
    op.execute("SET LOCAL lock_timeout = '5s'")
    for table in TABLES:
        op.execute(f"ALTER TABLE public.{table} OWNER TO CURRENT_USER")
    for function in FUNCTIONS:
        op.execute(f"ALTER FUNCTION public.{function} OWNER TO CURRENT_USER")
    op.execute(
        "ALTER DEFAULT PRIVILEGES FOR ROLE app_owner "
        "GRANT EXECUTE ON FUNCTIONS TO PUBLIC"
    )
    op.execute("REVOKE USAGE, CREATE ON SCHEMA public FROM app_owner")
    op.execute(
        "DO $$ BEGIN EXECUTE format('REVOKE CONNECT ON DATABASE %I FROM app_owner', "
        "current_database()); END $$"
    )
    op.execute("DROP ROLE app_owner")
    op.execute("DROP ROLE app_maintenance")
