"""P3-1 PR A: migration 0015 ki tables, RLS, constraints aur haq, asli Postgres par."""

import os
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError
from sqlalchemy.orm import Session

from app.config import BootstrapSettings, OwnerSettings, Settings
from app.database.session import (
    build_database_url,
    build_owner_database_url,
    build_runtime_database_url,
)
from app.database.tenant_context import set_tenant

pytestmark = pytest.mark.skipif(
    os.environ.get("INTEGRATION_DB") != "1",
    reason="needs a real Postgres (set INTEGRATION_DB=1)",
)

TABLES = (
    "business_profiles",
    "products",
    "services",
    "product_prices",
    "business_hours",
)
CLEANUP = "DELETE FROM tenants WHERE slug IN ('biz-a', 'biz-b')"


@pytest.fixture(scope="module")
def superuser() -> Iterator[Engine]:
    settings = BootstrapSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    engine = create_engine(build_database_url(settings))
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def runtime() -> Iterator[Engine]:
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    engine = create_engine(build_runtime_database_url(settings))
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def owner() -> Iterator[Engine]:
    settings = OwnerSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    engine = create_engine(build_owner_database_url(settings))
    yield engine
    engine.dispose()


@pytest.fixture
def tenants(superuser: Engine) -> Iterator[dict[str, UUID]]:
    with superuser.begin() as conn:
        conn.execute(text(CLEANUP))
        rows = conn.execute(
            text(
                "INSERT INTO tenants (slug, name) VALUES ('biz-a', 'A'), "
                "('biz-b', 'B') RETURNING slug, id"
            )
        ).all()
    yield {slug.split("-")[1]: tenant_id for slug, tenant_id in rows}
    with superuser.begin() as conn:
        conn.execute(text(CLEANUP))


def session_for(engine: Engine, tenant: UUID) -> Session:
    session = Session(engine)
    set_tenant(session, tenant)
    return session


def add_product(session: Session, tenant: UUID, sku: str = "SKU-1") -> UUID:
    return session.execute(
        text(
            "INSERT INTO products (tenant_id, sku, name) VALUES (:t, :sku, 'Thing') "
            "RETURNING id"
        ),
        {"t": tenant, "sku": sku},
    ).scalar_one()


def add_price(session: Session, tenant: UUID, product: UUID, **fields: Any) -> UUID:
    values = {
        "t": tenant,
        "p": product,
        "amount": "9.99",
        "currency": "EUR",
        "price_type": "list",
        "valid_from": "2026-01-01T00:00:00Z",
        "valid_to": None,
        **fields,
    }
    return session.execute(
        text(
            "INSERT INTO product_prices (tenant_id, product_id, amount, currency, "
            "price_type, valid_from, valid_to) VALUES (:t, :p, :amount, :currency, "
            ":price_type, :valid_from, :valid_to) RETURNING id"
        ),
        values,
    ).scalar_one()


# --- RLS ---


def test_every_business_table_has_forced_rls_and_the_isolation_policy(
    superuser: Engine,
) -> None:
    query = text(
        "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, "
        "(SELECT array_agg(p.polname ORDER BY p.polname) FROM pg_policy p "
        "WHERE p.polrelid = c.oid) FROM pg_class c WHERE c.relname = ANY(:tables)"
    )
    with superuser.connect() as conn:
        rows = conn.execute(query, {"tables": list(TABLES)}).all()
    assert sorted(tuple(r) for r in rows) == sorted(
        (name, True, True, ["tenant_isolation"]) for name in TABLES
    )


def test_every_table_with_tenant_id_is_isolated(superuser: Engine) -> None:
    """Design item 18.12: tenant_id wali har table par forced RLS aur ek policy."""
    query = text(
        "SELECT c.relname FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid "
        "WHERE c.relkind = 'r' AND c.relnamespace = 'public'::regnamespace "
        "AND a.attname = 'tenant_id' AND NOT a.attisdropped "
        "AND NOT (c.relrowsecurity AND c.relforcerowsecurity "
        "AND EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid))"
    )
    with superuser.connect() as conn:
        assert conn.execute(query).scalars().all() == []


@pytest.mark.parametrize("table", TABLES)
def test_tenant_a_cannot_see_or_touch_tenant_b(
    runtime: Engine, tenants: dict[str, UUID], table: str
) -> None:
    with session_for(runtime, tenants["b"]) as session:
        seed(session, table, tenants["b"])
        session.commit()
    with session_for(runtime, tenants["a"]) as session:
        assert session.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0
        # UPDATE kisi row tak pahunchta hi nahi.
        assert (
            session.connection()
            .execute(text(f"UPDATE {table} SET updated_at = now()"))
            .rowcount
            == 0
        )
        # Doosre tenant ke naam se INSERT: WITH CHECK rokta hai.
        with pytest.raises(ProgrammingError, match="row-level security"):
            seed(session, table, tenants["b"])
    with session_for(runtime, tenants["b"]) as session:
        assert session.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 1


def seed(session: Session, table: str, tenant: UUID) -> None:
    if table == "business_profiles":
        session.execute(
            text(
                "INSERT INTO business_profiles (tenant_id, display_name, timezone, "
                "currency) VALUES (:t, 'Shop', 'Europe/Dublin', 'EUR')"
            ),
            {"t": tenant},
        )
    elif table == "products":
        add_product(session, tenant)
    elif table == "services":
        session.execute(
            text("INSERT INTO services (tenant_id, name) VALUES (:t, 'Haircut')"),
            {"t": tenant},
        )
    elif table == "product_prices":
        add_price(session, tenant, add_product(session, tenant, "SKU-P"))
    else:
        session.execute(
            text(
                "INSERT INTO business_hours (tenant_id, day_of_week, opens_at, "
                "closes_at) VALUES (:t, 0, '09:00', '17:00')"
            ),
            {"t": tenant},
        )


def test_no_tenant_context_means_no_rows(
    runtime: Engine, tenants: dict[str, UUID]
) -> None:
    with session_for(runtime, tenants["a"]) as session:
        add_product(session, tenants["a"])
        session.commit()
    with Session(runtime) as session:
        assert session.execute(text("SELECT count(*) FROM products")).scalar_one() == 0
        with pytest.raises(ProgrammingError, match="row-level security"):
            add_product(session, tenants["a"], "SKU-2")


def test_a_price_cannot_point_at_another_tenants_product(
    runtime: Engine, tenants: dict[str, UUID]
) -> None:
    with session_for(runtime, tenants["b"]) as session:
        product_b = add_product(session, tenants["b"])
        session.commit()
    # Composite FK (tenant_id, product_id): row RLS se nahi dikhti, FK fail.
    with (
        session_for(runtime, tenants["a"]) as session,
        pytest.raises(IntegrityError, match="product_prices_product_fk"),
    ):
        add_price(session, tenants["a"], product_b)


def test_owner_role_is_also_isolated(owner: Engine, tenants: dict[str, UUID]) -> None:
    """Forced RLS: table ka owner bhi bina tenant ke kuch nahi dekhta."""
    with session_for(owner, tenants["a"]) as session:
        add_product(session, tenants["a"])
        session.commit()
    with Session(owner) as session:
        assert session.execute(text("SELECT count(*) FROM products")).scalar_one() == 0


# --- constraints ---


def test_duplicate_sku_and_service_name_are_rejected(
    runtime: Engine, tenants: dict[str, UUID]
) -> None:
    with session_for(runtime, tenants["a"]) as session:
        add_product(session, tenants["a"], "DUP")
        session.commit()
    with (
        session_for(runtime, tenants["a"]) as session,
        pytest.raises(IntegrityError, match="products_tenant_id_sku_key"),
    ):
        add_product(session, tenants["a"], "DUP")
    # Doosra tenant wahi SKU rakh sakta hai.
    with session_for(runtime, tenants["b"]) as session:
        add_product(session, tenants["b"], "DUP")
        session.commit()
    with session_for(runtime, tenants["a"]) as session:
        seed(session, "services", tenants["a"])
        session.commit()
    with (
        session_for(runtime, tenants["a"]) as session,
        pytest.raises(IntegrityError, match="services_tenant_id_name_key"),
    ):
        seed(session, "services", tenants["a"])


def test_overlapping_prices_are_rejected_and_adjacent_ones_allowed(
    runtime: Engine, tenants: dict[str, UUID]
) -> None:
    with session_for(runtime, tenants["a"]) as session:
        product = add_product(session, tenants["a"])
        add_price(session, tenants["a"], product, valid_to="2026-02-01T00:00:00Z")
        session.commit()
    with (
        session_for(runtime, tenants["a"]) as session,
        pytest.raises(IntegrityError, match="product_prices_no_overlap"),
    ):
        add_price(session, tenants["a"], product, valid_from="2026-01-15T00:00:00Z")
    with session_for(runtime, tenants["a"]) as session:
        # [) range: agla daam theek wahin se shuru ho sakta hai jahan pichhla khatam.
        add_price(session, tenants["a"], product, valid_from="2026-02-01T00:00:00Z")
        # Discount list ke saath chal sakta hai; alag currency bhi alag item nahi
        # hai, isliye wo bhi overlap hai.
        add_price(
            session,
            tenants["a"],
            product,
            price_type="discount",
            valid_from="2026-02-01T00:00:00Z",
        )
        session.commit()
    with (
        session_for(runtime, tenants["a"]) as session,
        pytest.raises(IntegrityError, match="product_prices_no_overlap"),
    ):
        add_price(session, tenants["a"], product, currency="USD")


def test_price_history_is_read_only(runtime: Engine, tenants: dict[str, UUID]) -> None:
    with session_for(runtime, tenants["a"]) as session:
        price = add_price(session, tenants["a"], add_product(session, tenants["a"]))
        session.commit()
    with (
        session_for(runtime, tenants["a"]) as session,
        pytest.raises(ProgrammingError, match="permission denied"),
    ):
        session.execute(
            text("UPDATE product_prices SET amount = 1 WHERE id = :id"),
            {"id": price},
        )
    with session_for(runtime, tenants["a"]) as session:
        session.execute(
            text("UPDATE product_prices SET valid_to = now() WHERE id = :id"),
            {"id": price},
        )
        session.commit()


@pytest.mark.parametrize(
    ("statement", "constraint"),
    [
        (
            "INSERT INTO business_profiles (tenant_id, display_name, timezone, "
            "currency) "
            "VALUES (:t, 'Shop', 'Mars/Olympus', 'EUR')",
            "not a known time zone",
        ),
        (
            "INSERT INTO business_profiles (tenant_id, display_name, timezone, "
            "currency) "
            "VALUES (:t, 'Shop', 'Europe/Dublin', 'eur')",
            "business_profiles_currency_check",
        ),
        (
            "INSERT INTO business_profiles (tenant_id, display_name, timezone, "
            "currency) "
            "VALUES (:t, '', 'Europe/Dublin', 'EUR')",
            "business_profiles_display_name_check",
        ),
        (
            "INSERT INTO products (tenant_id, sku, name, stock_quantity) "
            "VALUES (:t, 'S', 'N', -1)",
            "products_stock_quantity_check",
        ),
        (
            "INSERT INTO products (tenant_id, sku, name, status) "
            "VALUES (:t, 'S', 'N', 'x')",
            "products_status_check",
        ),
        (
            "INSERT INTO services (tenant_id, name, duration_minutes) "
            "VALUES (:t, 'N', 0)",
            "services_duration_check",
        ),
        (
            "INSERT INTO business_hours (tenant_id, day_of_week, opens_at, closes_at) "
            "VALUES (:t, 7, '09:00', '17:00')",
            "business_hours_day_check",
        ),
        (
            "INSERT INTO business_hours (tenant_id, day_of_week, opens_at, closes_at) "
            "VALUES (:t, 1, '17:00', '09:00')",
            "business_hours_times_check",
        ),
        (
            "INSERT INTO business_hours (tenant_id, day_of_week, is_closed, opens_at) "
            "VALUES (:t, 1, true, '09:00')",
            "business_hours_times_check",
        ),
        (
            "INSERT INTO business_hours (tenant_id, day_of_week) VALUES (:t, 1)",
            "business_hours_times_check",
        ),
    ],
)
def test_bad_values_are_rejected(
    runtime: Engine, tenants: dict[str, UUID], statement: str, constraint: str
) -> None:
    with (
        session_for(runtime, tenants["a"]) as session,
        pytest.raises(DBAPIError, match=constraint),
    ):
        session.execute(text(statement), {"t": tenants["a"]})


@pytest.mark.parametrize(
    ("fields", "constraint"),
    [
        ({"amount": "-1"}, "product_prices_amount_check"),
        ({"currency": "EURO"}, "product_prices_currency_check"),
        ({"price_type": "sale"}, "product_prices_type_check"),
        (
            {"valid_from": "2026-02-01T00:00:00Z", "valid_to": "2026-01-01T00:00:00Z"},
            "product_prices_validity_check",
        ),
    ],
)
def test_bad_prices_are_rejected(
    runtime: Engine, tenants: dict[str, UUID], fields: dict[str, str], constraint: str
) -> None:
    with session_for(runtime, tenants["a"]) as session:
        product = add_product(session, tenants["a"])
        with pytest.raises(IntegrityError, match=constraint):
            add_price(session, tenants["a"], product, **fields)


def test_price_needs_exactly_one_item(
    runtime: Engine, tenants: dict[str, UUID]
) -> None:
    with (
        session_for(runtime, tenants["a"]) as session,
        pytest.raises(IntegrityError, match="product_prices_one_item_check"),
    ):
        session.execute(
            text(
                "INSERT INTO product_prices (tenant_id, amount, currency) "
                "VALUES (:t, 1, 'EUR')"
            ),
            {"t": tenants["a"]},
        )


def test_amount_keeps_two_decimals(runtime: Engine, tenants: dict[str, UUID]) -> None:
    with session_for(runtime, tenants["a"]) as session:
        price = add_price(
            session, tenants["a"], add_product(session, tenants["a"]), amount="10.005"
        )
        stored = session.execute(
            text("SELECT amount::text FROM product_prices WHERE id = :id"),
            {"id": price},
        ).scalar_one()
    assert stored == "10.01"  # numeric(12,2): round, kabhi float nahi


def test_timezone_is_checked_on_update_too(
    runtime: Engine, tenants: dict[str, UUID]
) -> None:
    with session_for(runtime, tenants["a"]) as session:
        seed(session, "business_profiles", tenants["a"])
        session.commit()
    with (
        session_for(runtime, tenants["a"]) as session,
        pytest.raises(DBAPIError, match="not a known time zone"),
    ):
        session.execute(text("UPDATE business_profiles SET timezone = 'UTC+25'"))
    with session_for(runtime, tenants["a"]) as session:
        session.execute(text("UPDATE business_profiles SET timezone = 'Asia/Kolkata'"))
        session.commit()


# --- haq ---


@pytest.mark.parametrize("role", ["app_platform", "app_maintenance"])
def test_other_roles_have_no_business_rights(superuser: Engine, role: str) -> None:
    query = text(
        "SELECT count(*) FROM information_schema.role_table_grants "
        "WHERE grantee = :role AND table_name = ANY(:tables)"
    )
    columns = text(
        "SELECT count(*) FROM information_schema.column_privileges "
        "WHERE grantee = :role AND table_name = ANY(:tables)"
    )
    with superuser.connect() as conn:
        params = {"role": role, "tables": list(TABLES)}
        assert conn.execute(query, params).scalar_one() == 0
        assert conn.execute(columns, params).scalar_one() == 0


@pytest.mark.parametrize("table", TABLES)
def test_runtime_cannot_delete_or_truncate(
    runtime: Engine, tenants: dict[str, UUID], table: str
) -> None:
    with (
        session_for(runtime, tenants["a"]) as session,
        pytest.raises(ProgrammingError, match="permission denied"),
    ):
        session.execute(text(f"DELETE FROM {table}"))
    with (
        session_for(runtime, tenants["a"]) as session,
        pytest.raises(ProgrammingError, match="permission denied"),
    ):
        session.execute(text(f"TRUNCATE {table}"))


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE products SET tenant_id = tenant_id",
        "UPDATE products SET id = id",
        "UPDATE products SET created_at = now()",
        "UPDATE product_prices SET currency = 'USD'",
        "UPDATE product_prices SET valid_from = now()",
        "UPDATE product_prices SET product_id = product_id",
        "UPDATE business_hours SET day_of_week = 1",
    ],
)
def test_runtime_cannot_rewrite_identity_or_history_columns(
    runtime: Engine, tenants: dict[str, UUID], statement: str
) -> None:
    with (
        session_for(runtime, tenants["a"]) as session,
        pytest.raises(ProgrammingError, match="permission denied"),
    ):
        session.execute(text(statement))


def test_business_tables_belong_to_app_owner(superuser: Engine) -> None:
    query = text(
        "SELECT c.relname, pg_get_userbyid(c.relowner) FROM pg_class c "
        "WHERE c.relname = ANY(:tables) UNION ALL "
        "SELECT p.proname, pg_get_userbyid(p.proowner) FROM pg_proc p "
        "WHERE p.proname = 'check_business_timezone'"
    )
    with superuser.connect() as conn:
        rows = conn.execute(query, {"tables": list(TABLES)}).all()
    assert len(rows) == 6 and {owner for _, owner in rows} == {"app_owner"}


def test_app_owner_cannot_install_extensions(owner: Engine) -> None:
    """Fingerprint superuser ke extensions chhodta hai; app_owner bana nahi sakta."""
    with (
        Session(owner) as session,
        pytest.raises(ProgrammingError, match="permission denied"),
    ):
        session.execute(text("CREATE EXTENSION IF NOT EXISTS pgcrypto"))
    with (
        Session(owner) as session,
        pytest.raises(ProgrammingError, match="must be owner"),
    ):
        session.execute(text("DROP EXTENSION btree_gist"))


def test_system_roles_have_the_approved_business_permissions(superuser: Engine) -> None:
    query = text(
        "SELECT r.name, array_agg(p.code ORDER BY p.code) FROM roles r "
        "JOIN role_permissions rp ON rp.role_id = r.id "
        "JOIN permissions p ON p.id = rp.permission_id "
        "WHERE r.tenant_id IS NULL "
        "AND (p.code LIKE 'business%' OR p.code = 'catalog.manage') "
        "GROUP BY r.name ORDER BY r.name"
    )
    manage = [
        "business.read",
        "business_hours.manage",
        "business_profile.manage",
        "catalog.manage",
    ]
    with superuser.connect() as conn:
        assert [tuple(r) for r in conn.execute(query)] == [
            ("admin", manage),
            ("agent", ["business.read"]),
            ("owner", manage),
        ]
