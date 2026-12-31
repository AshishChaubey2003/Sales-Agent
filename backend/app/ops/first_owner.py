"""Pehli company (tenant) aur uska pehla owner.

    python -m app.ops.first_owner --slug demo --name "Demo Shop" --email me@example.com

Members API abhi nahi hai, isliye pehla owner yahin se banta hai. Kadam:

1. Tenant: wahi `POST /tenants` jo platform admin use karta hai
   (settings aur audit saath).
2. Keycloak user: password yahan type hota hai (dikhta nahi), MFA zaroori ho jata hai.
3. PostgreSQL me `users` aur `memberships` row, `db-bootstrap` wale login ke saath.
   app_owner se nahi ho sakta: RLS use system roles (jaise `owner`) nahi dikhati, aur
   wo policy badalna alag migration hai. Ye login RLS ke upar hai, isliye har query me
   tenant saaf likha hai. API ko ye login kabhi nahi milta.

Dobara chalana safe hai: jo pehle se hai use badla nahi jata. Password ya token kabhi
print nahi hota, aur command line par nahi maanga jata (shell history me reh jata).
"""

from __future__ import annotations

import argparse
import getpass
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from uuid import UUID

import httpx
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import Engine, create_engine, pool, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.config import BootstrapSettings
from app.database.audit import record_audit_event
from app.database.session import build_database_url
from app.database.tenant_context import set_tenant
from app.ops.keycloak_admin import KeycloakAdmin, KeycloakAdminSettings, OpsError

MIN_PASSWORD = 12  # realm ki passwordPolicy jitna
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


class FirstOwnerSettings(BaseSettings):
    api_internal_url: str = "http://api:8000"
    platform_admin_token: SecretStr = Field(min_length=32)
    keycloak_issuer: str

    model_config = SettingsConfigDict(extra="ignore")


@dataclass(frozen=True)
class Tenant:
    id: UUID
    slug: str
    created: bool


def ensure_tenant(
    settings: FirstOwnerSettings, http: httpx.Client, slug: str, name: str
) -> Tenant:
    headers = {"X-Admin-Token": settings.platform_admin_token.get_secret_value()}
    base = settings.api_internal_url.rstrip("/")
    try:
        found = http.get(f"{base}/tenants/{slug}", headers=headers)
        created = found.status_code == 404
        if created:
            found = http.post(
                f"{base}/tenants", headers=headers, json={"slug": slug, "name": name}
            )
    except httpx.HTTPError:
        raise OpsError("the API cannot be reached. Is it running?") from None
    if found.status_code not in (200, 201):
        raise OpsError(f"the API refused the tenant (HTTP {found.status_code})")
    body = found.json()
    if body["status"] != "active":
        raise OpsError(f"tenant {slug} is {body['status']}, not active")
    return Tenant(id=UUID(body["id"]), slug=slug, created=created)


def other_owner_exists(
    session: Session, tenant_id: UUID, issuer: str, subject: str | None
) -> bool:
    """Kya is tenant ka koi aur active owner hai?"""
    return bool(
        session.execute(
            text(
                "SELECT EXISTS (SELECT 1 FROM memberships m "
                "JOIN roles r ON r.id = m.role_id JOIN users u ON u.id = m.user_id "
                "WHERE m.tenant_id = :tenant AND m.status = 'active' "
                "AND r.tenant_id IS NULL AND r.name = 'owner' "
                "AND NOT (u.issuer = :issuer AND u.subject = COALESCE(:subject, '')))"
            ),
            {"tenant": tenant_id, "issuer": issuer, "subject": subject},
        ).scalar_one()
    )


def grant_owner(session: Session, tenant_id: UUID, issuer: str, subject: str) -> bool:
    """`owner` membership. True = nayi bani, False = pehle se thi. Commit bhi yahin."""
    set_tenant(session, tenant_id)
    session.execute(
        text(
            "INSERT INTO users (issuer, subject) VALUES (:issuer, :subject) "
            "ON CONFLICT (issuer, subject) DO NOTHING"
        ),
        {"issuer": issuer, "subject": subject},
    )
    user_id = session.execute(
        text("SELECT id FROM users WHERE issuer = :issuer AND subject = :subject"),
        {"issuer": issuer, "subject": subject},
    ).scalar_one()
    existing = session.execute(
        text(
            "SELECT r.name, m.status FROM memberships m "
            "JOIN roles r ON r.id = m.role_id "
            "WHERE m.tenant_id = :tenant AND m.user_id = :user"
        ),
        {"tenant": tenant_id, "user": user_id},
    ).one_or_none()
    if existing is not None:
        session.rollback()
        if (existing.name, existing.status) != ("owner", "active"):
            # Kisi ne jaan boojh kar badla hoga; chupchap wapas owner nahi banate.
            raise OpsError(
                f"this user is already '{existing.name}' ({existing.status}) in this "
                "tenant; nothing was changed"
            )
        return False
    added = session.execute(
        text(
            "INSERT INTO memberships (tenant_id, user_id, role_id, status) "
            "SELECT :tenant, :user, id, 'active' FROM roles "
            "WHERE tenant_id IS NULL AND name = 'owner' RETURNING id"
        ),
        {"tenant": tenant_id, "user": user_id},
    ).all()
    if len(added) != 1:
        # INSERT ... SELECT zero rows par bhi "safal" hota hai; use safalta mat maano.
        session.rollback()
        raise OpsError("the owner role was not found; no access was granted")
    record_audit_event(
        session,
        tenant_id=tenant_id,
        actor_type="system",
        action="membership.first_owner",
        resource_type="membership",
        resource_id=str(user_id),
        detail={"role": "owner"},
    )
    session.commit()
    return True


def ask_password(prompt: Callable[[str], str] = getpass.getpass) -> str:
    first = prompt("New password for the owner (at least 12 characters, not shown): ")
    if prompt("Same password again: ") != first:
        raise OpsError("the two passwords are different")
    return first


def run(
    args: argparse.Namespace,
    settings: FirstOwnerSettings,
    http: httpx.Client,
    keycloak: KeycloakAdmin,
    engine: Engine,
    get_password: Callable[[], str],
) -> list[str]:
    email = args.email.strip().lower()
    if EMAIL.fullmatch(email) is None:
        raise OpsError("this is not an email address")
    issuer = settings.keycloak_issuer.rstrip("/")
    subject = keycloak.find_user(email)
    tenant = ensure_tenant(settings, http, args.slug, args.name)
    lines = [f"tenant {tenant.slug}: {'created' if tenant.created else 'exists'}"]
    with Session(engine) as session:
        blocked = other_owner_exists(session, tenant.id, issuer, subject)
        session.rollback()
        if blocked and not args.additional_owner:
            raise OpsError(
                "this tenant already has another owner. Add --additional-owner if you "
                "really want one more"
            )
        if subject is None:
            password = get_password()
            if len(password) < MIN_PASSWORD:
                raise OpsError(f"the password needs at least {MIN_PASSWORD} characters")
            subject = keycloak.create_user(email, password)
            lines.append("login user: created")
        else:
            lines.append("login user: exists, password not changed")
        keycloak.require_mfa(subject)
        lines.append("authenticator app (MFA): required")
        granted = grant_owner(session, tenant.id, issuer, subject)
    lines.append(f"owner access: {'granted' if granted else 'already there'}")
    lines.append(f"tenant id (public, for CHAT_TENANT_ID): {tenant.id}")
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="create the first tenant and owner")
    parser.add_argument("--slug", required=True, help="short name, for example demo")
    parser.add_argument("--name", required=True, help="company name shown to people")
    parser.add_argument("--email", required=True, help="the owner's login email")
    parser.add_argument(
        "--additional-owner",
        action="store_true",
        help="allow this although the tenant already has another owner",
    )
    parser.add_argument(
        "--password-stdin",
        action="store_true",
        help="read the password from standard input (automated tests)",
    )
    args = parser.parse_args(argv)
    get_password = (
        (lambda: sys.stdin.readline().rstrip("\n"))
        if args.password_stdin
        else ask_password
    )
    engine: Engine | None = None
    try:
        settings = FirstOwnerSettings()  # pyright: ignore[reportCallIssue]
        keycloak = KeycloakAdmin(
            KeycloakAdminSettings()  # pyright: ignore[reportCallIssue]
        )
        engine = create_engine(
            build_database_url(
                BootstrapSettings()  # pyright: ignore[reportCallIssue]
            ),
            poolclass=pool.NullPool,
        )
        with httpx.Client(timeout=30, trust_env=False) as http:
            lines = run(args, settings, http, keycloak, engine, get_password)
    except OpsError as error:
        print(f"stopped: {error}", file=sys.stderr)
        return 1
    except OperationalError:
        print(
            "stopped: cannot log in to PostgreSQL. Run scripts/prod/deploy.sh first",
            file=sys.stderr,
        )
        return 1
    finally:
        if engine is not None:
            engine.dispose()
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
