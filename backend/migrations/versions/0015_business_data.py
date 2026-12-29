"""business data: profile, products, services, prices, hours (P3-1, PR A)

Design: DATABASE_DESIGN.md section 4 (ERD 2) aur section 30. Owner ke faisle
2026-12-29: prices ka overlap database rokta hai (btree_gist + EXCLUDE), profile
me currency zaroori aur bina default, contact plain text, hours ek row per
weekday, variants baad me, ek item ke prices alag-alag currency me ho sakte hain.

app_owner se chalti hai. Extension db-bootstrap banata hai; yahan sirf check.

Revision ID: 0015
Revises: 0014
"""

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

TENANT_MATCH = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"
TABLES = (
    "business_profiles",
    "products",
    "services",
    "product_prices",
    "business_hours",
)
# Naye codes aur system roles ki poori list (0007 + 0009 + ye). 0009 ki tarah:
# role ke paas isse alag kuch ho to ruk jao, chupchaap mat badlo.
NEW_PERMISSIONS = (
    "business.read",
    "catalog.manage",
    "business_hours.manage",
    "business_profile.manage",
)
ROLES = {
    "owner": (
        "tenant.read",
        "leads.read",
        "tenant_settings.read",
        "tenant_settings.update",
        "members.read",
        "members.manage",
        *NEW_PERMISSIONS,
    ),
    "admin": (
        "tenant.read",
        "leads.read",
        "tenant_settings.read",
        "tenant_settings.update",
        "members.read",
        *NEW_PERMISSIONS,
    ),
    "agent": ("tenant.read", "leads.read", "business.read"),
}
# roles aur role_permissions par forced RLS hai aur system roles ka tenant_id
# NULL: app_owner unhe tabhi dekh sakta hai jab FORCE thodi der hata ho.
FORCED_FOR_SEED = ("roles", "role_permissions")

CHECK_EXTENSION = """
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'btree_gist') THEN
        RAISE EXCEPTION 'extension btree_gist is missing: run db-bootstrap first '
            '(docker compose --profile bootstrap run --rm db-bootstrap), then migrate';
    END IF;
END $$
"""

# Timezone IANA list se (pg_timezone_names). API bhi zoneinfo se check karti hai;
# ye database ki apni jaanch hai, kisi bhi raaste se galat zone na aaye.
TIMEZONE_CHECK = """
CREATE FUNCTION check_business_timezone() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_timezone_names WHERE name = NEW.timezone) THEN
        RAISE EXCEPTION 'business_profiles.timezone is not a known time zone'
            USING ERRCODE = 'check_violation',
                  CONSTRAINT = 'business_profiles_timezone_check';
    END IF;
    RETURN NEW;
END
$$
"""

CREATE_TABLES = (
    """
CREATE TABLE business_profiles (
    tenant_id uuid PRIMARY KEY REFERENCES tenants (id) ON DELETE CASCADE,
    display_name text NOT NULL,
    description text,
    timezone text NOT NULL,
    currency text NOT NULL,
    contact_email text,
    contact_phone text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT business_profiles_display_name_check
        CHECK (length(display_name) BETWEEN 1 AND 200),
    CONSTRAINT business_profiles_currency_check CHECK (currency ~ '^[A-Z]{3}$')
)
""",
    """
CREATE TABLE products (
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    sku text NOT NULL,
    name text NOT NULL,
    description text,
    availability_status text NOT NULL DEFAULT 'in_stock',
    stock_quantity integer,
    availability_updated_at timestamptz,
    status text NOT NULL DEFAULT 'draft',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT products_pkey PRIMARY KEY (id),
    CONSTRAINT products_tenant_id_id_key UNIQUE (tenant_id, id),
    CONSTRAINT products_tenant_id_sku_key UNIQUE (tenant_id, sku),
    CONSTRAINT products_sku_check CHECK (length(sku) BETWEEN 1 AND 64),
    CONSTRAINT products_name_check CHECK (length(name) BETWEEN 1 AND 200),
    CONSTRAINT products_availability_check CHECK (availability_status IN
        ('in_stock', 'limited', 'out_of_stock', 'discontinued')),
    CONSTRAINT products_stock_quantity_check CHECK (stock_quantity >= 0),
    CONSTRAINT products_status_check CHECK (status IN ('draft', 'active', 'archived'))
)
""",
    """
CREATE TABLE services (
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    name text NOT NULL,
    description text,
    duration_minutes integer,
    requires_booking boolean NOT NULL DEFAULT false,
    status text NOT NULL DEFAULT 'draft',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT services_pkey PRIMARY KEY (id),
    CONSTRAINT services_tenant_id_id_key UNIQUE (tenant_id, id),
    CONSTRAINT services_tenant_id_name_key UNIQUE (tenant_id, name),
    CONSTRAINT services_name_check CHECK (length(name) BETWEEN 1 AND 200),
    CONSTRAINT services_duration_check CHECK (duration_minutes > 0),
    CONSTRAINT services_status_check CHECK (status IN ('draft', 'active', 'archived'))
)
""",
    # Ek row = ek item ka ek daam ek samay ke liye. Daam kabhi badalta nahi:
    # nayi row banti hai, purani valid_to se band hoti hai (history bachti hai).
    """
CREATE TABLE product_prices (
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    product_id uuid,
    service_id uuid,
    amount numeric(12, 2) NOT NULL,
    currency text NOT NULL,
    price_type text NOT NULL DEFAULT 'list',
    valid_from timestamptz NOT NULL DEFAULT now(),
    valid_to timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT product_prices_pkey PRIMARY KEY (id),
    CONSTRAINT product_prices_tenant_id_id_key UNIQUE (tenant_id, id),
    CONSTRAINT product_prices_product_fk FOREIGN KEY (tenant_id, product_id)
        REFERENCES products (tenant_id, id) ON DELETE RESTRICT,
    CONSTRAINT product_prices_service_fk FOREIGN KEY (tenant_id, service_id)
        REFERENCES services (tenant_id, id) ON DELETE RESTRICT,
    CONSTRAINT product_prices_one_item_check
        CHECK (num_nonnulls(product_id, service_id) = 1),
    CONSTRAINT product_prices_amount_check CHECK (amount >= 0),
    CONSTRAINT product_prices_currency_check CHECK (currency ~ '^[A-Z]{3}$'),
    CONSTRAINT product_prices_type_check CHECK (price_type IN ('list', 'discount')),
    CONSTRAINT product_prices_validity_check
        CHECK (valid_to IS NULL OR valid_to > valid_from),
    CONSTRAINT product_prices_no_overlap EXCLUDE USING gist (
        tenant_id WITH =,
        coalesce(product_id, service_id) WITH =,
        price_type WITH =,
        tstzrange(valid_from, valid_to, '[)') WITH &&
    )
)
""",
    # 0 = Monday ... 6 = Sunday (ISO). Band din par samay nahi; khule din par dono.
    """
CREATE TABLE business_hours (
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    day_of_week smallint NOT NULL,
    opens_at time,
    closes_at time,
    is_closed boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT business_hours_pkey PRIMARY KEY (id),
    CONSTRAINT business_hours_tenant_id_id_key UNIQUE (tenant_id, id),
    CONSTRAINT business_hours_tenant_id_day_key UNIQUE (tenant_id, day_of_week),
    CONSTRAINT business_hours_day_check CHECK (day_of_week BETWEEN 0 AND 6),
    CONSTRAINT business_hours_times_check CHECK (
        (is_closed AND opens_at IS NULL AND closes_at IS NULL)
        OR (NOT is_closed AND opens_at IS NOT NULL AND closes_at IS NOT NULL
            AND closes_at > opens_at)
    )
)
""",
)

INDEXES = (
    "CREATE INDEX products_tenant_status_idx ON products (tenant_id, status)",
    "CREATE INDEX services_tenant_status_idx ON services (tenant_id, status)",
    "CREATE INDEX product_prices_product_idx ON product_prices "
    "(tenant_id, product_id, valid_from)",
    "CREATE INDEX product_prices_service_idx ON product_prices "
    "(tenant_id, service_id, valid_from)",
)

# Sirf app_runtime, sirf utna. id, tenant_id, created_at kabhi UPDATE nahi;
# prices me amount/currency/type/valid_from bhi nahi (history). DELETE kisi ko nahi.
GRANTS = (
    "GRANT SELECT, INSERT ON business_profiles, products, services, product_prices, "
    "business_hours TO app_runtime",
    "GRANT UPDATE (display_name, description, timezone, currency, contact_email, "
    "contact_phone, updated_at) ON business_profiles TO app_runtime",
    "GRANT UPDATE (sku, name, description, availability_status, stock_quantity, "
    "availability_updated_at, status, updated_at) ON products TO app_runtime",
    "GRANT UPDATE (name, description, duration_minutes, requires_booking, status, "
    "updated_at) ON services TO app_runtime",
    "GRANT UPDATE (valid_to, updated_at) ON product_prices TO app_runtime",
    "GRANT UPDATE (opens_at, closes_at, is_closed, updated_at) ON business_hours "
    "TO app_runtime",
)


def _array(codes: tuple[str, ...]) -> str:
    return "ARRAY[" + ", ".join(f"'{code}'" for code in sorted(codes)) + "]"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(CHECK_EXTENSION)
    for statement in CREATE_TABLES:
        op.execute(statement)
    for statement in INDEXES:
        op.execute(statement)
    op.execute(TIMEZONE_CHECK)
    op.execute(
        "CREATE TRIGGER business_profiles_timezone BEFORE INSERT OR UPDATE OF timezone "
        "ON business_profiles FOR EACH ROW EXECUTE FUNCTION check_business_timezone()"
    )
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            f"USING ({TENANT_MATCH}) WITH CHECK ({TENANT_MATCH})"
        )
    for statement in GRANTS:
        op.execute(statement)
    _seed_permissions()


def _seed_permissions() -> None:
    for table in FORCED_FOR_SEED:
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    for code in NEW_PERMISSIONS:
        op.execute(
            f"INSERT INTO permissions (code) VALUES ('{code}') ON CONFLICT DO NOTHING"
        )
    for role, codes in ROLES.items():
        op.execute(
            "INSERT INTO role_permissions (role_id, permission_id) "
            "SELECT r.id, p.id FROM roles r, permissions p "
            f"WHERE r.tenant_id IS NULL AND r.name = '{role}' "
            f"AND p.code = ANY({_array(codes)}) ON CONFLICT DO NOTHING"
        )
        op.execute(
            f"""
DO $$
BEGIN
    IF (SELECT array_agg(p.code ORDER BY p.code COLLATE "C")
        FROM roles r
        JOIN role_permissions rp ON rp.role_id = r.id
        JOIN permissions p ON p.id = rp.permission_id
        WHERE r.tenant_id IS NULL AND r.name = '{role}')
       IS DISTINCT FROM {_array(codes)}
    THEN
        RAISE EXCEPTION 'system role {role} does not match the approved permissions';
    END IF;
END $$
"""
        )
    for table in FORCED_FOR_SEED:
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    # Tables ke saath unki rows jaati hain: ye business data mitata hai. Isliye
    # sirf backup ke baad. Tenant roles jo naye codes rakhte hon, wo bhi khona
    # band kar dete hain (role_permissions ki rows CASCADE se nahi jaati, codes
    # hatane se pehle unhe hatana padta hai).
    op.execute("SET LOCAL lock_timeout = '5s'")
    for table in FORCED_FOR_SEED:
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "DELETE FROM role_permissions WHERE permission_id IN "
        f"(SELECT id FROM permissions WHERE code = ANY({_array(NEW_PERMISSIONS)}))"
    )
    op.execute(f"DELETE FROM permissions WHERE code = ANY({_array(NEW_PERMISSIONS)})")
    for table in FORCED_FOR_SEED:
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute("DROP TABLE product_prices")
    op.execute("DROP TABLE business_hours")
    op.execute("DROP TABLE products")
    op.execute("DROP TABLE services")
    op.execute("DROP TABLE business_profiles")
    op.execute("DROP FUNCTION check_business_timezone()")
