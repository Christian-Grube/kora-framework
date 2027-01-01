"""Engines run the model. The model is chosen per skill and can come from different vendors in one installation.

- AnthropicEngine: Claude with tool use, on one of four platforms (kora.yaml `engine:`, or `engine:` per model):
    anthropic   the Claude API                      ANTHROPIC_API_KEY (or `ant auth login`)
    bedrock     Claude on Amazon Bedrock            AWS credentials, KORA_AWS_REGION or AWS_REGION
    vertex      Claude on Google Cloud Vertex AI    Google ADC, KORA_VERTEX_PROJECT, KORA_VERTEX_REGION (default global)
    foundry     Claude on Microsoft Foundry (Azure) ANTHROPIC_FOUNDRY_API_KEY, KORA_FOUNDRY_RESOURCE
  The model names in kora.yaml (`models:`) are mapped to each platform's IDs: Bedrock gets the
  "anthropic." prefix, Vertex uses the plain IDs, Foundry uses your deployment names (set them in `models:`).
- OpenAIEngine (since 1.9): any model behind the OpenAI chat completions interface with tool calling:
  OpenAI, Azure OpenAI, Mistral, and local models through Ollama or vLLM. Set per model in `models:`
  (engine: openai, id, base_url or url, api_key_env, api_version for Azure; oauth and headers for an AI gateway
  that signs in with client credentials, such as SAP Generative AI Hub). No extra package: plain HTTPS.
- OfflineEngine: no model at all. Plans by keywords and calls the skill's commands with defaults.
  It exists so that the demo runs without any key and so that tests are deterministic.
- Router: picks the engine of each model alias, so a skill on a local model and the orchestrator on Claude
  (or the other way round) work side by side.

Every model has a quality (strong, standard, light). The orchestrator plans for everybody, so it runs only on a
model marked strong; KORA refuses to start otherwise. Claude Opus and Sonnet are strong, Haiku light; any other
model must be rated by the operator in `models:`.
"""
from __future__ import annotations
import contextvars, http.client, json, logging, os, random, re, ssl, threading, time, urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass


@dataclass
class Result:
    text: str
    tokens_in: int = 0
    tokens_out: int = 0
    requests: int = 1                   # model requests behind this result: a job with tools makes several
    cache_read: int = 0                 # of tokens_in: read from the platform's prompt cache (cheaper)
    cache_write: int = 0                # of tokens_in: written to the cache (dearer once, cheaper from then on)
    cache_first: int = 0                # of cache_read: read by the first request, so left there by an earlier job
    tool_seconds: float = 0.0           # 1.25: wall time spent in gateway calls (calls of one step that ran together count once)


class _Sum:
    """What the requests of one job used. Input is everything the model read: fresh, read from cache and written
    to it; the two cache numbers say how much of it was which."""
    def __init__(self):
        self.tin = self.tout = self.read = self.write = self.n = self.first = 0
        self.tools = 0.0

    def add(self, tin=0, tout=0, read=0, write=0):
        if not self.n:
            self.first = read
        self.tin += tin + read + write; self.tout += tout; self.read += read; self.write += write; self.n += 1

    def result(self, text: str) -> Result:
        return Result(text, self.tin, self.tout, max(self.n, 1), self.read, self.write, self.first, round(self.tools, 3))


def _n(x) -> int:
    return x if isinstance(x, int) and not isinstance(x, bool) and x > 0 else 0


def run_tools(call_tool, calls: list[tuple[str, object]], used: "_Sum | None" = None) -> list[tuple[object, bool]]:
    """Run the tool calls the model asked for in one step and return (output, is_error) for each, in order.

    A model often asks for several things at once ("stock of A, stock of B, open orders"). Read commands change
    nothing, so when every call of the step is one and the caller allows it, they run at the same time: the step
    takes as long as its slowest call, not the sum. Anything that drafts or acts runs alone, in the order the model
    gave. The caller says what may run together: call_tool.parallel(name) -> bool and call_tool.max_parallel.
    An argument that is an exception (arguments the model got wrong) is reported back as an error."""
    def one(name, args):
        if isinstance(args, Exception):
            return f"ERROR: {args}", True
        try:
            return call_tool(name, args), False
        except Stop:
            raise
        except Exception as e:                  # the model sees the refusal and can explain it
            return f"ERROR: {e}", True
    safe = getattr(call_tool, "parallel", None)
    width = getattr(call_tool, "max_parallel", 1)
    width = width if isinstance(width, int) and not isinstance(width, bool) else 1
    started = time.monotonic()
    try:
        if len(calls) > 1 and width > 1 and callable(safe) and all(not isinstance(a, Exception) and safe(n) for n, a in calls):
            with ThreadPoolExecutor(max_workers=min(width, len(calls)), thread_name_prefix="tool") as pool:
                # each call runs in a copy of this thread's context: what is set around a command stays with it
                futures = [pool.submit(contextvars.copy_context().run, one, n, a) for n, a in calls]
                return [f.result() for f in futures]   # a Stop (time is up) in any call stops the job here
        return [one(n, a) for n, a in calls]
    finally:
        if used is not None:
            used.tools += time.monotonic() - started


def _spent(e: BaseException, used: "_Sum") -> None:
    """A job that fails after the model answered was still paid for: what it used travels with the error."""
    try:
        e.kora_usage = used.result("")
    except Exception:                   # an exception that takes no attributes: the numbers are lost, the error is not
        pass


PLATFORMS = ("anthropic", "bedrock", "vertex", "foundry")


def _need(*names: str) -> str:
    for n in names:
        if os.environ.get(n):
            return os.environ[n]
    raise RuntimeError(f"engine needs {' or '.join(names)} in the environment")


CLAUDE_API = "https://api.anthropic.com"


def claude_api() -> str:
    """Where the Claude API is called (the SDK reads ANTHROPIC_BASE_URL itself)."""
    return os.environ.get("ANTHROPIC_BASE_URL") or CLAUDE_API


def stored(cfg, kind: str, url: str, also: str | None = None) -> str:
    """A credential of a model endpoint from KORA's own secret store (1.13), or "". The store hands it out only
    for the address it was entered for. also: a second address it must have been entered for (a client secret is
    sent to the token endpoint, the token it buys to the model endpoint)."""
    fn = getattr(cfg, "engine_secret", None)
    return (fn(kind, url, also) if fn else None) or ""


def make_client(platform: str, key: str | None = None):
    """The SDK's own client class for each platform; all of them offer the same messages.create."""
    import anthropic
    if platform == "anthropic":
        return anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()
    if platform == "bedrock":
        return anthropic.AnthropicBedrockMantle(aws_region=_need("KORA_AWS_REGION", "AWS_REGION"))
    if platform == "vertex":
        return anthropic.AnthropicVertex(project_id=_need("KORA_VERTEX_PROJECT", "GOOGLE_CLOUD_PROJECT"),
                                         region=os.environ.get("KORA_VERTEX_REGION", "global"))
    if platform == "foundry":
        return anthropic.AnthropicFoundry(api_key=_need("ANTHROPIC_FOUNDRY_API_KEY"), resource=_need("KORA_FOUNDRY_RESOURCE"))
    raise ValueError(f"unknown engine {platform!r}; use one of {', '.join(PLATFORMS)} or offline")


def platform_model(platform: str, model_id: str) -> str:
    if platform == "bedrock" and not model_id.startswith(("anthropic.", "global.", "us.", "eu.", "apac.", "arn:")):
        return "anthropic." + model_id
    return model_id


class Stop(Exception):
    """The job must end now (its time limit is over). Unlike other errors of a tool call, the model does not
    get to see this one and go on: it ends the work loop."""


class AnthropicEngine:
    def __init__(self, cfg, client=None, platform: str | None = None):
        self.cfg = cfg
        self.platform = platform or cfg.engine
        key = None
        if client is None and self.platform == "anthropic" and not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
            key = stored(cfg, "key", claude_api())      # no key from the company's environment: the one entered in the dashboard
        self.has_key = bool(key or os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))
        self.client = client or make_client(self.platform, key)

    def model(self, alias: str) -> str:
        return platform_model(self.platform, self.cfg.model_id(alias))

    def _create(self, alias: str, **kw):
        """messages.create with the two setup mistakes named: no credentials, or credentials the platform refuses."""
        try:
            return self.client.messages.create(model=self.model(alias), **kw)
        except TypeError as e:                       # the SDK's way of saying that it found no key
            if "auth" not in str(e).lower() and "api_key" not in str(e).lower():
                raise
            raise EngineError(f"model {alias}: no credentials for the Claude API. Set ANTHROPIC_API_KEY or enter the key "
                              f"in the dashboard (Connections), give the alias a model you have, or run without a model "
                              f"with KORA_ENGINE=offline") from None
        except Exception as e:
            if type(e).__name__ in ("AuthenticationError", "PermissionDeniedError"):
                raise EngineError(f"model {alias}: the platform refused the credentials "
                                  f"(HTTP {getattr(e, 'status_code', '?')})") from None
            if type(e).__name__ == "NotFoundError":
                raise EngineError(f"model {alias}: the platform does not know a model with this id (HTTP 404)") from None
            raise

    # ---- prompt cache. The system prompt of a skill (and with it its tools, which come first) is the same for every
    # job of that skill; a job with tools sends it again with every step. A marker tells the platform where the part
    # ends that repeats. Nothing is kept by KORA; the platform keeps it for minutes. kora.yaml: prompt_cache.
    def _mark(self) -> dict | None:
        ttl = getattr(self.cfg, "prompt_cache", "5m")
        return None if ttl in (None, False, "off") else {"type": "ephemeral", **({"ttl": "1h"} if ttl == "1h" else {})}

    def _system(self, system: str):
        mark = self._mark()
        return [{"type": "text", "text": system, "cache_control": mark}] if mark and system else system

    @staticmethod
    def _used(used: _Sum, usage) -> None:
        used.add(_n(getattr(usage, "input_tokens", 0)), _n(getattr(usage, "output_tokens", 0)),
                 _n(getattr(usage, "cache_read_input_tokens", 0)), _n(getattr(usage, "cache_creation_input_tokens", 0)))

    def complete(self, system: str, messages: list[dict], model: str, max_tokens: int = 2000) -> Result:
        r = self._create(model, max_tokens=max_tokens, system=self._system(system), messages=messages)
        used = _Sum(); self._used(used, r.usage)
        return used.result("".join(b.text for b in r.content if b.type == "text"))

    def _stream(self, alias: str, on_text, **kw):
        """messages.stream: on_text gets the text as it arrives; returns the finished message like _create."""
        try:
            with self.client.messages.stream(model=self.model(alias), **kw) as s:
                for piece in s.text_stream:
                    on_text(piece)
                return s.get_final_message()
        except TypeError as e:                       # no key: the same words as _create
            if "auth" not in str(e).lower() and "api_key" not in str(e).lower():
                raise
            return self._create(alias, **kw)

    def complete_stream(self, system: str, messages: list[dict], model: str, on_text, max_tokens: int = 2000) -> Result:
        """Like complete, with the text handed to on_text piece by piece while the model writes (1.26). A failure
        of on_text never stops the model's answer: the caller reads the finished text as well."""
        def safe(piece):
            try:
                on_text(piece)
            except Exception:
                log.exception("streamed text: the reader failed")
        r = self._stream(model, safe, max_tokens=max_tokens, system=self._system(system), messages=messages)
        used = _Sum(); self._used(used, r.usage)
        return used.result("".join(b.text for b in r.content if b.type == "text"))

    def work(self, system: str, task: str, tools: list[dict], call_tool, model: str, max_steps: int = 12) -> Result:
        messages = [{"role": "user", "content": task}]
        used, mark, last = _Sum(), self._mark(), None
        try:
            for _ in range(max_steps):
                kw = {"tools": tools} if tools else {}
                r = self._create(model, max_tokens=4000, system=self._system(system), messages=messages, **kw)
                self._used(used, r.usage)
                if r.stop_reason != "tool_use":
                    return used.result("".join(b.text for b in r.content if b.type == "text"))
                messages.append({"role": "assistant", "content": r.content})
                asked = [b for b in r.content if b.type == "tool_use"]
                outs = run_tools(call_tool, [(b.name, b.input or {}) for b in asked], used)
                results = [{"type": "tool_result", "tool_use_id": b.id,
                            "content": out if isinstance(out, str) else json.dumps(out, default=str), "is_error": err}
                           for b, (out, err) in zip(asked, outs)]
                if mark and results:                    # the next step reads everything up to here from the cache
                    if last is not None:
                        last.pop("cache_control", None)
                    last = results[-1]
                    last["cache_control"] = mark
                messages.append({"role": "user", "content": results})
        except Exception as e:
            _spent(e, used)
            raise
        return used.result("Stopped after too many tool steps.")


class OfflineEngine:
    """Deterministic stand-in for a model. Good enough to see every part of KORA move."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.delay = float(os.environ.get("KORA_OFFLINE_DELAY", "2.5"))   # simulated thinking time, so the pool is visible

    def plan(self, question: str, catalog: list[dict]) -> dict:
        q = question.lower()
        jobs = []
        for s in catalog:
            if any(re.search(r"\b" + re.escape(k.lower()), q) for k in s.get("keywords", [])):
                jobs.append({"skill": s["name"], "task": question})
        if not jobs:
            return {"answer": "I found no skill for this. Try asking about stock, sales, margins, quotes or customer mail.", "jobs": []}
        return {"answer": "", "jobs": jobs}

    def work(self, system: str, task: str, tools: list[dict], call_tool, model: str, max_steps: int = 12) -> Result:
        if self.delay:
            time.sleep(self.delay * random.uniform(0.6, 1.4))
        used = _Sum()
        asked = [(t["name"], {k: v["default"] for k, v in t["input_schema"]["properties"].items() if "default" in v}) for t in tools
                 if t["name"] != "kora_delegate"]     # handing work on needs a model that decides what to hand on
        outs = run_tools(call_tool, asked, used)    # like a model that asks for all of them in one step
        parts = [_short(n.split("__", 1)[-1], out) for (n, _), (out, _err) in zip(asked, outs)]
        parts = [p for p in parts if p]
        return Result(("\n" if any("\n" in p for p in parts) else "; ").join(parts) or "nothing to do", tool_seconds=round(used.tools, 3))

    def summarize(self, question: str, results: list[tuple[str, str]]) -> Result:
        # 1.37: said in the answer itself, so nobody takes the unedited data for what KORA writes with a model
        return Result(OFFLINE_NOTE + "\n\n" + "\n\n".join(f"{skill}:\n{text}" if "\n" in text else f"{skill}: {text}"
                                                         for skill, text in results))


OFFLINE_NOTE = ("No model is connected. This is what the systems returned, unedited; with a model KORA writes an "
                "answer from it. Enter the key of a model on the page Connections.")


def _short(name: str, out) -> str:
    if isinstance(out, dict) and "shown_to_person" in out:     # 1.36: a view: the person sees it, the model does not
        return f"{name}: shown below as a {out['shown_to_person']}" if out["shown_to_person"] else ""
    if isinstance(out, dict) and "summary" in out:
        return f"{name}: {out['summary']} ({out.get('status', '')})"
    if isinstance(out, list) and out and all(isinstance(x, dict) for x in out):      # rows: one line each, values apart
        rows = ["  - " + " | ".join(str(v) for v in x.values()) for x in out[:12]]
        more = [f"  (+{len(out)-12} more)"] if len(out) > 12 else []
        return f"{name} ({len(out)} rows: {', '.join(str(k) for k in out[0])})\n" + "\n".join(rows + more)
    if isinstance(out, list):
        return f"{name}: " + ", ".join(_flat(x) for x in out[:12]) + (f" (+{len(out)-12} more)" if len(out) > 12 else "")
    return f"{name}: {_flat(out)}"


def _flat(x) -> str:
    if isinstance(x, dict):
        return " ".join(str(v) for v in x.values())
    return str(x)


class EngineError(RuntimeError):
    """A model call failed. The message names the model and the HTTP status, never the request or the answer."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A key is meant for the server it is configured for. urllib would carry it along a 301/302/303 to any other
    host, so KORA follows no redirect at all: the endpoint in kora.yaml must be the final address."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


_OPENER = urllib.request.build_opener(_NoRedirect)
log = logging.getLogger("kora.engine")


class _PinnedHTTP(http.client.HTTPConnection):
    """Connects to the address that was looked at (secretstore.checked_address), not to a second lookup of the name."""

    def connect(self):
        from .secretstore import connect_checked
        self.sock = connect_checked(self.host, self.port, self.timeout, self.source_address)


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, *a, context=None, **kw):
        self.kora_context = context or ssl.create_default_context()
        super().__init__(*a, context=self.kora_context, **kw)

    def connect(self):
        from .secretstore import connect_checked
        sock = connect_checked(self.host, self.port, self.timeout, self.source_address)
        self.sock = self.kora_context.wrap_socket(sock, server_hostname=self.host)     # the certificate is for the name


class _PinHTTP(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_PinnedHTTP, req)


class _PinHTTPS(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_PinnedHTTPS, req)


# for a model entered in the dashboard; no proxy, because a proxy would resolve the name once more
_PINNED = urllib.request.build_opener(_NoRedirect, _PinHTTP, _PinHTTPS, urllib.request.ProxyHandler({}))


class OpenAIEngine:
    """Chat completions with tool calling (OpenAI, Azure OpenAI, Mistral, Ollama, vLLM and other compatible servers).

    One instance per model alias; spec is the entry in `models:`. post(url, headers, body) -> dict is replaceable
    for tests."""

    def __init__(self, cfg, alias: str, spec: dict, post=None, managed: bool = False):
        self.cfg, self.alias, self.spec = cfg, alias, spec
        # managed: the model was set in the dashboard. Its credentials come from KORA's secret store only, by the
        # address they are sent to; a name typed into a web page never reads the environment of this process.
        self.managed = managed
        self.id = spec.get("id") or alias
        self.base = (spec.get("base_url") or "https://api.openai.com/v1").rstrip("/")
        self.azure = bool(spec.get("api_version"))
        for k, kind in (("oauth", dict), ("headers", dict), ("id", str), ("base_url", str), ("url", str), ("api_version", str),
                        ("api_key_env", str), ("token_param", str)):
            if spec.get(k) is not None and not isinstance(spec[k], kind):
                raise RuntimeError(f"model {alias!r}: {k} must be {'a mapping' if kind is dict else 'text'}")
        for k in ("timeout", "retries"):
            try:
                if k in spec and float(spec[k]) < 0:
                    raise ValueError
            except (TypeError, ValueError):
                raise RuntimeError(f"model {alias!r}: {k} must be a number of 0 or more") from None
        for k, v in (("base_url", spec.get("base_url")), ("url", spec.get("url")), ("token_url", (spec.get("oauth") or {}).get("token_url"))):
            if v and not str(v).lower().startswith(("https://", "http://")):
                raise RuntimeError(f"model {alias!r}: {k} must start with https:// or http://")
        self.oauth = spec.get("oauth") or None          # {token_url, client_id_env, client_secret_env}: client credentials
        self.extra = {str(k): str(v) for k, v in (spec.get("headers") or {}).items()}
        self.key = ""
        if self.oauth:
            for k in ("token_url",) if managed else ("token_url", "client_id_env", "client_secret_env"):
                if not self.oauth.get(k):
                    raise RuntimeError(f"model {alias!r}: oauth needs {k}")
            for k in () if managed else ("client_id_env", "client_secret_env"):
                if not self._cred(k[:-4], self.oauth[k], self.oauth["token_url"], self._url()):
                    raise RuntimeError(f"model {alias!r} needs {self.oauth[k]} in the environment")
        elif managed:
            self.key = "" if spec.get("no_key") else self._cred("key", None, self._url())   # missing: said at the first call
        elif not spec.get("no_key"):
            # a key goes only where it belongs: OPENAI_API_KEY to OpenAI itself, AZURE_OPENAI_API_KEY to Azure; any other
            # endpoint names its own variable, so no key of one vendor is ever sent to another server
            default = "AZURE_OPENAI_API_KEY" if self.azure else ("OPENAI_API_KEY" if not spec.get("base_url") and not spec.get("url") else None)
            key_env = spec.get("api_key_env") or default
            if not key_env:
                raise RuntimeError(f"model {alias!r}: name the key with api_key_env (or no_key: true for a local server)")
            self.key = self._cred("key", key_env, self._url())
            if not self.key:
                raise RuntimeError(f"model {alias!r} needs {key_env} in the environment (or no_key: true for a local server)")
        self.timeout = float(spec.get("timeout", 300))
        self.retries = max(0, int(spec.get("retries", 2)))
        self.token_param = spec.get("token_param", "max_tokens")   # max_completion_tokens for reasoning models
        if self.token_param not in ("max_tokens", "max_completion_tokens"):
            raise RuntimeError(f"model {alias!r}: token_param must be max_tokens or max_completion_tokens")
        self._post = post or self._http
        self._token = ("", 0.0)
        self._token_lock = threading.Lock()

    def _guard(self, url: str) -> None:
        """An address entered in the dashboard is looked at again when the call goes out: its name must not lead to
        the metadata service of a cloud platform."""
        if self.managed:
            from .secretstore import resolves_badly
            bad = resolves_badly(url)
            if bad:
                raise EngineError(f"model {self.alias}: {bad}")

    def _cred(self, kind: str, env_name: str | None, url: str, also: str | None = None) -> str:
        """A credential for a call to url: from the environment (a model from kora.yaml), else from KORA's secret store."""
        if not self.managed and env_name and os.environ.get(env_name):
            return os.environ[env_name]
        return stored(self.cfg, kind, url, also)

    def _open(self, req, timeout: float):
        from .secretstore import proxied
        opener = _PINNED if self.managed and not proxied() else _OPENER
        try:
            return opener.open(req, timeout=timeout)  # nosec B310 - http(s) only, checked in __init__
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, OSError) as e:
            if isinstance(e, PermissionError) or isinstance(getattr(e, "reason", None), PermissionError):
                raise EngineError(f"model {self.alias}: the address is not one of a model endpoint") from None
            raise
        except ValueError:                            # a header the HTTP library refuses; its message would quote the value
            raise EngineError(f"model {self.alias}: the request could not be built; enter the key again as one line") from None

    def _url(self) -> str:
        if self.spec.get("url"):                        # a full address, for example a deployment behind an AI gateway
            u = self.spec["url"]
            return u + (("&" if "?" in u else "?") + "api-version=" + self.spec["api_version"] if self.azure and "api-version=" not in u else "")
        if self.azure:      # Azure OpenAI: the deployment is in the path, the version in the query
            return f"{self.base}/openai/deployments/{self.id}/chat/completions?api-version={self.spec['api_version']}"
        return f"{self.base}/chat/completions"

    def _bearer(self) -> str:
        with self._token_lock:                          # parallel first calls share one token request
            tok, until = self._token
            if tok and time.time() < until:
                return tok
            return self._fetch_token()

    def _fetch_token(self) -> str:
        cid = self._cred("client_id", self.oauth.get("client_id_env"), self.oauth["token_url"], self._url())
        csec = self._cred("client_secret", self.oauth.get("client_secret_env"), self.oauth["token_url"], self._url())
        if not cid or not csec:
            raise EngineError(f"model {self.alias}: client id and client secret are not set; enter them in the dashboard (Connections)")
        self._guard(self.oauth["token_url"])
        data = urllib.parse.urlencode({"grant_type": "client_credentials", "client_id": cid, "client_secret": csec}).encode()
        req = urllib.request.Request(self.oauth["token_url"], data=data, method="POST",  # nosec B310 - scheme checked in __init__
                                     headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
        try:
            with self._open(req, 30) as r:
                d = json.load(r)
            tok, life = d["access_token"], float(d.get("expires_in", 3600))
        except urllib.error.HTTPError as e:
            raise EngineError(f"model {self.alias}: token endpoint answered HTTP {e.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise EngineError(f"model {self.alias}: token endpoint not reachable") from None
        except (ValueError, KeyError, TypeError):
            raise EngineError(f"model {self.alias}: token endpoint gave no usable token") from None
        # renew a little before the end: a tenth of the lifetime, at most a minute
        self._token = (tok, time.time() + max(1.0, life - min(60.0, life / 10)))
        return tok

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json", **self.extra}
        if self.oauth:
            h["Authorization"] = "Bearer " + self._bearer()
        elif self.key:
            h["api-key" if self.azure else "Authorization"] = self.key if self.azure else "Bearer " + self.key
        elif self.managed and not self.spec.get("no_key"):
            raise EngineError(f"model {self.alias}: its key is not set; enter it in the dashboard (Connections)")
        return h

    def _http(self, url: str, headers: dict, body: dict) -> dict:
        """One POST, retried on 429 and 5xx. Errors name the model and the status, never the request or the answer."""
        self._guard(url)
        data = json.dumps(body).encode()
        deadline = time.monotonic() + self.timeout    # retries share one budget, so a call never outlasts `timeout`
        for attempt in range(self.retries + 1):
            req = urllib.request.Request(url, data=data, headers=headers, method="POST")
            left = deadline - time.monotonic()
            try:
                with self._open(req, max(1.0, left)) as r:
                    raw = r.read()
            except urllib.error.HTTPError as e:
                wait = self._wait(e, attempt)
                if (e.code == 429 or e.code >= 500) and attempt < self.retries and time.monotonic() + wait < deadline - 1:
                    time.sleep(wait); continue
                raise EngineError(f"model {self.alias}: HTTP {e.code}") from None
            except TimeoutError:                      # the budget is spent; waiting again would only delay the job
                raise EngineError(f"model {self.alias}: no answer in time") from None
            except (urllib.error.URLError, OSError) as e:
                wait = self._wait(None, attempt)
                if isinstance(getattr(e, "reason", None), TimeoutError):
                    raise EngineError(f"model {self.alias}: no answer in time") from None
                if attempt < self.retries and time.monotonic() + wait < deadline - 1:
                    time.sleep(wait); continue
                raise EngineError(f"model {self.alias}: endpoint not reachable") from None
            try:
                return json.loads(raw)
            except ValueError:
                raise EngineError(f"model {self.alias}: answer is not JSON") from None
        raise EngineError(f"model {self.alias}: no answer")

    @staticmethod
    def _wait(err, attempt: int) -> float:
        try:
            after = float(err.headers.get("Retry-After")) if err is not None and err.headers else None
        except (TypeError, ValueError):
            after = None
        return min(30.0, after if after is not None else 2.0 * (2 ** attempt) + random.random())  # nosec B311 - jitter

    def _call(self, messages: list[dict], max_tokens: int, tools: list[dict] | None = None) -> dict:
        body = {"messages": messages, self.token_param: max_tokens}
        if not self.azure and self.spec.get("send_model", True):
            body["model"] = self.id
        if tools:
            body["tools"] = [{"type": "function", "function": {"name": t["name"], "description": t.get("description", ""),
                                                               "parameters": t.get("input_schema") or {"type": "object", "properties": {}}}}
                             for t in tools]
        r = self._post(self._url(), self._headers(), body)
        try:
            msg = r["choices"][0]["message"]
            if not isinstance(msg, dict):
                raise TypeError
        except (KeyError, IndexError, TypeError):
            raise EngineError(f"model {self.alias}: answer without a message") from None
        return msg, r

    @staticmethod
    def _int(v) -> int:
        try:
            return max(0, int(v or 0))
        except (TypeError, ValueError):
            return 0

    def _count(self, used: _Sum, r) -> None:
        tin, tout, read = self._usage(r)
        read = min(read, tin)                       # prompt_tokens includes what was read from the cache
        used.add(tin - read, tout, read)

    def _usage(self, r) -> tuple[int, int, int]:
        u = r.get("usage") if isinstance(r, dict) else None
        u = u if isinstance(u, dict) else {}
        d = u.get("prompt_tokens_details")          # these platforms cache on their own and say how much they read
        return self._int(u.get("prompt_tokens")), self._int(u.get("completion_tokens")), \
            self._int(d.get("cached_tokens")) if isinstance(d, dict) else 0

    @staticmethod
    def _content(msg: dict) -> str:
        c = msg.get("content")
        return c if isinstance(c, str) else _text_of(c) if isinstance(c, list) else ""

    def complete(self, system: str, messages: list[dict], model: str, max_tokens: int = 2000) -> Result:
        msgs = [{"role": "system", "content": system}] + [{"role": m["role"], "content": _text_of(m["content"])} for m in messages]
        msg, r = self._call(msgs, max_tokens)
        used = _Sum(); self._count(used, r)
        return used.result(self._content(msg))

    def work(self, system: str, task: str, tools: list[dict], call_tool, model: str, max_steps: int = 12) -> Result:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": task}]
        used = _Sum()
        try:
            for _ in range(max_steps):
                msg, r = self._call(messages, 4000, tools)
                self._count(used, r)
                calls = msg.get("tool_calls") or []
                if not isinstance(calls, list) or not all(isinstance(c, dict) for c in calls):
                    raise EngineError(f"model {self.alias}: malformed tool calls")
                if not calls:
                    return used.result(self._content(msg))
                messages.append({"role": "assistant", "content": msg.get("content"), "tool_calls": calls})
                asked = []
                for c in calls:
                    fn = c.get("function") if isinstance(c.get("function"), dict) else {}
                    try:
                        raw = fn.get("arguments")
                        args = raw if isinstance(raw, dict) else json.loads(raw or "{}")
                        if not isinstance(args, dict):  # null or a list would run the tool with made-up defaults
                            raise ValueError("arguments must be a JSON object")
                    except Exception as e:
                        args = e
                    asked.append((str(fn.get("name", "")), args))
                for c, (out, _err) in zip(calls, run_tools(call_tool, asked, used)):
                    messages.append({"role": "tool", "tool_call_id": c.get("id", ""),
                                     "content": out if isinstance(out, str) else json.dumps(out, default=str)})
        except Exception as e:
            _spent(e, used)
            raise
        return used.result("Stopped after too many tool steps.")


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    return "".join(b.get("text", "") for b in content if isinstance(b, dict))


QUALITIES = ("strong", "standard", "light")
# Claude models KORA knows; any other model needs `quality:` in kora.yaml
KNOWN_QUALITY = (("opus", "strong"), ("sonnet", "strong"), ("haiku", "light"))


PLATFORM_NAMES = {"anthropic": "Claude API", "bedrock": "Amazon Bedrock", "vertex": "Google Vertex AI", "foundry": "Microsoft Foundry",
                  "offline": "offline, no model"}


MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}")


def list_models(eng) -> list[str]:
    """The model ids an endpoint offers (1.37.3), for the choice in the set-up assistant: the Claude API's model
    list, or GET <base>/models of an endpoint in the OpenAI format. Ids only; nothing else of the answer is kept."""
    if isinstance(eng, AnthropicEngine):
        if eng.platform != "anthropic":
            raise EngineError("the model list is read from the Claude API and from endpoints in the OpenAI format")
        try:
            rows = list(getattr(eng.client.models.list(limit=100), "data", None) or [])
        except TypeError:
            raise EngineError("no key for the Claude API") from None
        except Exception as e:
            raise EngineError(f"the Claude API did not give its models (HTTP {getattr(e, 'status_code', '?')})") from None
        ids = [getattr(r, "id", None) for r in rows]
    elif isinstance(eng, OpenAIEngine):
        if eng.azure or eng.spec.get("url"):
            raise EngineError("this endpoint names one deployment; it has no model list")
        url = eng.base + "/models"
        eng._guard(url)
        req = urllib.request.Request(url, headers={k: v for k, v in eng._headers().items() if k != "Content-Type"}, method="GET")
        try:
            with eng._open(req, 15.0) as r:
                raw = r.read(2_000_001)
        except urllib.error.HTTPError as e:
            raise EngineError(f"the endpoint did not give its models (HTTP {e.code})") from None
        except (urllib.error.URLError, OSError):
            raise EngineError("the endpoint was not reachable") from None
        try:
            d = json.loads(raw) if len(raw) <= 2_000_000 else None
        except ValueError:
            d = None
        rows = d.get("data") if isinstance(d, dict) else d
        if not isinstance(rows, list):
            raise EngineError("the endpoint gave no model list")
        ids = [r.get("id") if isinstance(r, dict) else None for r in rows]
    else:
        raise EngineError("no model is called here")
    return sorted({i for i in ids if isinstance(i, str) and MODEL_ID.fullmatch(i)})[:500]


def where(cfg, alias: str | None) -> dict:
    """Where a model alias runs, for people who read a skill: the platform in words, the model id and the quality.
    No address and no key name. It tells what kora.yaml says, also while KORA_ENGINE=offline calls no model."""
    if not alias:
        return {"platform": None, "model_id": None, "quality": None}
    try:
        spec = cfg.model_spec(alias)
    except ValueError:
        spec = {}
    kind = spec.get("engine") or cfg.engine_file or cfg.engine
    if kind == "openai":
        base = str(spec.get("base_url") or spec.get("url") or "")
        host = base.split("//", 1)[-1].split("/", 1)[0].lower()
        name = ("Azure OpenAI" if spec.get("api_version") or host.endswith(".openai.azure.com")
                else "OpenAI API" if not base or host == "api.openai.com" else "OpenAI-compatible endpoint")
    else:
        name = PLATFORM_NAMES.get(kind, str(kind))
    quality = spec.get("quality")
    if quality not in QUALITIES:
        mid = str(spec.get("id") or alias).lower()
        quality = next((q for part, q in KNOWN_QUALITY if kind in PLATFORMS and part in mid), None)
    return {"platform": name, "model_id": spec.get("id") or alias, "quality": quality}


def is_local(cfg, alias: str | None) -> bool:
    """1.35: whether a model runs on machines the operator controls (`local: true` in kora.yaml, checked when the file
    is read). Only kora.yaml can say so: a model set in the dashboard is never local, so nobody turns a cloud endpoint
    into a local one there. Data of a local_only skill goes to no other model."""
    if not alias or alias in (getattr(cfg, "managed_models", None) or ()):
        return False
    try:
        spec = cfg.model_spec(alias)
    except ValueError:
        return False
    return spec.get("local") is True and (spec.get("engine") or cfg.engine_file or cfg.engine) == "openai"


def quality_of(cfg, alias: str) -> str | None:
    spec = cfg.model_spec(alias)
    q = spec.get("quality")
    if q:
        if q not in QUALITIES:
            raise ValueError(f"model {alias!r}: quality {q!r} is not one of {', '.join(QUALITIES)}")
        return q
    if spec.get("engine", cfg.engine) in PLATFORMS:
        mid = (spec.get("id") or alias).lower()     # the model id decides, not the alias name someone chose
        for part, qual in KNOWN_QUALITY:
            if part in mid:
                return qual
    return None


def check_orchestrator(cfg) -> None:
    """The orchestrator plans for every request and every skill, so it must run on a strong model."""
    alias = cfg.orchestrator_model
    q = quality_of(cfg, alias)
    if q != "strong":
        raise RuntimeError(
            f"orchestrator_model {alias!r} is rated {q or 'not at all'}; the orchestrator runs only on a model with "
            f"quality: strong (in kora.yaml under models:). Use a strong model for planning; light models fit simple skills.")


class Router:
    """One engine per model alias: Claude on its platform, OpenAI-compatible models on their endpoint."""

    def __init__(self, cfg, engines: dict | None = None):
        self.cfg = cfg
        self._engines = dict(engines or {})
        self._claude: dict[str, AnthropicEngine] = {}

    def engine_for(self, alias: str):
        if alias in self._engines:
            return self._engines[alias]
        spec = self.cfg.model_spec(alias)
        kind = spec.get("engine", self.cfg.engine)
        if kind == "openai":
            e = OpenAIEngine(self.cfg, alias, spec, managed=alias in (getattr(self.cfg, "managed_models", None) or ()))
        elif kind in PLATFORMS:
            if kind not in self._claude:
                self._claude[kind] = AnthropicEngine(self.cfg, platform=kind)
            e = self._claude[kind]
        else:
            raise ValueError(f"model {alias!r}: unknown engine {kind!r}; use one of {', '.join(PLATFORMS)}, openai or offline")
        self._engines[alias] = e
        return e

    def complete(self, system: str, messages: list[dict], model: str, max_tokens: int = 2000) -> Result:
        return self.engine_for(model).complete(system, messages, model, max_tokens)

    def complete_stream(self, system: str, messages: list[dict], model: str, on_text, max_tokens: int = 2000) -> Result:
        """Streamed where the engine can (Claude); elsewhere the whole text arrives at once, at the end."""
        e = self.engine_for(model)
        if hasattr(e, "complete_stream"):
            return e.complete_stream(system, messages, model, on_text, max_tokens)
        r = e.complete(system, messages, model, max_tokens)
        try:
            on_text(r.text)
        except Exception:
            log.exception("streamed text: the reader failed")
        return r

    def work(self, system: str, task: str, tools: list[dict], call_tool, model: str, max_steps: int = 12) -> Result:
        return self.engine_for(model).work(system, task, tools, call_tool, model, max_steps)


def check_models(cfg, engine, aliases) -> list[str]:
    """Every model KORA will use must be reachable as configured: checked at start, not at the first request.
    Returns warnings that do not stop the start (Claude API without a key in the environment)."""
    problems, warnings = [], []
    for alias, used_by in sorted(aliases.items()):
        if alias not in cfg.models and "claude" not in alias.lower():
            # a model name that is neither defined nor a Claude ID is almost always a typo
            problems.append(f"{alias} (used by {', '.join(sorted(used_by))}): not defined in models: of kora.yaml")
            continue
        try:
            quality_of(cfg, alias)
            e = engine.engine_for(alias)
        except (RuntimeError, ValueError) as x:
            problems.append(f"{alias} (used by {', '.join(sorted(used_by))}): {x}")
            continue
        if isinstance(e, AnthropicEngine) and e.platform == "anthropic" and not getattr(e, "has_key", True):
            warnings.append(f"{alias} (used by {', '.join(sorted(used_by))}) runs on the Claude API, but there is no key: set "
                            f"ANTHROPIC_API_KEY or enter the key in the dashboard (Connections); fine after `ant auth login`, "
                            f"otherwise give it a model you have")
    if problems:
        raise RuntimeError("models in kora.yaml that cannot be used:\n  " + "\n  ".join(problems))
    return warnings


def make(cfg):
    if cfg.engine == "offline":
        return OfflineEngine(cfg)
    r = Router(cfg)
    first = r.engine_for(cfg.orchestrator_model)   # unknown engines and missing settings show at start, not at the first request
    if (os.environ.get("KORA_ENGINE_FALLBACK") == "offline" and isinstance(first, AnthropicEngine)
            and first.platform == "anthropic" and not first.has_key):
        # 1.35.1, the demo's docker compose: no Claude key yet, so run without a model instead of failing every
        # question; the key entered in the dashboard switches to the model without a restart
        log.warning("no key for the Claude API: the demo runs without a model until a key is entered in the dashboard "
                    "or ANTHROPIC_API_KEY is set")
        e = OfflineEngine(cfg)
        e.fallback = True
        return e
    check_orchestrator(cfg)
    return r
