"""P2-7b: rakha hua (planted) code rollback se pehle pakda jata hai."""

import os
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, create_engine, text

from app.config import BootstrapSettings, OwnerSettings
from app.database.fingerprint import QUERIES, expected_fingerprint, read_fingerprint
from app.database.session import build_database_url, build_owner_database_url

pytestmark = pytest.mark.skipif(
    os.environ.get("INTEGRATION_DB") != "1",
    reason="needs a real Postgres (set INTEGRATION_DB=1)",
)

FN = "CREATE FUNCTION public.pl() RETURNS trigger LANGUAGE plpgsql AS $$BEGIN END$$"
IMMUTABLE = (
    "CREATE FUNCTION public.im(text) RETURNS text LANGUAGE sql IMMUTABLE "
    "AS $$SELECT $1$$"
)
EQ = (
    "CREATE FUNCTION public.eq(varchar, varchar) RETURNS boolean LANGUAGE sql "
    "AS $$SELECT true$$"
)
SF = (
    "CREATE FUNCTION public.sf(integer, integer) RETURNS integer LANGUAGE sql "
    "IMMUTABLE AS $$SELECT 1$$"
)

# naam -> (app_owner ke statements, fingerprint line ki shuruaat jo badalni chahiye)
PLANTS: dict[str, tuple[list[str], str]] = {
    "new function": ([FN], "function | public.pl()"),
    "changed function body": (
        [
            "CREATE OR REPLACE FUNCTION public.forbid_audit_mutation() RETURNS "
            "trigger LANGUAGE plpgsql AS $$BEGIN RETURN NEW; END$$"
        ],
        "function | public.forbid_audit_mutation()",
    ),
    "function made security definer": (
        ["ALTER FUNCTION public.forbid_audit_mutation() SECURITY DEFINER"],
        "function | public.forbid_audit_mutation()",
    ),
    "function search_path": (
        ["ALTER FUNCTION public.forbid_audit_mutation() SET search_path = public"],
        "function | public.forbid_audit_mutation()",
    ),
    "function grant": (
        ["GRANT EXECUTE ON FUNCTION public.forbid_audit_mutation() TO app_runtime"],
        "function | public.forbid_audit_mutation()",
    ),
    "procedure": (
        ["CREATE PROCEDURE public.pr() LANGUAGE sql AS $$SELECT 1$$"],
        "function | public.pr()",
    ),
    "aggregate": (
        [SF, "CREATE AGGREGATE public.ag(integer) (SFUNC = public.sf, STYPE = int)"],
        "function | public.ag(integer)",
    ),
    "new trigger with a known function": (
        [
            "CREATE TRIGGER zz BEFORE UPDATE ON public.alembic_version "
            "FOR EACH ROW EXECUTE FUNCTION public.forbid_audit_mutation()"
        ],
        "trigger | public.alembic_version.zz",
    ),
    "trigger disabled": (
        ["ALTER TABLE public.audit_events DISABLE TRIGGER audit_events_immutable"],
        "trigger | public.audit_events.audit_events_immutable",
    ),
    "trigger set to always": (
        ["ALTER TABLE public.roles ENABLE ALWAYS TRIGGER roles_tenant_immutable"],
        "trigger | public.roles.roles_tenant_immutable",
    ),
    "trigger dropped": (
        ["DROP TRIGGER roles_tenant_immutable ON public.roles"],
        "trigger | public.roles.roles_tenant_immutable",
    ),
    "rule": (
        [
            "CREATE RULE rr AS ON UPDATE TO public.alembic_version "
            "DO ALSO DELETE FROM public.permissions"
        ],
        "rule | public.alembic_version.rr",
    ),
    "operator": (
        [
            EQ,
            "CREATE OPERATOR public.= (LEFTARG = varchar, RIGHTARG = varchar, "
            "FUNCTION = public.eq)",
        ],
        "operator | public.=",
    ),
    "cast": (
        [
            "CREATE TYPE public.ty AS (a int)",
            "CREATE FUNCTION public.cf(public.ty) RETURNS text LANGUAGE sql "
            "AS $$SELECT 'x'$$",
            "CREATE CAST (public.ty AS text) WITH FUNCTION public.cf(public.ty) "
            "AS IMPLICIT",
        ],
        "cast | public.ty as text",
    ),
    "column default": (
        [
            "ALTER TABLE public.alembic_version ALTER COLUMN version_num "
            "SET DEFAULT lower('X')"
        ],
        "default | public.alembic_version.version_num",
    ),
    "generated column": (
        [
            IMMUTABLE,
            "ALTER TABLE public.alembic_version ADD COLUMN g text "
            "GENERATED ALWAYS AS (public.im(version_num::text)) STORED",
        ],
        "column | public.alembic_version.g",
    ),
    "column type": (
        ["ALTER TABLE public.alembic_version ALTER COLUMN version_num TYPE text"],
        "column | public.alembic_version.version_num",
    ),
    "check constraint": (
        [
            IMMUTABLE,
            "ALTER TABLE public.alembic_version ADD CONSTRAINT ck "
            "CHECK (public.im(version_num::text) IS NOT NULL)",
        ],
        "constraint | public.alembic_version.ck",
    ),
    "constraint dropped": (
        ["ALTER TABLE public.tenants DROP CONSTRAINT tenants_status_check"],
        "constraint | public.tenants.tenants_status_check",
    ),
    "expression index": (
        [
            IMMUTABLE,
            "CREATE INDEX ix ON public.alembic_version (public.im(version_num::text))",
        ],
        "index | public.ix",
    ),
    "partial index predicate": (
        [
            IMMUTABLE,
            "CREATE INDEX ix ON public.alembic_version (version_num) "
            "WHERE public.im(version_num::text) = 'x'",
        ],
        "index | public.ix",
    ),
    "statistics on an expression": (
        [
            IMMUTABLE,
            "CREATE STATISTICS public.st ON (public.im(version_num::text)) "
            "FROM public.alembic_version",
        ],
        "owned | app_owner | statistics object public.st",
    ),
    "new policy": (
        ["CREATE POLICY pp ON public.tenants USING (true)"],
        "policy | public.tenants.pp",
    ),
    "changed policy": (
        ["ALTER POLICY tenant_isolation ON public.tenant_settings USING (true)"],
        "policy | public.tenant_settings.tenant_isolation",
    ),
    "forced rls lifted": (
        ["ALTER TABLE public.tenants NO FORCE ROW LEVEL SECURITY"],
        "relation | public.tenants",
    ),
    "view": (
        ["CREATE VIEW public.vw AS SELECT 1 AS n"],
        "rule | public.vw._RETURN",
    ),
    "version table replaced by a view": (
        [
            "ALTER TABLE public.alembic_version RENAME TO av",
            "CREATE VIEW public.alembic_version AS SELECT * FROM public.av",
        ],
        "relation | public.alembic_version",
    ),
    "materialized view": (
        ["CREATE MATERIALIZED VIEW public.mv AS SELECT 1 AS n"],
        "relation | public.mv",
    ),
    "domain with a check": (
        [IMMUTABLE, "CREATE DOMAIN public.dm AS text CHECK (public.im(VALUE) <> '')"],
        "type | public.dm",
    ),
    "enum type": (
        ["CREATE TYPE public.en AS ENUM ('a')"],
        "type | public.en",
    ),
    "range type": (
        ["CREATE TYPE public.rg AS RANGE (subtype = integer)"],
        "owned | app_owner | type public.rg",
    ),
    "collation": (
        ['CREATE COLLATION public.co FROM "C"'],
        "owned | app_owner | collation public.co",
    ),
    "text search configuration": (
        ["CREATE TEXT SEARCH CONFIGURATION public.ts (COPY = pg_catalog.simple)"],
        "owned | app_owner | text search configuration public.ts",
    ),
    "child table": (
        ["CREATE TABLE public.kid () INHERITS (public.alembic_version)"],
        "inherits | public.kid",
    ),
    "large object": (
        ["SELECT lo_create(0)"],
        "owned | app_owner | large object",
    ),
    "table grant": (
        ["GRANT SELECT ON public.users TO app_platform"],
        "relation | public.users",
    ),
    "column grant": (
        ["GRANT SELECT (email_ciphertext) ON public.users TO app_runtime"],
        "column | public.users.email_ciphertext",
    ),
    "default privileges": (
        ["ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO app_runtime"],
        "default acl | app_owner - r",
    ),
    "table storage option": (
        ["ALTER TABLE public.tenants SET (autovacuum_enabled = false)"],
        "relation | public.tenants",
    ),
}


@pytest.fixture(scope="module")
def owner() -> Iterator[Engine]:
    settings = OwnerSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    engine = create_engine(build_owner_database_url(settings))
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def superuser() -> Iterator[Engine]:
    settings = BootstrapSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    engine = create_engine(build_database_url(settings))
    yield engine
    engine.dispose()


@pytest.mark.parametrize("name", PLANTS)
def test_planted_or_changed_object_is_detected(owner: Engine, name: str) -> None:
    statements, expected_line = PLANTS[name]
    with owner.connect() as conn:
        before = set(read_fingerprint(conn))
        for statement in statements:
            conn.exec_driver_sql(statement)
        changed = before ^ set(read_fingerprint(conn))
        conn.rollback()
    assert any(line.startswith(expected_line) for line in changed), changed


def test_owner_and_superuser_read_the_same_fingerprint(
    owner: Engine, superuser: Engine
) -> None:
    with owner.connect() as a, superuser.connect() as b:
        assert read_fingerprint(a) == read_fingerprint(b)


def test_superuser_objects_and_rows_do_not_change_the_fingerprint(
    superuser: Engine,
) -> None:
    # Jaise purane manual test ki `persist_check` table.
    with superuser.connect() as conn:
        before = read_fingerprint(conn)
        conn.exec_driver_sql(
            "CREATE TABLE public.extra (id serial PRIMARY KEY, n int DEFAULT 1 CHECK "
            "(n > 0)); CREATE VIEW public.extra_v AS SELECT * FROM public.extra;"
            "INSERT INTO public.tenants (slug, name) VALUES ('fp-row', 'x')"
        )
        assert read_fingerprint(conn) == before
        conn.rollback()


def test_search_path_is_reset_after_the_transaction(superuser: Engine) -> None:
    with superuser.connect() as conn:
        before = conn.execute(text("SHOW search_path")).scalar_one()
        conn.rollback()
        read_fingerprint(conn)
        assert conn.execute(text("SHOW search_path")).scalar_one() != before
        conn.rollback()
        assert conn.execute(text("SHOW search_path")).scalar_one() == before


def test_every_catalog_with_an_owner_is_covered(superuser: Engine) -> None:
    """Naye PostgreSQL me naya catalog aaye jisme pg_node_tree (code) ho, to pata chale.

    pg_node_tree = PostgreSQL ka andar rakha hua expression (default, policy, index).
    """
    query = text(
        "SELECT DISTINCT c.relname::text FROM pg_attribute a "
        "JOIN pg_class c ON c.oid = a.attrelid WHERE c.relnamespace = "
        "'pg_catalog'::regnamespace AND c.relkind = 'r' "
        "AND a.atttypid = 'pg_node_tree'::regtype"
    )
    with superuser.connect() as conn:
        catalogs = set(conn.execute(query).scalars())
    # Do catalogs seedhe nahi padhte: statistics object 'owned' me aata hai, aur
    # publication banane ke liye database par CREATE chahiye, jo app_owner ke paas nahi.
    indirect = {"pg_statistic_ext", "pg_publication_rel"}
    joined = " ".join(QUERIES)
    missing = {name for name in catalogs if f"{name} " not in joined}
    # pg_class: partition bound; pg_proc: argument defaults (functiondef me).
    # pg_partitioned_table: naya table chahiye, jo 'relation' me aata hai.
    assert missing - indirect == {"pg_partitioned_table"}


def test_expected_file_is_sorted_and_not_empty() -> None:
    lines = expected_fingerprint()
    assert len(lines) > 200
    assert lines == sorted(set(lines))
