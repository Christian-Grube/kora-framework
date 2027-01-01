"""Declarative REST/OData gateways: one YAML file per system instead of Python.

    # gateways/erp.yaml
    gateway: erp
    description: Orders and quotes in the ERP
    base_url_env: ERP_URL                 # or base_url: https://...
    auth:                                 # credentials only by name; values come from the environment
      type: oauth2                        # basic | bearer | api_key | oauth2 (client credentials) | none
      token_url: https://login.example.com/oauth/token
      client_id_env: ERP_CLIENT_ID
      client_secret_env: ERP_CLIENT_SECRET
      scope: api://erp/.default
    forward_user: X-On-Behalf-Of          # optional: tell the system whose request it is
    forward_approver: X-Approved-By       # optional: on an approved draft, who approved it
    openapi: erp-openapi.yaml             # optional: the system's OpenAPI description; kora check compares every command with it
    commands:
      orders.open:
        level: read
        description: Open orders of one customer
        params: { customer: { type: string, required: true } }
        method: GET
        path: /orders
        query: { customer: "{customer}", region: "{scope.region}", status: open }
        pick: items                       # part of the JSON answer the worker gets
      quote.create:
        level: draft                      # creates an approval; the POST runs only after a human approves
        summary: "Quote for {customer}: {amount} EUR"
        params: { customer: { type: string, required: true }, amount: { type: number, required: true } }
        method: POST
        path: /quotes
        body: { customer: "{customer}", amount: "{amount}", requested_by: "{user}" }

Placeholders: {param}, {user}, {scope.key}. A value that is only one placeholder keeps its type.
A query parameter whose scope value is missing is left out (no scope means no restriction).

Signing in as the person (principal propagation). With a technical user the system sees KORA; with these
two types it sees the person who asked, and checks that person's rights itself. KORA needs the person's
sign-in token for this (OIDC mode) and keeps it encrypted per request with KORA_ASSERTION_KEY.

    auth:                                 # exchange the person's token for one the system accepts
      type: on_behalf_of
      grant: jwt-bearer                   # jwt-bearer: Microsoft Entra on-behalf-of, SAP XSUAA / Identity
                                          # Authentication; token-exchange: RFC 8693 (Keycloak, Okta ...)
      token_url: https://login.microsoftonline.com/<tenant>/oauth2/v2.0/token
      client_id_env: ERP_CLIENT_ID
      client_secret_env: ERP_CLIENT_SECRET
      scope: api://erp/.default
      params: { requested_token_use: on_behalf_of }   # extra form fields the identity provider expects

    auth:                                 # SAP BTP: destination service, connectivity service, Cloud Connector
      type: btp_destination
      destination: ERP_ONPREM             # name of the destination; its URL is the base URL of the commands
      service: vcap                       # destination service credentials from VCAP_SERVICES,
                                          # or service_env: DEST_CREDENTIALS (the credentials as JSON)
      connectivity: vcap                  # for destinations with ProxyType OnPremise (Cloud Connector),
                                          # or connectivity_env: CONN_CREDENTIALS
      principal_propagation: true         # pass the person's token (default); false: the destination's own
                                          # authentication only, e.g. a technical user or a CPI client
      user_token: { ... }                 # optional: exchange the person's token first (same fields as
                                          # on_behalf_of), e.g. when people sign in with another identity provider

The destination decides how the system is reached: Basic or OAuth (the destination service returns the
headers), PrincipalPropagation through the Cloud Connector, or an integration flow in SAP Integration
Suite behind its own destination. KORA's gateway still decides which commands a skill may run and at which
level; the BTP services only carry the call and the identity.
"""
from __future__ import annotations
import base64, hashlib, json, os, re, threading, time
from urllib.parse import quote
from pathlib import Path
from typing import Any
import httpx, yaml

from .gateway import Gateway, current_assertion

_PH = re.compile(r"\{([a-zA-Z0-9_.]+)\}")
_MISSING = object()


def _lookup(name: str, vals: dict) -> Any:
    cur: Any = vals
    for part in name.split("."):
        if not isinstance(cur, dict) or part not in cur or cur[part] is None:
            return _MISSING
        cur = cur[part]
    return cur


def render(tpl: Any, vals: dict) -> Any:
    if isinstance(tpl, dict):
        out = {}
        for k, v in tpl.items():
            r = render(v, vals)
            if r is not _MISSING:
                out[k] = r
        return out
    if isinstance(tpl, list):
        return [x for x in (render(v, vals) for v in tpl) if x is not _MISSING]
    if not isinstance(tpl, str):
        return tpl
    whole = _PH.fullmatch(tpl)
    if whole:
        return _lookup(whole.group(1), vals)
    missing = False
    def sub(m):
        nonlocal missing
        v = _lookup(m.group(1), vals)
        if v is _MISSING:
            missing = True
            return ""
        return str(v)
    s = _PH.sub(sub, tpl)
    return _MISSING if missing else s


def render_path(tpl: str, vals: dict) -> Any:
    """Like render, for the path of a URL: every inserted value is percent-encoded (also / ? # %), so a value
    the model supplies stays inside its own path segment. '.' and '..' are refused: they would move up the path."""
    if not isinstance(tpl, str):
        raise ValueError("path must be a string")
    missing = False
    def sub(m):
        nonlocal missing
        v = _lookup(m.group(1), vals)
        if v is _MISSING:
            missing = True
            return ""
        if isinstance(v, (dict, list)):
            raise ValueError(f"path value {m.group(1)} must be a single value")
        s = str(v)
        if s in (".", "..") or not s:
            raise ValueError(f"path value {m.group(1)} is not allowed: {s!r}")
        return quote(s, safe="")
    s = _PH.sub(sub, tpl)
    return _MISSING if missing else s


def _env(name: str | None) -> str:
    if not name:
        raise KeyError("credential name missing in connector config")
    v = os.environ.get(name)
    if v is None:
        raise KeyError(f"secret {name} not configured")
    return v


# KORA's own secret store, set by systems.Systems in the process that runs the gateways:
# SECRETS(system, name, to) -> the value for a call to the address `to`, or None if it is not there.
SECRETS = None


def pick(data: Any, path: str | None) -> Any:
    if not path:
        return data
    for part in path.split("."):
        if isinstance(data, list) and part.isdigit():
            data = data[int(part)]
        elif isinstance(data, dict):
            data = data.get(part)
        else:
            return None
    return data


class NoSignIn(PermissionError):
    pass


def _service_credentials(spec_value: str | None, env_name: str | None, label: str) -> dict:
    """Credentials of a bound SAP BTP service: from VCAP_SERVICES (spec value 'vcap') or a JSON environment variable."""
    if env_name:
        return json.loads(_env(env_name))
    if spec_value == "vcap":
        services = json.loads(os.environ.get("VCAP_SERVICES") or "{}")
        for entry in services.get(label, []):
            return entry.get("credentials") or {}
        raise KeyError(f"no {label} service bound (VCAP_SERVICES)")
    raise KeyError(f"{label} service credentials not configured")


class _TokenCache:
    """Tokens per key until shortly before they expire. Keys for person tokens are hashes, never the token."""
    def __init__(self, size: int = 500):
        self.size, self.items, self.lock = size, {}, threading.Lock()

    def get(self, key):
        with self.lock:
            v = self.items.get(key)
            return v[0] if v and v[1] > time.time() + 30 else None

    def put(self, key, value: str, expires_in: float):
        with self.lock:
            if len(self.items) >= self.size:
                for k in sorted(self.items, key=lambda k: self.items[k][1])[: self.size // 5]:
                    del self.items[k]
            self.items[key] = (value, time.time() + float(expires_in or 300))


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Unusable(ValueError):
    """A request that cannot be built. The text is KORA's own and never quotes a value."""
    kora = True


class RestConnector:
    managed = False                     # True for a system docked in the dashboard (set by systems.Systems)

    def __init__(self, spec: dict, client: httpx.Client | None = None):
        self.spec = spec
        self.auth = spec.get("auth") or {"type": "none"}
        self.client = client
        self._token: tuple[str, float] | None = None
        self._lock = threading.Lock()
        self._tokens = _TokenCache()

    @property
    def base_url(self) -> str:
        return (self.spec.get("base_url") or _env(self.spec.get("base_url_env"))).rstrip("/")

    def _targets(self) -> list[str]:
        """The addresses calls of this system go to. A token bought with a client secret is sent there."""
        from .systems import targets
        return targets(self.spec, env=not self.managed)

    def _secret(self, name: str | None, to: str | None, need=None) -> str:
        """A credential by name, for a call to the address `to`. A system from a file takes it from the environment
        (the company's secret management) and, when it is not there, from KORA's secret store. A system docked in
        the dashboard takes it from the store only: a name typed into a web page must never read the environment
        of this process, where other credentials live."""
        if not name:
            raise KeyError("credential name missing in connector config")
        if not self.managed and os.environ.get(name) is not None:
            return os.environ[name]
        if SECRETS is not None:
            v = SECRETS(self.spec.get("gateway"), name, to or "", need)
            if v is not None:
                return v
        raise KeyError(f"secret {name} not configured")

    def guard(self, url: str) -> None:
        """Before a call of a system docked in the dashboard goes out: the address must not lead to the metadata
        service of a cloud platform or a similar address."""
        if self.managed:
            from .secretstore import resolves_badly
            bad = resolves_badly(url)
            if bad:
                raise PermissionError(f"{self.spec.get('gateway')}: {bad}")

    def _http(self, proxy: str | None = None) -> httpx.Client:
        if self.client:
            return self.client
        if self.managed and not proxy:              # connect to the address that was checked, not to a second lookup
            from .secretstore import pinned_client
            return pinned_client(float(self.spec.get("timeout", 30)))
        return httpx.Client(timeout=float(self.spec.get("timeout", 30)), proxy=proxy)

    # ---------------------------------------------------------------- signing in as the person
    def _person(self) -> str:
        token = current_assertion()
        if not token:
            raise NoSignIn(f"{self.spec['gateway']} signs in as the person, but there is no sign-in of a person for this "
                           "call (scheduled job, API key, dev mode, sign-in expired, KORA_ASSERTION_KEY not set, or the "
                           "approver did not sign in through the identity provider)")
        return token

    def _exchange(self, a: dict, token: str) -> str:
        """Exchange the person's token at the identity provider (jwt-bearer or RFC 8693 token exchange)."""
        key = ("x", a.get("token_url"), a.get("scope"), a.get("audience"), _h(token))
        hit = self._tokens.get(key)
        if hit:
            return hit
        grant = a.get("grant", "jwt-bearer")
        self.guard(a["token_url"])
        data = {"client_id": self._secret(a.get("client_id_env"), a.get("token_url"), self._targets()),
                "client_secret": self._secret(a.get("client_secret_env"), a.get("token_url"), self._targets())}
        if grant == "jwt-bearer":
            data.update(grant_type="urn:ietf:params:oauth:grant-type:jwt-bearer", assertion=token)
        elif grant == "token-exchange":
            data.update(grant_type="urn:ietf:params:oauth:grant-type:token-exchange", subject_token=token,
                        subject_token_type=a.get("subject_token_type", "urn:ietf:params:oauth:token-type:access_token"))
        else:
            raise ValueError(f"unknown grant {grant}")
        for k in ("scope", "audience", "resource"):
            if a.get(k):
                data[k] = a[k]
        data.update({k: str(v) for k, v in (a.get("params") or {}).items()})
        r = self._http().post(a["token_url"], data=data)
        if r.status_code >= 400:
            raise RuntimeError(f"{self.spec['gateway']}: token exchange refused ({r.status_code})")
        d = r.json()
        self._tokens.put(key, d["access_token"], d.get("expires_in", 300))
        return d["access_token"]

    def _client_token(self, creds: dict, url_key: str = "url") -> str:
        """Client-credentials token of a bound BTP service (destination, connectivity)."""
        base = (creds.get("token_service_url") or creds.get(url_key) or "").rstrip("/")
        key = ("c", base, creds.get("clientid"))
        hit = self._tokens.get(key)
        if hit:
            return hit
        r = self._http().post(base + "/oauth/token", data={"grant_type": "client_credentials",
                                                           "client_id": creds["clientid"], "client_secret": creds["clientsecret"]})
        if r.status_code >= 400:
            raise RuntimeError(f"{self.spec['gateway']}: BTP service token refused ({r.status_code})")
        d = r.json()
        self._tokens.put(key, d["access_token"], d.get("expires_in", 300))
        return d["access_token"]

    def _destination(self, h: dict) -> tuple[str, str | None, dict]:
        """Look up the destination for this call. Returns base URL, proxy and query additions; fills headers."""
        a = self.auth
        propagate = a.get("principal_propagation", True)
        person = self._person() if propagate else None
        if person and a.get("user_token"):
            person = self._exchange(a["user_token"], person)
        creds = _service_credentials(a.get("service"), a.get("service_env"), "destination")
        dh = {"Authorization": "Bearer " + self._client_token(creds)}
        if person:
            dh["X-user-token"] = person
        uri = creds.get("uri", "").rstrip("/")
        r = self._http().get(f"{uri}/destination-configuration/v1/destinations/{quote(a['destination'], safe='')}", headers=dh)
        if r.status_code >= 400:
            raise RuntimeError(f"{self.spec['gateway']}: destination {a['destination']} not found or refused ({r.status_code})")
        d = r.json()
        cfg = d.get("destinationConfiguration") or {}
        for t in d.get("authTokens") or []:
            if t.get("error"):
                raise RuntimeError(f"{self.spec['gateway']}: destination {a['destination']}: {str(t['error'])[:200]}")
            hh = t.get("http_header") or {}
            if hh.get("key"):
                h[hh["key"]] = hh["value"]
        proxy, query = None, {}
        if cfg.get("sap-client"):
            query["sap-client"] = cfg["sap-client"]
        if cfg.get("ProxyType") == "OnPremise":                 # through the Cloud Connector
            conn = _service_credentials(a.get("connectivity"), a.get("connectivity_env"), "connectivity")
            port = conn.get("onpremise_proxy_http_port") or conn.get("onpremise_proxy_port")
            proxy = f"http://{conn['onpremise_proxy_host']}:{port}"
            h["Proxy-Authorization"] = "Bearer " + self._client_token(conn)
            if cfg.get("Authentication") == "PrincipalPropagation":
                if not person:
                    raise NoSignIn(f"destination {a['destination']} uses principal propagation, which needs the person's sign-in")
                h["SAP-Connectivity-Authentication"] = "Bearer " + person
            if cfg.get("CloudConnectorLocationId"):
                h["SAP-Connectivity-SCC-Location_ID"] = cfg["CloudConnectorLocationId"]
        if not cfg.get("URL"):
            raise RuntimeError(f"{self.spec['gateway']}: destination {a['destination']} has no URL")
        return cfg["URL"].rstrip("/"), proxy, query

    def prepare(self, user: str | None, approver: str | None = None) -> dict:
        """Everything one call needs: headers, basic auth, base URL, proxy and extra query parameters."""
        h, auth, a = {"Accept": "application/json"}, None, self.auth
        base, proxy, query = None, None, {}
        t = a.get("type", "none")
        if t == "on_behalf_of":
            h["Authorization"] = "Bearer " + self._exchange(a, self._person())
        elif t == "btp_destination":
            base, proxy, query = self._destination(h)
        if user and self.spec.get("forward_user"):
            h[self.spec["forward_user"]] = user
        if approver and self.spec.get("forward_approver"):
            h[self.spec["forward_approver"]] = approver
        if t in ("on_behalf_of", "btp_destination"):
            return {"headers": h, "auth": None, "base": base or self.base_url, "proxy": proxy, "query": query}
        h2, auth = self._headers(user, approver, to=self.base_url)
        return {"headers": h2, "auth": auth, "base": self.base_url, "proxy": None, "query": {}}

    def _headers(self, user: str | None, approver: str | None = None, to: str | None = None) -> tuple[dict, Any]:
        """Headers and basic auth for one call to the address `to` (what a secret from the store is checked against)."""
        h, auth, a = {"Accept": "application/json"}, None, self.auth
        t = a.get("type", "none")
        if t == "basic":
            auth = (self._secret(a.get("user_env"), to), self._secret(a.get("password_env"), to))
        elif t == "bearer":
            h["Authorization"] = "Bearer " + self._secret(a.get("token_env"), to)
        elif t == "api_key":
            h[a.get("header", "X-API-Key")] = self._secret(a.get("key_env"), to)
        elif t == "oauth2":
            h["Authorization"] = "Bearer " + self._oauth_token()
        elif t != "none":
            raise ValueError(f"unknown auth type {t}")
        if user and self.spec.get("forward_user"):
            h[self.spec["forward_user"]] = user
        if approver and self.spec.get("forward_approver"):
            h[self.spec["forward_approver"]] = approver
        for k, v in h.items():
            # the HTTP library refuses such a value too, but its error quotes it, and errors are shown and logged
            if any(ord(ch) < 32 or ord(ch) > 126 for ch in str(v)):
                raise Unusable(f"{self.spec.get('gateway')}: the value for the header {k} contains a line break or a character "
                               "that cannot be sent in a header; enter the secret again as one line")
        return h, auth

    def _oauth_token(self) -> str:
        with self._lock:
            if self._token and self._token[1] > time.time() + 30:
                return self._token[0]
            a = self.auth
            self.guard(a["token_url"])
            data = {"grant_type": "client_credentials",
                    "client_id": self._secret(a.get("client_id_env"), a.get("token_url"), self._targets()),
                    "client_secret": self._secret(a.get("client_secret_env"), a.get("token_url"), self._targets())}
            if a.get("scope"):
                data["scope"] = a["scope"]
            r = self._http().post(a["token_url"], data=data)
            if r.status_code >= 400:
                raise RuntimeError(f"{self.spec['gateway']}: OAuth token refused ({r.status_code})")
            d = r.json()
            self._token = (d["access_token"], time.time() + float(d.get("expires_in", 300)))
            return self._token[0]

    def request(self, req: dict, user: str | None, approver: str | None = None) -> Any:
        p = self.prepare(user, approver)
        params = {**(req.get("query") or {}), **p["query"]} or None
        url = p["base"] + req["path"]
        from .secretstore import origin
        if origin(url) != origin(p["base"]):          # a path like "@other.example/x" would move the call, and the
            raise ValueError(f"{self.spec['gateway']}: the path leaves the address of the system")   # credentials with it
        self.guard(url)
        http = self._http(p["proxy"])
        try:
            r = http.request(req.get("method", "GET"), url, params=params,
                             json=req.get("body"), headers=p["headers"], auth=p["auth"])
        finally:
            if http is not self.client:
                http.close()
        if r.status_code >= 400:
            raise RuntimeError(f"{self.spec['gateway']}: {req.get('method', 'GET')} {req['path']} answered {r.status_code}: {r.text[:200]}")
        if not r.content:
            return {"status": r.status_code}
        try:
            return r.json()
        except ValueError:
            return {"status": r.status_code, "text": r.text[:2000]}


def load_connector(path: Path, client: httpx.Client | None = None) -> Gateway | None:
    try:
        spec = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError:
        raise ValueError(f"{path.name}: not valid YAML") from None
    return load_spec(spec, path, client)


def load_spec(spec, path: Path, client: httpx.Client | None = None) -> Gateway | None:
    """Build the gateway a specification describes. path names it in messages (a file, or the name of a system
    kept in the database)."""
    from . import schema
    if not isinstance(spec, dict):
        raise ValueError(f"{path.name}: must be a mapping (gateway: name, ...)")
    if "gateway" not in spec and ("openapi" in spec or "swagger" in spec):
        return None                                   # a system's OpenAPI description lying next to its connector
    if "gateway" not in spec:
        raise ValueError(f"{path.name}: 'gateway' name missing")
    kind = spec.get("type", "rest")
    if kind in ("rest", "mcp", "a2a"):
        schema.known(path.name, spec, {"rest": schema.REST, "mcp": schema.MCP, "a2a": schema.A2A}[kind])
        schema.system_auth(f"{path.name}: auth", spec.get("auth"))
    if kind == "mcp":                                 # an MCP server as gateway (mcp_client.py)
        from .mcp_client import load_mcp
        return _tag(load_mcp(spec, path, client), "mcp", spec)
    if kind == "a2a":                                 # a remote agent as gateway (a2a.py)
        from .a2a import load_a2a
        return _tag(load_a2a(spec, path, client), "a2a", spec)
    if kind == "mailbox":                             # a mailbox over IMAP (mailbox.py, 1.38)
        from .mailbox import load_mailbox
        return _tag(load_mailbox(spec, path), "mailbox", spec)
    if kind != "rest":
        raise ValueError(f"{path.name}: unknown type {kind}")
    conn = RestConnector(spec, client)
    conn.file = path
    gw = Gateway(spec["gateway"], spec.get("description", ""))
    gw.connector = conn
    for name, c in schema.items(f"{path.name}: commands", spec.get("commands"), "commands").items():
        where = f"{path.name}: command {name}"
        c = schema.known(where, c, schema.REST_COMMAND, required=("path",))
        # a GET is a read unless it says otherwise; anything that can change the system has to state its level
        schema.level(where, c, explicit=str(c.get("method", "GET")).upper() not in ("GET", "HEAD"))
        _register(gw, conn, name, c)
    return _tag(gw, "rest", spec)


def _tag(gw: Gateway, kind: str, spec: dict) -> Gateway:
    """Remember what kind of system a YAML gateway talks to, for the connections view."""
    gw.kind, gw.spec = kind, spec
    return gw


def _register(gw: Gateway, conn: RestConnector, name: str, c: dict):
    level = c.get("level", "read")
    params = c.get("params") or {}

    def build(ctx, kw) -> dict:
        vals = {**kw, "user": ctx.user, "scope": ctx.scope or {}}
        return {"method": c.get("method", "GET").upper(), "path": render_path(c["path"], vals),
                "query": render(c.get("query") or {}, vals), "body": render(c["body"], vals) if "body" in c else None}

    def fn(ctx, **kw):
        missing = [p for p, s in params.items() if isinstance(s, dict) and s.get("required") and p not in kw]
        if missing:
            raise ValueError(f"missing parameter: {', '.join(missing)}")
        req = build(ctx, kw)
        if req["path"] is _MISSING:
            raise ValueError("path needs a value that is missing")
        if level == "draft":
            vals = {**kw, "user": ctx.user, "scope": ctx.scope or {}}
            summary = render(c.get("summary") or f"{req['method']} {req['path']}", vals)
            key = render(c["key"], vals) if c.get("key") else None     # the same thing drafted twice waits once
            return {"summary": summary if summary is not _MISSING else f"{req['method']} {req['path']}",
                    "payload": {**req, "user": ctx.user}, **({"key": key} if isinstance(key, str) else {})}
        return pick(conn.request(req, ctx.user), c.get("pick"))

    fn.accepts = list(params)
    fn.__name__ = name.replace(".", "_")
    gw.command(name, level=level, description=c.get("description", name), params=params, view=c.get("view"))(fn)
    if level == "draft":
        gw.on_approve(name)(lambda payload: pick(conn.request(payload, payload.get("user"), payload.get("approved_by")), c.get("pick")))
