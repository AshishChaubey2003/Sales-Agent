"""Keycloak admin REST ka chhota client, sirf one-off jobs ke liye.

API ise use nahi karti. Docker ke andar wale address par chalta hai; public proxy
`/kc/admin` aur master realm ko rokta hai. Error message me kabhi password, token ya
response body nahi hoti.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

REALM = "sales-agent"


class OpsError(Exception):
    """Rukne ki wajah, operator ke padhne layak. Isme koi secret nahi hota."""


class KeycloakAdminSettings(BaseSettings):
    keycloak_internal_url: str = "http://keycloak:8080/kc"
    keycloak_admin_user: str = "admin"
    keycloak_admin_password: SecretStr = Field(min_length=1)

    model_config = SettingsConfigDict(extra="ignore")


class KeycloakAdmin:
    def __init__(
        self, settings: KeycloakAdminSettings, client: httpx.Client | None = None
    ) -> None:
        self._base = settings.keycloak_internal_url.rstrip("/")
        self._settings = settings
        self._http = client or httpx.Client(timeout=30, trust_env=False)
        self._token: str | None = None

    def _login(self) -> str:
        password = self._settings.keycloak_admin_password.get_secret_value()
        try:
            response = self._http.post(
                f"{self._base}/realms/master/protocol/openid-connect/token",
                data={
                    "grant_type": "password",
                    "client_id": "admin-cli",
                    "username": self._settings.keycloak_admin_user,
                    "password": password,
                },
            )
        except httpx.HTTPError:
            raise OpsError("Keycloak cannot be reached. Is it running?") from None
        if response.status_code != 200:
            raise OpsError(
                f"Keycloak refused the admin login (HTTP {response.status_code})"
            )
        return str(response.json()["access_token"])

    def _call(
        self, method: str, path: str, *, ok: tuple[int, ...], **kwargs: Any
    ) -> httpx.Response:
        # Admin token chhoti umar ka hota hai; one-off job me ek hi login kaafi hai.
        self._token = self._token or self._login()
        try:
            response = self._http.request(
                method,
                f"{self._base}/admin/realms/{REALM}{path}",
                headers={"Authorization": f"Bearer {self._token}"},
                **kwargs,
            )
        except httpx.HTTPError:
            raise OpsError("Keycloak stopped answering") from None
        if response.status_code not in ok:
            hint = " (is the password at least 12 characters?)"
            raise OpsError(
                f"Keycloak refused {method} {path.split('?')[0]} "
                f"(HTTP {response.status_code})"
                + (hint if response.status_code == 400 else "")
            )
        return response

    def find_user(self, email: str) -> str | None:
        """Email se user ki id (token ka `sub`)."""
        found = self._call(
            "GET", f"/users?exact=true&email={quote(email, safe='')}", ok=(200,)
        ).json()
        ids = [u["id"] for u in found if u.get("email", "").lower() == email.lower()]
        if len(ids) > 1:
            raise OpsError("more than one Keycloak user has this email")
        return str(ids[0]) if ids else None

    def create_user(self, email: str, password: str) -> str:
        """Naya user, password ke saath ek hi request me: ya dono, ya kuch nahi."""
        self._call(
            "POST",
            "/users",
            ok=(201,),
            json={
                "username": email,
                "email": email,
                "emailVerified": True,
                "enabled": True,
                "credentials": [
                    {"type": "password", "value": password, "temporary": False}
                ],
            },
        )
        user_id = self.find_user(email)
        if user_id is None:
            raise OpsError("the new Keycloak user cannot be found")
        return user_id

    def require_mfa(self, user_id: str) -> None:
        """`mfa-required` role: agle login par authenticator app set karna padega."""
        role = self._call("GET", "/roles/mfa-required", ok=(200,)).json()
        self._call(
            "POST",
            f"/users/{quote(user_id, safe='')}/role-mappings/realm",
            ok=(204,),
            json=[{"id": role["id"], "name": role["name"]}],
        )

    def export_realm(self) -> dict[str, Any]:
        """Realm ki settings (users nahi). Keycloak secrets ko khud chhupata hai."""
        return self._call(
            "POST",
            "/partial-export?exportClients=true&exportGroupsAndRoles=true",
            ok=(200,),
        ).json()
