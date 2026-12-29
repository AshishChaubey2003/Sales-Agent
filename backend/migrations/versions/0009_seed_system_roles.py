"""seed the owner, admin and agent system roles

Revision ID: 0009
Revises: 0008
"""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

# Owner ne 2026-12-29 ko approve kiya. Members.manage sirf owner ke paas, warna
# admin khud ko owner bana sakta. Badalna ho to nayi migration likho.
ROLES = {
    "owner": (
        "tenant.read",
        "leads.read",
        "tenant_settings.read",
        "tenant_settings.update",
        "members.read",
        "members.manage",
    ),
    "admin": (
        "tenant.read",
        "leads.read",
        "tenant_settings.read",
        "tenant_settings.update",
        "members.read",
    ),
    "agent": ("tenant.read", "leads.read"),
}


def _array(codes: tuple[str, ...]) -> str:
    return "ARRAY[" + ", ".join(f"'{code}'" for code in sorted(codes)) + "]"


def upgrade() -> None:
    for role, codes in ROLES.items():
        op.execute(
            f"INSERT INTO roles (tenant_id, name) VALUES (NULL, '{role}') "
            "ON CONFLICT DO NOTHING"
        )
        op.execute(
            "INSERT INTO role_permissions (role_id, permission_id) "
            "SELECT r.id, p.id FROM roles r, permissions p "
            f"WHERE r.tenant_id IS NULL AND r.name = '{role}' "
            f"AND p.code = ANY({_array(codes)}) ON CONFLICT DO NOTHING"
        )
        # Role pehle se zyada haq ke saath ho, ya koi code gayab ho, to ruk jao.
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


def downgrade() -> None:
    # Koi membership role use kar rahi ho to foreign key ise rok deti hai, aur
    # kuch nahi badalta. role_permissions ki rows CASCADE se jaati hain.
    names = ", ".join(f"'{role}'" for role in ROLES)
    op.execute(f"DELETE FROM roles WHERE tenant_id IS NULL AND name IN ({names})")
