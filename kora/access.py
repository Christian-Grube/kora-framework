"""Identity and admission.

Who is asking comes from the front end: a verified OIDC token (Entra ID, SAP Identity, Okta, Keycloak)
or, in dev mode, a configured dev user. Directory groups are mapped to KORA roles; roles bundle skills.
The orchestrator and the workers never decide access; admission happens here, before a job is queued.
"""
from __future__ import annotations
from dataclasses import dataclass, field
import jwt


class AccessDenied(Exception):
    pass


@dataclass
class Identity:
    user: str
    groups: list = field(default_factory=list)
    roles: list = field(default_factory=list)       # KORA roles after mapping
    scope: dict = field(default_factory=dict)       # data scope for gateways, e.g. {"region": "west"}
    approver: bool = False


class Access:
    def __init__(self, cfg):
        self.cfg = cfg
        self.mode = (cfg.auth or {}).get("mode", "dev")
        self._jwks = None

    # --- mapping -------------------------------------------------------------------
    def roles_for_groups(self, groups: list[str]) -> list[str]:
        roles = []
        for g in groups:
            for r in self.cfg.mapping.get(g, []):
                if r not in roles:
                    roles.append(r)
        return roles

    def skills_for_roles(self, roles: list[str]) -> set[str]:
        out = set()
        for r in roles:
            out |= set((self.cfg.roles.get(r) or {}).get("skills", []))
        return out

    def identity(self, user: str, groups: list[str], claims: dict | None = None) -> Identity:
        roles = self.roles_for_groups(groups)
        scope, approver = {}, False
        for r in roles:
            spec = self.cfg.roles.get(r) or {}
            approver = approver or bool(spec.get("approver"))
            for k, v in (spec.get("scope") or {}).items():
                scope[k] = (claims or {}).get(k, v) if v == "from-directory" else v
        return Identity(user=user, groups=groups, roles=roles, scope=scope, approver=approver)

    def scheduler_identity(self) -> Identity:
        s = self.cfg.scheduler_identity or {}
        ident = Identity(user=s.get("user", "kora-scheduler"), groups=[], roles=list(s.get("roles", [])))
        return ident

    # --- authentication ------------------------------------------------------------
    def authenticate(self, authorization: str | None, dev_user: str | None) -> Identity:
        if self.mode == "dev":
            name = dev_user or (authorization or "").removeprefix("Dev ").strip()
            if not name or name not in self.cfg.dev_users:
                raise AccessDenied("dev mode: send header X-KORA-User with one of " + ", ".join(self.cfg.dev_users))
            return self.identity(name, list(self.cfg.dev_users[name].get("groups", [])), self.cfg.dev_users[name])
        if self.mode == "oidc":
            if not authorization or not authorization.startswith("Bearer "):
                raise AccessDenied("missing bearer token")
            claims = self._verify(authorization[7:])
            a = self.cfg.auth
            user = claims.get(a.get("user_claim", "preferred_username")) or claims.get("upn") or claims.get("sub")
            groups = claims.get(a.get("groups_claim", "groups")) or []
            if isinstance(groups, str):
                groups = [groups]
            return self.identity(str(user), list(groups), claims)
        raise AccessDenied(f"unknown auth mode {self.mode!r}")

    def _verify(self, token: str) -> dict:
        a = self.cfg.auth
        if self._jwks is None:
            self._jwks = jwt.PyJWKClient(a["jwks_url"])
        key = self._jwks.get_signing_key_from_jwt(token)
        try:
            return jwt.decode(token, key.key, algorithms=["RS256", "ES256"], audience=a["audience"], issuer=a["issuer"])
        except jwt.PyJWTError as e:
            raise AccessDenied(f"invalid token: {e}")

    # --- admission -----------------------------------------------------------------
    def admit(self, ident: Identity, skill: str) -> None:
        if skill not in self.skills_for_roles(ident.roles):
            needed = [r for r, spec in self.cfg.roles.items() if skill in (spec or {}).get("skills", [])]
            raise AccessDenied(f"{ident.user} may not use {skill}" + (f" (needs role: {', '.join(needed)})" if needed else ""))
