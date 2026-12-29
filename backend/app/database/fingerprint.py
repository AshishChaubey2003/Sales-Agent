"""Database me rakha hua chalne-layak code pehchanta hai (triggers, functions, ...).

Kyun: trigger us role ki power se chalta hai jo row badalta hai. app_owner apni
table par trigger laga sakta hai, aur superuser us table me likhe to wo code
superuser ban kar chalta. Isliye superuser Alembic tabhi chalata hai jab database
bilkul waisa ho jaisa migration 0012 ne chhoda tha (`fingerprint_0012.txt`).

Ye queries sirf catalog padhti hain, app ki kisi table ya function ko nahi chhooti,
aur search_path = pg_catalog ke saath chalti hain taaki `public` me rakha hua
same-naam ka function ya operator beech me na aaye.
"""

from pathlib import Path

from sqlalchemy import Connection, text

EXPECTED_FILE = Path(__file__).with_name("fingerprint_0012.txt")

# Superuser ke apne objects app_owner nahi badal sakta, isliye wo list me nahi.
NOT_SUPER = "NOT (SELECT r.rolsuper FROM pg_roles r WHERE r.oid = {owner})"
RELATION = (
    f"c.oid >= 16384 AND {NOT_SUPER.format(owner='c.relowner')} "
    "AND c.relnamespace <> 'pg_toast'::regnamespace"
)
ACL = (
    "coalesce((SELECT string_agg(format('%s:%s:%s', CASE a.grantee WHEN 0 THEN "
    "'PUBLIC' ELSE pg_get_userbyid(a.grantee) END, a.privilege_type, "
    "a.is_grantable), ',' ORDER BY pg_get_userbyid(a.grantee), a.privilege_type) "
    "FROM aclexplode({acl}) a), '-')"
)

# Bandit yahan SQL jodne par tokta hai. Saare tukde isi file ke constants hain,
# bahar ka koi input nahi.
QUERIES = (
    # Jaal: har tarah ka object jiska owner superuser nahi (tables, functions,
    # operators, types, collations, operator classes, large objects, ...).
    "SELECT 'owned', pg_get_userbyid(s.refobjid)::text, "  # nosec B608
    "pg_describe_object(s.classid, s.objid, s.objsubid) FROM pg_shdepend s "
    "WHERE s.refclassid = 'pg_authid'::regclass AND s.deptype = 'o' "
    "AND s.dbid = (SELECT oid FROM pg_database WHERE datname = current_database()) "
    f"AND {NOT_SUPER.format(owner='s.refobjid')}",
    "SELECT 'relation', c.oid::regclass::text, concat_ws(' ', c.relkind, "  # nosec B608
    "pg_get_userbyid(c.relowner), c.relpersistence, c.relrowsecurity, "
    "c.relforcerowsecurity, c.relreplident, c.relispartition, "
    "(SELECT amname FROM pg_am WHERE oid = c.relam), "
    f"coalesce(c.reloptions::text, '-'), {ACL.format(acl='c.relacl')}) "
    f"FROM pg_class c WHERE {RELATION}",
    # attoptions nahi: usme sirf planner ke ginti ke andaaze hote hain, code nahi.
    "SELECT 'column', format('%s.%s', c.oid::regclass, a.attname), "  # nosec B608
    "concat_ws(' ', a.attnum, format_type(a.atttypid, a.atttypmod), a.attnotnull, "
    "'identity=' || a.attidentity::text, 'generated=' || a.attgenerated::text, "
    "a.attcollation::regcollation, "
    f"{ACL.format(acl='a.attacl')}) FROM pg_attribute a "
    "JOIN pg_class c ON c.oid = a.attrelid WHERE a.attnum > 0 AND NOT a.attisdropped "
    f"AND c.relkind <> 'i' AND {RELATION}",
    "SELECT 'default', format('%s.%s', c.oid::regclass, a.attname), "  # nosec B608
    "pg_get_expr(d.adbin, d.adrelid) FROM pg_attrdef d "
    "JOIN pg_class c ON c.oid = d.adrelid "
    "JOIN pg_attribute a ON a.attrelid = d.adrelid AND a.attnum = d.adnum "
    f"WHERE {RELATION}",
    "SELECT 'constraint', format('%s.%s', k.conrelid::regclass, k.conname), "  # nosec B608
    "concat_ws(' ', pg_get_constraintdef(k.oid), k.convalidated, k.contypid::regtype) "
    "FROM pg_constraint k LEFT JOIN pg_class c ON c.oid = k.conrelid "
    f"WHERE k.oid >= 16384 AND (c.oid IS NULL OR {RELATION})",
    "SELECT 'index', i.indexrelid::regclass::text, concat_ws(' ', "  # nosec B608
    "pg_get_indexdef(i.indexrelid), i.indisvalid, i.indisready, i.indisreplident) "
    f"FROM pg_index i JOIN pg_class c ON c.oid = i.indrelid WHERE {RELATION}",
    # Foreign key ke andaruni triggers ke naam me OID hota hai, isliye constraint.
    "SELECT 'trigger', format('%s.%s', t.tgrelid::regclass, CASE WHEN t.tgisinternal "  # nosec B608
    "THEN (SELECT conname FROM pg_constraint WHERE oid = t.tgconstraint) "
    "ELSE t.tgname END), concat_ws(' ', t.tgenabled, t.tgfoid::regprocedure, "
    "CASE WHEN NOT t.tgisinternal THEN pg_get_triggerdef(t.oid) END) FROM pg_trigger t "
    f"JOIN pg_class c ON c.oid = t.tgrelid WHERE {RELATION}",
    "SELECT 'rule', format('%s.%s', w.ev_class::regclass, w.rulename), "  # nosec B608
    "concat_ws(' ', w.ev_enabled, pg_get_ruledef(w.oid)) FROM pg_rewrite w "
    f"JOIN pg_class c ON c.oid = w.ev_class WHERE {RELATION}",
    "SELECT 'policy', format('%s.%s', p.polrelid::regclass, p.polname), "  # nosec B608
    "concat_ws(' ', p.polcmd, p.polpermissive, (SELECT string_agg(CASE x WHEN 0 THEN "
    "'PUBLIC' ELSE pg_get_userbyid(x) END, ',' ORDER BY pg_get_userbyid(x)) "
    "FROM unnest(p.polroles) x), 'using', pg_get_expr(p.polqual, p.polrelid), "
    "'check', pg_get_expr(p.polwithcheck, p.polrelid)) FROM pg_policy p "
    f"JOIN pg_class c ON c.oid = p.polrelid WHERE {RELATION}",
    # Aggregate ka functiondef nahi hota; uske hisse ('owned' ke saath) yahan hain.
    "SELECT 'function', p.oid::regprocedure::text, concat_ws(' ', "  # nosec B608
    "pg_get_userbyid(p.proowner), CASE WHEN p.prokind = 'a' THEN (SELECT concat_ws("
    "' ', g.aggtransfn, g.aggfinalfn, g.agginitval) FROM pg_aggregate g "
    "WHERE g.aggfnoid = p.oid) ELSE pg_get_functiondef(p.oid) END, "
    f"{ACL.format(acl='p.proacl')}) FROM pg_proc p WHERE p.oid >= 16384 "
    f"AND {NOT_SUPER.format(owner='p.proowner')}",
    # Superuser ke extensions (jaise btree_gist) ke operators aur types yahan nahi:
    # unhe sirf superuser bana sakta hai, app_owner ke paas database par CREATE nahi.
    "SELECT 'operator', o.oid::regoperator::text, concat_ws(' ', "  # nosec B608
    "o.oprcode::regprocedure, o.oprrest::regproc, o.oprjoin::regproc) "
    "FROM pg_operator o WHERE o.oid >= 16384 "
    f"AND {NOT_SUPER.format(owner='o.oprowner')}",
    "SELECT 'cast', format('%s as %s', k.castsource::regtype, k.casttarget::regtype), "
    "concat_ws(' ', k.castfunc::regprocedure, k.castcontext, k.castmethod) "
    "FROM pg_cast k WHERE k.oid >= 16384",
    "SELECT 'transform', format('%s %s', t.trftype::regtype, t.trflang), "
    "concat_ws(' ', t.trffromsql, t.trftosql) FROM pg_transform t",
    # Table ke saath bane row type aur array type yahan nahi, wo 'relation' me hain.
    "SELECT 'type', t.oid::regtype::text, concat_ws(' ', t.typtype, "  # nosec B608
    "pg_get_userbyid(t.typowner), t.typinput, t.typoutput, t.typbasetype::regtype, "
    "t.typdefault) FROM pg_type t LEFT JOIN pg_class c ON c.oid = t.typrelid "
    "WHERE t.oid >= 16384 AND t.typelem = 0 "
    f"AND {NOT_SUPER.format(owner='t.typowner')} "
    "AND (c.oid IS NULL OR c.relkind = 'c')",
    "SELECT 'inherits', i.inhrelid::regclass::text, i.inhparent::regclass::text "  # nosec B608
    f"FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid WHERE {RELATION}",
    "SELECT 'event trigger', e.evtname::text, concat_ws(' ', e.evtevent, "
    "e.evtenabled, e.evtfoid::regprocedure) FROM pg_event_trigger e",
    "SELECT 'language', l.lanname::text, l.lanpltrusted::text FROM pg_language l",
    "SELECT 'extension', e.extname::text, pg_get_userbyid(e.extowner)::text "  # nosec B608
    f"FROM pg_extension e WHERE {NOT_SUPER.format(owner='e.extowner')}",
    "SELECT 'schema', n.nspname::text, concat_ws(' ', pg_get_userbyid(n.nspowner), "  # nosec B608
    f"{ACL.format(acl='n.nspacl')}) FROM pg_namespace n WHERE n.nspname !~ '^pg_'",
    "SELECT 'default acl', concat_ws(' ', pg_get_userbyid(d.defaclrole), "  # nosec B608
    "coalesce(d.defaclnamespace::regnamespace::text, '-'), d.defaclobjtype), "
    f"{ACL.format(acl='d.defaclacl')} FROM pg_default_acl d",
)


def read_fingerprint(connection: Connection) -> list[str]:
    """Database ke code ki list. Ek transaction ke andar chalao."""
    # `true`: setting transaction ke saath khatam, aage ki migrations par asar nahi.
    connection.execute(
        text("SELECT pg_catalog.set_config('search_path', 'pg_catalog, pg_temp', true)")
    )
    lines: set[str] = set()
    for query in QUERIES:
        for row in connection.execute(text(query.replace(":", r"\:"))):
            lines.add(" | ".join(str(part) for part in row).replace("\n", "\\n"))
    return sorted(lines)


def expected_fingerprint() -> list[str]:
    return EXPECTED_FILE.read_text(encoding="utf-8").splitlines()


def differences(connection: Connection) -> list[str]:
    """Khaali list = database bilkul migration 0012 jaisa hai."""
    found, expected = set(read_fingerprint(connection)), set(expected_fingerprint())
    return [f"unexpected: {line}" for line in sorted(found - expected)] + [
        f"missing: {line}" for line in sorted(expected - found)
    ]


def main() -> int:  # pragma: no cover
    """Developer ke liye: maujooda fingerprint print karta hai."""
    from app.config import BootstrapSettings
    from app.database.session import build_database_url, create_db_engine

    settings = BootstrapSettings()  # pyright: ignore[reportCallIssue]
    engine = create_db_engine(build_database_url(settings))
    with engine.connect() as connection:
        print("\n".join(read_fingerprint(connection)))
    engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
