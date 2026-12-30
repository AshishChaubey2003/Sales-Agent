"""Tool registry on a real Postgres: tenant boundary (forced RLS), statement timeout.

INTEGRATION_DB=1 chahiye; sandbox/CI database par chalta hai, owner ki par kabhi nahi.
READ tool asli runtime role (app_runtime) se chalta hai, jaise API me.
"""

import os
from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

from app.brain.stages import Stage
from app.brain.state import TurnState
from app.brain.tools import (
    ToolCall,
    ToolContext,
    ToolErrorKind,
    ToolKind,
    ToolRegistry,
    ToolSpec,
)
from app.config import BootstrapSettings, Settings
from app.database.session import build_database_url, build_runtime_database_url

pytestmark = pytest.mark.skipif(
    os.environ.get("INTEGRATION_DB") != "1",
    reason="needs a real Postgres (set INTEGRATION_DB=1)",
)

SLUGS = "('p5c-a', 'p5c-b')"
PERMS = frozenset({"business.read", "leads.capture", "sales_brain.chat"})


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid")
    other_tenant: UUID | None = None
    sleep: float = 0


class Names(BaseModel):
    names: list[str]
    tenant_setting: str | None


def _wipe(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.exec_driver_sql("SET LOCAL session_replication_role = replica")
        scope = f"tenant_id IN (SELECT id FROM tenants WHERE slug IN {SLUGS})"
        conn.exec_driver_sql(f"DELETE FROM products WHERE {scope}")  # noqa: S608
        conn.exec_driver_sql(f"DELETE FROM tenants WHERE slug IN {SLUGS}")  # noqa: S608


@pytest.fixture(scope="module")
def superuser() -> Iterator[Engine]:
    engine = create_engine(build_database_url(BootstrapSettings(_env_file=None)))  # pyright: ignore[reportCallIssue]
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def runtime() -> Iterator[Engine]:
    # pool_size=1: wahi connection har call me wapas aata hai; leak dikh jata.
    engine = create_engine(
        build_runtime_database_url(Settings(_env_file=None)),  # pyright: ignore[reportCallIssue]
        pool_size=1,
        max_overflow=0,
    )
    yield engine
    engine.dispose()


@pytest.fixture
def tenants(superuser: Engine) -> Iterator[dict[str, UUID]]:
    _wipe(superuser)
    with superuser.begin() as conn:
        rows = conn.execute(
            text(
                "INSERT INTO tenants (slug, name) "
                "VALUES ('p5c-a', 'A'), ('p5c-b', 'B') "
                "RETURNING slug, id"
            )
        ).all()
        ids = {slug.split("-")[1]: tid for slug, tid in rows}
        for key, tid in ids.items():
            for n in (1, 2):
                conn.execute(
                    text(
                        "INSERT INTO products (tenant_id, sku, name) "
                        "VALUES (:t, :s, :n)"
                    ),
                    {"t": tid, "s": f"{key}{n}", "n": f"item-{key}{n}"},
                )
    yield ids
    _wipe(superuser)


def list_products(ctx: ToolContext, args: Query) -> Names:
    assert ctx.session is not None
    if args.sleep:
        ctx.session.execute(text("SELECT pg_sleep(:s)"), {"s": args.sleep})
    scope = (
        args.other_tenant
    )  # LLM/handler kisi aur tenant ko maange to bhi RLS rokti hai
    rows = ctx.session.execute(
        text(
            "SELECT name FROM products "
            "WHERE CAST(:t AS uuid) IS NULL OR tenant_id = :t ORDER BY name"
        ),
        {"t": scope},
    ).scalars()
    setting = ctx.session.execute(
        text("SELECT current_setting('app.tenant_id', true)")
    ).scalar()
    return Names(names=list(rows), tenant_setting=setting)


def registry(runtime: Engine, timeout: float = 5.0) -> ToolRegistry:
    spec = ToolSpec(
        name="search_catalog",
        description="fake db read",
        input_model=Query,
        output_model=Names,
        handler=list_products,
        permission="business.read",
        kind=ToolKind.READ,
        timeout_seconds=timeout,
    )
    return ToolRegistry([spec], session_factory=lambda: Session(runtime))


def state(tenant: UUID) -> TurnState:
    return TurnState(
        tenant_id=tenant,
        conversation_id=uuid4(),
        user_id=uuid4(),
        stage=Stage.DISCOVERY,
        permissions=PERMS,
    )


def test_each_tenant_sees_only_its_own_rows(
    runtime: Engine, tenants: dict[str, UUID]
) -> None:
    reg = registry(runtime)
    for key, other in (("a", "b"), ("b", "a")):
        _, result = reg.run(state(tenants[key]), ToolCall("search_catalog", {}))
        assert result.ok and result.data is not None
        assert result.data["names"] == [f"item-{key}1", f"item-{key}2"]
        assert result.data["tenant_setting"] == str(tenants[key])
        # doosre tenant ka id maangne par bhi uski rows nahi aati
        _, asked = reg.run(
            state(tenants[key]),
            ToolCall("search_catalog", {"other_tenant": str(tenants[other])}),
        )
        assert asked.ok and asked.data is not None and asked.data["names"] == []
    reg.close()


def test_tenant_setting_does_not_outlive_the_tool_call(
    runtime: Engine, tenants: dict[str, UUID]
) -> None:
    reg = registry(runtime)
    reg.run(state(tenants["a"]), ToolCall("search_catalog", {}))
    with (
        Session(runtime) as session,
        session.begin(),
    ):  # wahi (ekmaatr) pooled connection
        assert session.execute(
            text("SELECT current_setting('app.tenant_id', true)")
        ).scalar() in (None, "")
        assert (
            session.execute(text("SELECT count(*) FROM products")).scalar() == 0
        )  # tenant nahi = kuch nahi
    reg.close()


def test_slow_query_is_cancelled_by_statement_timeout(
    runtime: Engine, tenants: dict[str, UUID]
) -> None:
    reg = registry(runtime, timeout=0.5)
    s = state(tenants["a"])
    s, result = reg.run(s, ToolCall("search_catalog", {"sleep": 3}))
    assert result.error is ToolErrorKind.TIMEOUT
    # connection saaf wapas aaya: agli call theek chalti hai, apna hi tenant dikhta
    _, again = reg.run(s, ToolCall("search_catalog", {}))
    assert (
        again.ok
        and again.data is not None
        and again.data["names"] == ["item-a1", "item-a2"]
    )
    reg.close()


def test_failed_handler_leaves_connection_clean(
    runtime: Engine, tenants: dict[str, UUID]
) -> None:
    def broken(ctx: ToolContext, args: Query) -> Names:
        assert ctx.session is not None
        ctx.session.execute(text("SELECT 1/0"))
        raise AssertionError("unreachable")

    spec = ToolSpec(
        name="search_catalog",
        description="x",
        input_model=Query,
        output_model=Names,
        handler=broken,
        permission="business.read",
        kind=ToolKind.READ,
    )
    reg = ToolRegistry([spec], session_factory=lambda: Session(runtime))
    s, result = reg.run(state(tenants["a"]), ToolCall("search_catalog", {}))
    assert result.error is ToolErrorKind.UNAVAILABLE and "zero" not in (
        result.message or ""
    )
    reg2 = registry(runtime)
    _, ok = reg2.run(s, ToolCall("search_catalog", {}))
    assert ok.ok
    reg.close()
    reg2.close()
