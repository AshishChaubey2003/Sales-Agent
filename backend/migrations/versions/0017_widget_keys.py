"""P8 widget keys: per-tenant public key and allowed origins for the website widget

Ek tenant ki ek public key (secret nahi: website ke HTML me jati hai) aur origins ki
allow-list. Widget ye key aur tenant id dekar chhota visitor token leta hai (API me
signed, 30 min). Lookup hamesha tenant context ke andar hota hai (tenant id request me
aata hai), isliye cross-tenant padhne wala koi role ya policy nahi banti.

Naya permission nahi: key ka prabandh `tenant_settings.update` se hota hai (owner,
admin), jo pehle se hai. 0016 ko chhua nahi gaya.

Revision ID: 0017
Revises: 0016
"""

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

TENANT_MATCH = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"

CREATE_TABLE = """
CREATE TABLE widget_keys (
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
    public_key text NOT NULL,
    allowed_origins text[] NOT NULL DEFAULT '{}',
    enabled boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT widget_keys_pkey PRIMARY KEY (id),
    CONSTRAINT widget_keys_tenant_id_id_key UNIQUE (tenant_id, id),
    CONSTRAINT widget_keys_tenant_key UNIQUE (tenant_id),
    CONSTRAINT widget_keys_public_key_check CHECK (char_length(public_key) >= 32),
    CONSTRAINT widget_keys_origins_check CHECK (cardinality(allowed_origins) <= 20)
)
"""

GRANTS = (
    "GRANT SELECT, INSERT ON widget_keys TO app_runtime",
    "GRANT UPDATE (public_key, allowed_origins, enabled, updated_at) "
    "ON widget_keys TO app_runtime",
)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(CREATE_TABLE)
    op.execute("ALTER TABLE widget_keys ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE widget_keys FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON widget_keys "
        f"USING ({TENANT_MATCH}) WITH CHECK ({TENANT_MATCH})"
    )
    for statement in GRANTS:
        op.execute(statement)


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("DROP TABLE widget_keys")
