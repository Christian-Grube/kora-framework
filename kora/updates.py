"""Is there a newer KORA? (1.17)

KORA asks one fixed address for one small file and compares two version numbers. Nothing about the installation
is sent: no version, no name, no count; the request has no body and a fixed User-Agent. The answer is data: three
fields are read, each checked against a pattern, and nothing of it is run or shown as markup.

    updates:
      check: true            # ask once a day. Default: false, then KORA asks only when an administrator presses
                             # "Check now" on the page Connections
      url: https://kora-framework.dev/version.json     # or a copy of that file inside your network

KORA never installs anything. The page says that a newer version exists; updating stays a decision and a step of
the people who run it.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request

from . import __version__

URL = "https://kora-framework.dev/version.json"
NOTES = ("https://kora-framework.dev/", "https://github.com/Christian-Grube/kora-framework")
VERSION = re.compile(r"\d{1,4}\.\d{1,4}\.\d{1,4}")
EVERY = 86400
LIMIT = 4096


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


def number(v: str) -> tuple[int, ...]:
    return tuple(int(p) for p in v.split("."))


def url_problem(url) -> str | None:
    if not isinstance(url, str) or not re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d{1,5})?/[A-Za-z0-9._/-]*", url):
        return "updates.url must be an https:// address of the version file, without ? and without a user or password"
    return None


def read(raw: bytes) -> dict:
    """The three fields of the version file, or a ValueError. Anything else in the file is ignored."""
    try:
        d = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise ValueError("the answer is not the version file") from None
    v = d.get("version") if isinstance(d, dict) else None
    if not isinstance(v, str) or not VERSION.fullmatch(v):
        raise ValueError("the answer names no version")
    released = d.get("released")
    notes = d.get("notes")
    return {"latest": v,
            "released": released if isinstance(released, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", released) else None,
            "notes": notes if isinstance(notes, str) and notes.startswith(NOTES) and re.fullmatch(r"[A-Za-z0-9:/._#-]{1,200}", notes) else None,
            "security": d.get("security") is True}


def fetch(url: str, timeout: float = 6.0) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "kora-update-check", "Accept": "application/json"})
    opener = urllib.request.build_opener(_NoRedirect)
    with opener.open(req, timeout=timeout) as r:  # nosec B310 - https only, checked by url_problem
        raw = r.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("the answer is too long for the version file")
    return read(raw)


class Updates:
    """What is known about a newer version, kept in the database so every instance and every restart sees it."""

    def __init__(self, store, conf: dict | None):
        conf = conf or {}
        self.store = store
        self.auto = conf.get("check") is True
        self.url = conf.get("url") or URL
        self.fetch = fetch                         # replaced in tests

    def _saved(self) -> dict:
        r = self.store.one("SELECT content FROM settings WHERE name='update'")
        try:
            d = json.loads(r["content"]) if r else {}
        except ValueError:
            d = {}
        return d if isinstance(d, dict) else {}

    def _save(self, d: dict, by: str) -> None:
        content, now = json.dumps(d), time.time()
        if not self.store.changed("UPDATE settings SET content=?, version=coalesce(version,0)+1, updated=?, updated_by=? WHERE name='update'",
                                  (content, now, by)):
            self.store.x("INSERT INTO settings(name,content,version,updated,updated_by) VALUES('update',?,1,?,?)", (content, now, by))

    def state(self) -> dict:
        d = self._saved()
        latest = d.get("latest") if isinstance(d.get("latest"), str) and VERSION.fullmatch(d.get("latest") or "") else None
        newer = bool(latest) and number(latest) > number(__version__)
        return {"current": __version__, "latest": latest, "newer": newer, "released": d.get("released") if newer else None,
                "notes": d.get("notes") if newer else None, "security": bool(d.get("security")) and newer,
                "checked": d.get("checked"), "error": d.get("error"), "automatic": self.auto,
                "source": self.url.split("/")[2]}

    def hint(self) -> dict | None:
        """For the status the dashboard asks for every two seconds: read from the database once a minute."""
        now = time.time()
        if now - getattr(self, "_hint_at", 0) > 60:
            s = self.state()
            self._hint = {k: s[k] for k in ("current", "latest", "security", "notes")} if s["newer"] else None
            self._hint_at = now
        return self._hint

    def check(self, by: str = "kora") -> dict:
        """Ask now. A failure is kept as a short word, never as the text of the other side."""
        d = self._saved()
        try:
            d = {**self.fetch(self.url), "error": None}
        except urllib.error.HTTPError as e:
            d["error"] = f"the address answered {e.code}"
        except (urllib.error.URLError, TimeoutError, OSError):
            d["error"] = "the address was not reachable"
        except ValueError as e:
            d["error"] = str(e)
        d["checked"] = time.time()
        self._save(d, by)
        self._hint_at = 0
        return self.state()

    def due(self) -> bool:
        return self.auto and time.time() - (self._saved().get("checked") or 0) >= EVERY
