"""Kaun si migration kaun chala sakta hai.

0001 se 0012: sirf superuser (`db-bootstrap`). 0013 se aage: sirf app_owner.
Poora raasta PEHLE jaancha jata hai, koi bhi step chalne se pehle, isliye purani
revision se shuru karke guard ko paar nahi kar sakte.
"""

from collections.abc import Callable, Iterable
from typing import Any

from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from sqlalchemy import Connection, text

from app.database.fingerprint import differences

LAST_BOOTSTRAP_REVISION = "0012"

WHO = (
    "SELECT session_user::text AS login, current_user::text AS role, "
    "(SELECT pg_catalog.bool_and(rolsuper) FROM pg_catalog.pg_roles "
    "WHERE rolname IN (session_user, current_user)) AS superuser, "
    # SET ROLE ke baad bhi session RESET ROLE se wapas superuser ban sakta hai.
    "(SELECT pg_catalog.bool_or(rolsuper) FROM pg_catalog.pg_roles "
    "WHERE rolname IN (session_user, current_user)) AS can_be_superuser"
)
OWNER_HAS_OBJECTS = (
    "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_shdepend s "
    "JOIN pg_catalog.pg_roles r ON r.oid = s.refobjid "
    "WHERE r.rolname = 'app_owner' AND s.deptype = 'o' AND s.dbid = (SELECT oid "
    "FROM pg_catalog.pg_database WHERE datname = pg_catalog.current_database()))"
)
OWNER_CAN_ACT = (
    "SELECT rolcanlogin "
    "OR EXISTS (SELECT 1 FROM pg_catalog.pg_stat_activity WHERE usesysid = r.oid) "
    "OR EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members WHERE roleid = r.oid) "
    "OR EXISTS (SELECT 1 FROM pg_catalog.pg_prepared_xacts) "
    "FROM pg_catalog.pg_roles r WHERE rolname = 'app_owner'"
)
# --sql wali file haath se chalti hai, isliye jaanch file ke andar hi jaati hai.
OFFLINE_OWNER_CHECK = """
DO $$ BEGIN
    IF session_user <> 'app_owner' OR current_user <> 'app_owner' THEN
        RAISE EXCEPTION 'migrations after 0012 must run as app_owner';
    END IF;
END $$
"""


def require_safe_superuser_session(connection: Connection) -> None:
    """Superuser ke liye: app_owner ka rakha hua code chalne ka mauka na mile.

    Alembic apni table (alembic_version) padhta aur likhta hai, aur wo table
    app_owner ki hai. Isliye ye jaanch Alembic ke kuch bhi karne se pehle hoti hai.
    """
    if not connection.execute(text(WHO)).one().can_be_superuser:
        return
    if not connection.execute(text(OWNER_HAS_OBJECTS)).scalar_one():
        return  # 0012 se pehle: app_owner ka kuch hai hi nahi
    if connection.execute(text(OWNER_CAN_ACT)).scalar_one():
        raise CommandError(
            "superuser may not run Alembic while app_owner can log in; "
            "use `migrate`, or provision --rollback-owner"
        )
    found = differences(connection)
    if found:
        raise CommandError(
            "database code differs from migration 0012, refusing to run as "
            "superuser:\n" + "\n".join(line[:200] for line in found[:20])
        )


def check_steps(connection: Connection, script: ScriptDirectory, ids: set[str]) -> None:
    bootstrap = _bootstrap_revisions(script)
    who = connection.execute(text(WHO)).one()
    if ids & bootstrap and not who.superuser:
        raise CommandError(
            f"revisions up to {LAST_BOOTSTRAP_REVISION} need `db-bootstrap`"
        )
    if ids - bootstrap and (who.login, who.role) != ("app_owner", "app_owner"):
        raise CommandError(
            f"revisions after {LAST_BOOTSTRAP_REVISION} must run as app_owner, "
            f"not {who.login} (role {who.role})"
        )


def install(context: MigrationContext, script: ScriptDirectory) -> None:
    """Alembic ki step list ko jaanch ke peeche rakhta hai.

    `_migrations_fn` Alembic ka andaruni naam hai (1.20 me dekha). Public hook
    (`on_version_apply`) step chalne ke BAAD aata hai, jo der ho jati hai.
    Naam badle to yahan error aata hai, guard chupchap band nahi hota.
    """
    original: Callable[..., Iterable[Any]] | None = context._migrations_fn
    if original is None:
        raise CommandError("cannot install the migration guard")

    def guarded(heads: Any, ctx: MigrationContext) -> list[Any]:
        steps = list(original(heads, ctx))
        infos = [step.info for step in steps]
        ids = {revision for info in infos for revision in info.up_revision_ids}
        if ctx.as_sql:
            _check_offline(ctx, script, ids, all(info.is_upgrade for info in infos))
        elif ids:
            if ctx.connection is None:
                raise CommandError("cannot check migrations without a connection")
            check_steps(ctx.connection, script, ids)
        return steps

    context._migrations_fn = guarded


def _check_offline(
    context: MigrationContext, script: ScriptDirectory, ids: set[str], up: bool
) -> None:
    if LAST_BOOTSTRAP_REVISION in ids and not up:
        raise CommandError("rolling back 0012 needs provision --rollback-owner")
    if ids - _bootstrap_revisions(script):
        if ids & _bootstrap_revisions(script):
            raise CommandError(
                f"generate SQL up to {LAST_BOOTSTRAP_REVISION} and after it separately"
            )
        context.impl.static_output(OFFLINE_OWNER_CHECK.strip() + ";")


def _bootstrap_revisions(script: ScriptDirectory) -> set[str]:
    return {
        item.revision
        for item in script.iterate_revisions(LAST_BOOTSTRAP_REVISION, "base")
    }
