"""Identity and admission.

Who is asking comes from the front end: a verified OIDC token (Entra ID, SAP Identity, Okta, Keycloak),
an API key for systems that can only call a REST API, or, in dev mode, a configured dev user. Directory groups are mapped to KORA roles; roles bundle skills.
The orchestrator and the workers never decide access; admission happens here, before a job is queued.
"""
from __future__ import annotations
from dataclasses import dataclass, field
import hmac, os
import jwt


class AccessDenied(Exception):
    pass


@dataclass
class Identity:
    user: str
    groups: list = field(default_factory=list)
    roles: list = field(default_factory=list)       # KORA roles after mapping
    scope: dict = field(default_factory=dict)       # data scope for gateways, e.g. {"region": "west"}
    approver: bool = False                          # may decide drafts ...
    approves: list | None = None                    # ... of these skills only; None: of every skill
    admin: bool = False                             # may see and steer the scheduler, queue and audit
    monitor: bool = False                           # may see the load of everyone (no names, no text); admins too
    library: str | None = None                      # skill library: view, manage (pause) or edit (propose, release)
    connections: bool = False                       # may dock systems, enter their secrets and set the models (1.13)
    via: str | None = None                          # API key name, if the request came with one
    assertion: str | None = field(default=None, repr=False, compare=False)   # the person's sign-in token (OIDC),
    # kept only for gateways that sign in as the person (principal propagation); never logged or stored in clear


LIBRARY = ("view", "manage", "edit", "owner")       # each includes the ones before it; owner also releases what the review flags


class Access:
    companies: dict = {}                                # skill -> companies that may use it (1.34), set by the runtime

    def __init__(self, cfg):
        self.cfg = cfg
        self.mode = (cfg.auth or {}).get("mode", "dev")
        self.accounts = None                        # auth.mode local: the people KORA keeps itself (accounts.py)
        self._jwks = None
        self.paused: dict[str, str] = {}            # skill -> who paused it (skill library); kept current by the runtime

    def grant(self, ident: Identity, roles: list[str]) -> Identity:
        """What these roles allow besides skills: deciding drafts, seeing the load, running KORA, the skill library."""
        for r in roles:
            spec = self.cfg.roles.get(r) or {}
            a = spec.get("approver")
            if a is True:
                ident.approver, ident.approves = True, None
            elif isinstance(a, list) and a and not (ident.approver and ident.approves is None):
                ident.approver, ident.approves = True, sorted(set(ident.approves or []) | {str(x) for x in a})
            ident.admin = ident.admin or bool(spec.get("admin"))
            ident.monitor = ident.monitor or bool(spec.get("monitor")) or bool(spec.get("admin"))
            ident.connections = ident.connections or spec.get("connections") == "manage"
            lib = spec.get("skill_library")
            if lib in LIBRARY and (ident.library is None or LIBRARY.index(lib) > LIBRARY.index(ident.library)):
                ident.library = lib
        if ident.admin and ident.library is None:   # who runs KORA sees what the skills are, and changes none of them
            ident.library = "view"
        return ident

    @staticmethod
    def may_decide(ident: Identity, skill: str | None) -> bool:
        return ident.approver and (ident.approves is None or (skill is not None and skill in ident.approves))

    @staticmethod
    def library(ident: Identity, need: str) -> bool:
        return ident.library is not None and LIBRARY.index(ident.library) >= LIBRARY.index(need)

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
        scope = {}
        for r in roles:
            spec = self.cfg.roles.get(r) or {}
            for k, v in (spec.get("scope") or {}).items():
                if v == "from-directory":
                    if (claims or {}).get(k) in (None, "", []):
                        raise AccessDenied(f"role {r} takes {k!r} from the directory, but the sign-in of {user} has no "
                                           f"{k!r} attribute. Ask the directory team to set it.")
                    v = claims[k]
                scope[k] = v
        return self.grant(Identity(user=user, groups=groups, roles=roles, scope=scope), roles)

    def person_now(self, user: str) -> Identity | None:
        """The roles a person has now, where KORA can know them without a sign-in: dev users and people listed
        under users:. None with OIDC alone, where roles come from the token and there is none at this moment."""
        if self.accounts is not None:               # local accounts: roles as they are now; no account, no roles
            ident = self.accounts.person(user)
            if ident is not None:
                return ident
        technical = {k.get("user") or k.get("name") for k in self.cfg.api_keys} | {self.scheduler_identity().user}
        if self.accounts is not None and user not in technical:    # people come from the accounts alone: an entry under
            raise AccessDenied(f"the account {user} does not exist any more or is disabled")    # users: never revives one
        spec = (self.cfg.dev_users.get(user) if self.mode == "dev" else None) or (self.cfg.users or {}).get(user)
        if spec is None:
            return None
        return self.identity(user, list(spec.get("groups", [])), spec)

    def scheduler_identity(self) -> Identity:
        s = self.cfg.scheduler_identity or {}
        ident = Identity(user=s.get("user", "kora-scheduler"), groups=[], roles=list(s.get("roles", [])),
                         scope=dict(s.get("scope") or {}))          # 1.34: e.g. {company: north}
        return ident

    # --- authentication ------------------------------------------------------------
    def authenticate(self, authorization: str | None, dev_user: str | None,
                     api_key: str | None = None, on_behalf_of: str | None = None) -> Identity:
        key = api_key or ((authorization or "")[7:].strip() if (authorization or "").startswith("Bearer ") else None)
        if key:
            match = self._api_key(key)
            if match:
                return self._identity_for_key(match, on_behalf_of)
            if self.accounts is not None:           # a personal token of a local account
                ident = self.accounts.token_identity(key)
                if ident is not None:
                    return ident
            if api_key:
                raise AccessDenied("unknown API key")
        if self.mode == "local":
            if key:
                raise AccessDenied("invalid token")
            raise AccessDenied("missing sign-in: sign in at the dashboard, or send a personal token as bearer")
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
            if not user or not isinstance(user, str):       # never an identity called "None"
                raise AccessDenied("the token names no user (claim "
                                   f"{a.get('user_claim', 'preferred_username')!r}, upn or sub)")
            groups = claims.get(a.get("groups_claim", "groups")) or []
            if isinstance(groups, str):
                groups = [groups]
            if not isinstance(groups, list) or not all(isinstance(g, str) for g in groups):
                raise AccessDenied("the groups claim of the token is not a list of names")
            ident = self.identity(str(user), list(groups), claims)
            ident.assertion = authorization[7:]
            return ident
        raise AccessDenied(f"unknown auth mode {self.mode!r}")

    # --- API keys for systems that can only call a REST API ------------------------
    def _api_key(self, presented: str) -> dict | None:
        """Compare in constant time against every configured key. Keys live in environment variables,
        never in kora.yaml."""
        found = None
        for spec in self.cfg.api_keys:
            secret = os.environ.get(spec.get("key_env", ""), "")
            if secret and hmac.compare_digest(secret.encode(), presented.encode()):
                found = spec
        return found

    def _directory(self) -> dict:
        """People KORA knows without a token of their own: `users:` always, `dev_users:` in dev mode only."""
        if self.mode == "dev":
            return {**self.cfg.dev_users, **self.cfg.users}
        return dict(self.cfg.users)

    def _identity_for_key(self, spec: dict, on_behalf_of: str | None) -> Identity:
        """A key either stands for one fixed identity (a technical user with its own roles), or, when
        on_behalf_of is allowed, for a trusted system that names the person it is asking for. The named
        person must be known: listed under `users:` in kora.yaml with groups and directory attributes. KORA then
        applies that person's roles, never more. In auth mode oidc only `users:` counts; `dev_users:` (the demo
        people) are for dev mode only, so leftover demo users cannot be named in production."""
        name = spec.get("name", "api-key")
        if on_behalf_of:
            if not spec.get("on_behalf_of"):
                raise AccessDenied(f"API key {name} may not act on behalf of other users")
            if self.accounts is not None:           # KORA's own users: the roles of that account, never more. No account,
                local = self.accounts.person(on_behalf_of, ready=True)     # a disabled one or one that still has to change
                if local is None:                   # its password or set up its authenticator: nobody acts for it
                    raise AccessDenied(f"unknown user {on_behalf_of!r} (with auth.mode local a person needs an active "
                                       "account that finished its first sign-in; users: in kora.yaml does not count)")
                local.via = name
                return local
            known = self._directory().get(on_behalf_of)
            if known is None:
                raise AccessDenied(f"unknown user {on_behalf_of!r}"
                                   + (" (in auth mode oidc people for on-behalf-of keys are listed under users:, "
                                      "not dev_users:)" if self.mode != "dev" and on_behalf_of in self.cfg.dev_users else ""))
            ident = self.identity(on_behalf_of, list(known.get("groups", [])), known)
        else:
            user = spec.get("user") or name
            known = self._directory().get(user, {})
            groups = list(spec.get("groups") or known.get("groups", []))
            ident = self.identity(user, groups, known)
            ident.roles += [r for r in spec.get("roles", []) if r not in ident.roles]
            if spec.get("roles"):
                self.grant(ident, spec["roles"])
                for r in spec["roles"]:
                    rs = self.cfg.roles.get(r) or {}
                    for k, v in (rs.get("scope") or {}).items():
                        if v == "from-directory":           # a missing scope would mean "no restriction": refuse instead
                            if known.get(k) in (None, "", []):
                                raise AccessDenied(f"role {r} takes {k!r} from the directory, but API key {name} has no "
                                                   f"{k!r}. List {user} under users: with that attribute.")
                            v = known[k]
                        ident.scope[k] = v
        ident.via = name
        return ident

    def _verify(self, token: str) -> dict:
        a = self.cfg.auth
        if self._jwks is None:
            self._jwks = jwt.PyJWKClient(a["jwks_url"])
        try:                                                # also: not a JWT at all, unknown key id, JWKS not reachable
            key = self._jwks.get_signing_key_from_jwt(token)
            return jwt.decode(token, key.key, algorithms=["RS256", "ES256"], audience=a["audience"], issuer=a["issuer"],
                              options={"require": ["exp"]})
        except jwt.PyJWTError as e:
            raise AccessDenied(f"invalid token: {e}")
        except (ValueError, TypeError, KeyError, AttributeError) as e:      # the key endpoint answered something else
            raise AccessDenied(f"the token could not be checked: the key endpoint gave no usable keys ({type(e).__name__})")

    # --- admission -----------------------------------------------------------------
    def admit(self, ident: Identity, skill: str) -> None:
        if skill in self.paused:
            raise AccessDenied(f"the skill {skill} is paused in the skill library; it starts no jobs until it is resumed")
        bound = self.companies.get(skill)              # 1.34: a skill only some companies of the group may use
        if bound and (ident.scope or {}).get("company") not in bound:
            raise AccessDenied(f"{skill} is a skill of {', '.join(bound)} only; {ident.user} works for "
                               + (str((ident.scope or {}).get("company")) if (ident.scope or {}).get("company") else "no company in the sign-in"))
        if skill not in self.skills_for_roles(ident.roles):
            needed = [r for r, spec in self.cfg.roles.items() if skill in (spec or {}).get("skills", [])]
            raise AccessDenied(f"{ident.user} may not use {skill}" + (f" (needs role: {', '.join(needed)})" if needed else ""))
