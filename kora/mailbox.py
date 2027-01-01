"""A mailbox as a system (1.38): KORA reads mails over IMAP and lays drafts into the drafts folder.

    gateway: mail
    type: mailbox
    description: The mailbox of the office
    host: imap.example.com          # always TLS; port 993 unless `port` says otherwise
    address: office@example.com     # the sender of drafts; the user name if it is left out
    auth: {type: basic, user_env: MAIL_USER, password_env: MAIL_PASSWORD}
    drafts_folder: Drafts           # only if the server does not mark its drafts folder
    draft_level: draft              # draft: a person approves in KORA first. act: the draft is laid down at once

What it can do is fixed, not described by the person who docks it:

    search, read, folders    read. The mailbox is opened read-only and a mail is never marked as read.
    draft                    writes a mail into the drafts folder. It is never sent from here: KORA has no way to
                             send a mail, delete one or move one. A person sends the draft from the mail program.

The text of a mail is data from outside. It goes through the guard like every result of a system.
"""
from __future__ import annotations

import base64
import email
import email.policy
import email.utils
import html.parser
import imaplib
import os
import re
import ssl
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

from .gateway import Gateway

PORT = 993
MAX_BYTES = 400_000            # of one mail that are fetched
MAX_TEXT = 20_000              # characters of its text that are handed on
MAX_FOLDERS = 25
LEVELS = ("draft", "act")
ADDRESS = re.compile(r"[^@\s<>,;\"]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}")
HOSTNAME = re.compile(r"(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+")
SKIP = ("\\trash", "\\junk", "\\drafts", "\\all", "\\noselect", "\\nonexistent")
DRAFT_NAMES = ("drafts", "draft", "entwürfe", "entwurf", "inbox.drafts", "inbox/drafts", "[gmail]/drafts", "[google mail]/entwürfe")
SKIP_NAMES = {"trash", "papierkorb", "deleted", "deleted items", "deleted messages", "gelöscht", "gelöschte elemente",
              "junk", "junk-e-mail", "spam", "spamverdacht", "bulk mail", *DRAFT_NAMES}
KEYS = {"gateway", "type", "description", "host", "port", "address", "auth", "drafts_folder", "draft_level", "timeout"}

COMMANDS = {
    "search": {"level": "read", "description": "Find mails: by words, sender, age or unread. Newest first, without their text.",
               "params": {"query": {"type": "string", "description": "words the mail contains"},
                          "sender": {"type": "string", "description": "address or name of the sender"},
                          "days": {"type": "integer", "description": "only mails of the last days"},
                          "unread": {"type": "boolean", "description": "only unread mails"},
                          "folder": {"type": "string", "description": "one folder; all folders but trash, spam and drafts if left out"},
                          "limit": {"type": "integer", "description": "how many, at most 50"}}},
    "read": {"level": "read", "description": "One mail with its text and the names of its attachments. It stays unread.",
             "params": {"id": {"type": "string", "description": "the id a search returned", "required": True}}},
    "folders": {"level": "read", "description": "The folders of the mailbox.", "params": {}},
    "draft": {"level": "draft", "description": "Write a mail into the drafts folder. It is not sent; a person sends it from the mail program.",
              "params": {"to": {"type": "string", "description": "address of the recipient; several separated by commas", "required": True},
                         "subject": {"type": "string", "description": "the subject", "required": True},
                         "text": {"type": "string", "description": "the text of the mail", "required": True},
                         "reply_to": {"type": "string", "description": "id of the mail this answers"}}},
}


def commands(spec: dict) -> dict:
    out = {k: dict(v) for k, v in COMMANDS.items()}
    out["draft"]["level"] = spec.get("draft_level") if spec.get("draft_level") in LEVELS else "draft"
    return out


def target(spec: dict) -> str:
    """The address the credentials are bound to, in the spelling of the secret store."""
    host = str(spec.get("host") or "").strip().lower().rstrip(".")
    port = spec.get("port") or PORT
    return f"imaps://{host}" if port == PORT else f"imaps://{host}:{port}"


def problems(spec: dict) -> list[str]:
    """What is wrong with the description of a mailbox. An empty list: nothing."""
    out = [f"{k}: a mailbox has no such setting" for k in spec if k not in KEYS]
    host = spec.get("host")
    if not isinstance(host, str) or not HOSTNAME.fullmatch(host.strip().lower()):
        out.append("host: the name of the IMAP server is missing, e.g. imap.example.com")
    port = spec.get("port", PORT)
    if isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
        out.append("port: a number, usually 993")
    a = spec.get("auth") if isinstance(spec.get("auth"), dict) else {}
    if a.get("type") != "basic":
        out.append("auth.type: a mailbox signs in with user name and password (basic); a provider that only allows "
                   "OAuth2, such as Microsoft 365, cannot be docked as a mailbox")
    addr = spec.get("address")
    if addr is not None and not (isinstance(addr, str) and ADDRESS.fullmatch(addr.strip())):
        out.append("address: the mail address drafts are written from")
    if spec.get("draft_level", "draft") not in LEVELS:
        out.append("draft_level: draft (a person approves in KORA first) or act (the draft is laid down at once)")
    f = spec.get("drafts_folder")
    if f is not None and (not isinstance(f, str) or not f.strip() or len(f) > 200 or _unsafe(f)):
        out.append("drafts_folder: the name of one folder")
    t = spec.get("timeout")
    if t is not None and (isinstance(t, bool) or not isinstance(t, (int, float)) or not 0 < t <= 120):
        out.append("timeout: a number of seconds up to 120")
    return out


# ---------------------------------------------------------------------------------------------- words on the wire
def _unsafe(s: str) -> bool:
    return any(ord(c) < 32 or ord(c) == 127 for c in s)


def _quoted(s: str) -> str:
    """A string as IMAP takes it. A line break or a control character would start a command of its own."""
    if _unsafe(s):
        raise ValueError("a value for the mailbox has no line breaks or control characters")
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def folder_name(raw: str) -> str:
    """A folder name as people read it (IMAP writes other letters than ASCII in its own way: Entw&APw-rfe)."""
    def part(m):
        if m.group(1) == "":
            return "&"
        try:
            b = m.group(1).replace(",", "/")
            return base64.b64decode(b + "=" * (-len(b) % 4)).decode("utf-16-be")
        except (ValueError, UnicodeDecodeError):
            return m.group(0)
    return re.sub(r"&([A-Za-z0-9+,]*)-", part, raw)


def folder_raw(name: str) -> str:
    """The way back: a name typed by a person, as the server spells it."""
    out, run = [], []

    def flush():
        if run:
            b = base64.b64encode("".join(run).encode("utf-16-be")).decode().rstrip("=").replace("/", ",")
            out.append(f"&{b}-")
            run.clear()
    for ch in name:
        if 0x20 <= ord(ch) <= 0x7E:
            flush()
            out.append("&-" if ch == "&" else ch)
        else:
            run.append(ch)
    flush()
    return "".join(out)


LIST_LINE = re.compile(rb'\((?P<flags>[^)]*)\)\s+(?:"(?P<sep>(?:[^"\\]|\\.)*)"|NIL)\s+(?P<name>.+)$')


def _folders(lines) -> list[dict]:
    out = []
    for line in lines or []:
        if isinstance(line, tuple):                     # a name sent as a literal
            line = line[0].rsplit(b"{", 1)[0] + b'"' + line[1].replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'
        if not isinstance(line, bytes):
            continue
        m = LIST_LINE.match(line.strip())
        if not m:
            continue
        name = m.group("name").decode("utf-8", "replace").strip()
        if name.startswith('"') and name.endswith('"'):
            name = name[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        flags = [f.lower() for f in m.group("flags").decode("ascii", "replace").split()]
        out.append({"raw": name, "name": folder_name(name), "flags": flags})
    return out


class _Text(html.parser.HTMLParser):
    """The words of an HTML mail, without its markup, scripts and styles."""
    def __init__(self):
        super().__init__()
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self.skip += 1
        elif tag in ("br", "p", "div", "tr", "li", "h1", "h2", "h3"):
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head") and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def _plain(markup: str) -> str:
    p = _Text()
    try:
        p.feed(markup)
    except Exception:                                   # noqa: BLE001  broken markup: what was read so far
        pass
    return re.sub(r"\n\s*\n\s*", "\n\n", re.sub(r"[ \t\r\f\v]+", " ", "".join(p.out))).strip()


def _body(msg) -> tuple[str, list[str]]:
    """The text of a mail and the names of its attachments."""
    plain, rich, files = [], [], []
    for part in msg.walk():
        if part.is_multipart():
            continue
        name = part.get_filename()
        if name or part.get_content_disposition() == "attachment":
            files.append(str(name or part.get_content_type())[:200])
            continue
        kind = part.get_content_type()
        if kind not in ("text/plain", "text/html"):
            continue
        try:
            text = part.get_content()
        except Exception:                               # noqa: BLE001  an unknown charset or a broken encoding
            raw = part.get_payload(decode=True) or b""
            text = raw.decode("utf-8", "replace")
        (plain if kind == "text/plain" else rich).append(str(text))
    text = "\n\n".join(t.strip() for t in plain if t.strip()) or "\n\n".join(_plain(t) for t in rich)
    return text, files


def _head(msg, key: str) -> str:
    try:
        return str(msg.get(key) or "")[:500]
    except Exception:                                   # noqa: BLE001  a header no parser can read
        return ""


def _when(msg) -> str | None:
    try:
        d = email.utils.parsedate_to_datetime(_head(msg, "Date"))
        return d.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if d.tzinfo else d.strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return None


def _stamp(msg) -> float:
    try:
        return email.utils.parsedate_to_datetime(_head(msg, "Date")).timestamp()
    except (TypeError, ValueError, OverflowError):
        return 0.0


def connect(host: str, port: int, timeout: float):
    """A TLS connection to the mail server, to an address that was looked at first. Tests replace this."""
    from .secretstore import connect_checked

    class Checked(imaplib.IMAP4_SSL):
        def _create_socket(self, timeout=None):
            sock = connect_checked(self.host, self.port, timeout)
            return self.ssl_context.wrap_socket(sock, server_hostname=self.host)
    return Checked(host, port, ssl_context=ssl.create_default_context(), timeout=timeout)


class Mailbox:
    """One docked mailbox. Every command opens a connection of its own and closes it again."""
    kora = True

    def __init__(self, spec: dict):
        self.spec = spec
        self.managed = False
        self.host = str(spec.get("host") or "").strip().lower().rstrip(".")
        self.port = int(spec.get("port") or PORT)
        self.timeout = float(spec.get("timeout") or 20)

    # ---------------------------------------------------------------- credentials
    def _secret(self, name: str | None) -> str:
        from . import connectors
        if not name:
            raise KeyError("credential name missing in the description of the mailbox")
        if not self.managed and os.environ.get(name) is not None:
            return os.environ[name]
        if connectors.SECRETS is not None:
            v = connectors.SECRETS(self.spec.get("gateway"), name, target(self.spec), None)
            if v is not None:
                return v
        raise KeyError(f"secret {name} not configured")

    def user(self) -> str:
        return self._secret((self.spec.get("auth") or {}).get("user_env"))

    def open(self):
        user, password = self.user(), self._secret((self.spec.get("auth") or {}).get("password_env"))
        try:
            c = connect(self.host, self.port, self.timeout)
        except PermissionError:
            raise
        except ssl.SSLError:
            raise _said(f"the mail server {self.host} did not show a certificate that can be trusted") from None
        except (OSError, imaplib.IMAP4.error) as e:
            import socket
            why = ("no server is known by this name" if isinstance(e, socket.gaierror) else "no answer in time" if isinstance(e, TimeoutError)
                   else "the connection was refused" if isinstance(e, ConnectionRefusedError) else type(e).__name__)
            raise _said(f"the mail server {self.host} is not reachable: {why}") from None
        try:
            c.login(user, password)
        except imaplib.IMAP4.error:
            _close(c)
            raise _said("the mail server refused the user name or the password") from None
        return c

    # ---------------------------------------------------------------- reading
    def list_folders(self, c) -> list[dict]:
        typ, lines = c.list()
        if typ != "OK":
            raise _said("the mail server did not list its folders")
        return _folders(lines)

    def folders(self) -> list[dict]:
        c = self.open()
        try:
            return [{"folder": f["name"], "kind": next((s.strip("\\") for s in f["flags"] if s in ("\\trash", "\\junk", "\\drafts", "\\sent", "\\archive", "\\all")), "")}
                    for f in self.list_folders(c) if "\\noselect" not in f["flags"]]
        finally:
            _close(c)

    def search(self, query=None, sender=None, days=None, unread=None, folder=None, limit=None) -> dict:
        limit = max(1, min(int(limit or 20), 50))
        crit: list[str] = []
        literal = None
        if unread:
            crit.append("UNSEEN")
        if days:
            since = datetime.now(timezone.utc) - timedelta(days=max(1, min(int(days), 3650)))
            crit += ["SINCE", f"{since.day}-{'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split()[since.month - 1]}-{since.year}"]
        if sender:
            s = str(sender)[:200].encode("ascii", "ignore").decode().strip()
            if s:
                crit += ["FROM", _quoted(s)]
        if query:
            q = str(query)[:300].strip()
            if _unsafe(q):
                raise ValueError("a value for the mailbox has no line breaks or control characters")
            if q.isascii():
                crit += ["TEXT", _quoted(q)]
            elif q:
                crit.append("TEXT")
                literal = q.encode("utf-8")             # sent as a literal: nothing in it can end the command
        crit = crit or ["ALL"]
        c = self.open()
        try:
            boxes = self.list_folders(c)
            if folder:
                want = str(folder).strip().lower()
                boxes = [f for f in boxes if f["name"].lower() == want or f["raw"].lower() == want]
                if not boxes:
                    raise _said("the mailbox has no folder of this name")
            else:
                own = folder_raw(str(self.spec.get("drafts_folder") or "")).lower()
                boxes = [f for f in boxes if not any(s in f["flags"] for s in SKIP) and f["raw"].lower() != own
                         and re.split(r"[./]", f["name"].lower())[-1] not in SKIP_NAMES and f["name"].lower() not in SKIP_NAMES]
                boxes.sort(key=lambda f: f["raw"].upper() != "INBOX")
            hits, looked = [], 0
            for f in boxes[:MAX_FOLDERS]:
                try:
                    if c.select(_quoted(f["raw"]), readonly=True)[0] != "OK":
                        continue
                    looked += 1
                    if literal is not None:
                        c.literal = literal
                        typ, data = c.uid("SEARCH", "CHARSET", "UTF-8", *crit)
                    else:
                        typ, data = c.uid("SEARCH", *crit)
                    if typ != "OK" or not data or not data[0]:
                        continue
                    uids = data[0].split()[-limit:]
                    typ, rows = c.uid("FETCH", b",".join(uids).decode(), "(FLAGS BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE)])")
                    if typ != "OK":
                        continue
                    for row in rows or []:
                        if not isinstance(row, tuple):
                            continue
                        m = re.search(rb"UID (\d+)", row[0])
                        if not m:
                            continue
                        msg = email.message_from_bytes(row[1], policy=email.policy.default)
                        hits.append({"id": f"{f['raw']}:{m.group(1).decode()}", "folder": f["name"], "from": _head(msg, "From"),
                                     "subject": _head(msg, "Subject"), "date": _when(msg), "unread": b"\\Seen" not in row[0],
                                     "_t": _stamp(msg)})
                except imaplib.IMAP4.error:
                    continue                             # a folder that cannot be opened is left out
            hits.sort(key=lambda h: -h["_t"])
            for h in hits:
                del h["_t"]
            return {"mails": hits[:limit], "folders_searched": looked, "more": len(hits) > limit}
        finally:
            _close(c)

    def _split(self, mid) -> tuple[str, str]:
        raw, _, uid = str(mid or "").rpartition(":")
        if not raw or not uid.isdigit() or _unsafe(raw):
            raise ValueError("id: use the id a search returned")
        return raw, uid

    def _fetch(self, c, mid, what: str):
        raw, uid = self._split(mid)
        if c.select(_quoted(raw), readonly=True)[0] != "OK":
            raise _said("the folder of this mail cannot be opened")
        typ, rows = c.uid("FETCH", uid, what)
        part = next((r for r in rows or [] if isinstance(r, tuple)), None) if typ == "OK" else None
        if part is None:
            raise _said("there is no mail with this id any more")
        return email.message_from_bytes(part[1], policy=email.policy.default), raw

    def read(self, id=None) -> dict:                    # noqa: A002  the name of the parameter people see
        c = self.open()
        try:
            msg, raw = self._fetch(c, id, f"(BODY.PEEK[]<0.{MAX_BYTES}>)")
            text, files = _body(msg)
            return {"id": str(id), "folder": folder_name(raw), "from": _head(msg, "From"), "to": _head(msg, "To"), "cc": _head(msg, "Cc"),
                    "subject": _head(msg, "Subject"), "date": _when(msg), "text": text[:MAX_TEXT],
                    "cut": len(text) > MAX_TEXT, "attachments": files[:30]}
        finally:
            _close(c)

    # ---------------------------------------------------------------- the one thing it writes
    def sender(self) -> str:
        a = str(self.spec.get("address") or "").strip()
        if a:
            return a
        u = self.user()
        if not ADDRESS.fullmatch(u):
            raise _said("the mailbox has no sender: enter its mail address in the description of the system")
        return u

    def recipients(self, to) -> list[str]:
        found = [a.strip() for a in re.split(r"[,;]", str(to or "")) if a.strip()]
        if not found or len(found) > 10 or not all(ADDRESS.fullmatch(a) for a in found):
            raise ValueError("to: one to ten mail addresses, separated by commas")
        return found

    def drafts(self, c) -> str:
        f = self.spec.get("drafts_folder")
        if f:
            return folder_raw(str(f).strip())
        boxes = self.list_folders(c)
        for b in boxes:
            if "\\drafts" in b["flags"]:
                return b["raw"]
        for b in boxes:
            if b["name"].lower() in DRAFT_NAMES:
                return b["raw"]
        raise _said("the mailbox does not say which folder holds drafts: name it in the description of the system")

    def prepare(self, to=None, subject=None, text=None, reply_to=None) -> dict:
        to = self.recipients(to)
        subject, text = str(subject or "").strip(), str(text or "")
        if not subject or len(subject) > 300 or _unsafe(subject):
            raise ValueError("subject: one line of up to 300 characters")
        if not text.strip() or len(text) > 50_000:
            raise ValueError("text: the text of the mail, up to 50000 characters")
        if reply_to:
            self._split(reply_to)
        return {"to": to, "subject": subject, "text": text, **({"reply_to": str(reply_to)} if reply_to else {})}

    def lay_down(self, payload: dict) -> dict:
        """Write the draft into the drafts folder. Nothing is sent."""
        p = self.prepare(", ".join(payload.get("to") or []) if isinstance(payload.get("to"), list) else payload.get("to"),
                         payload.get("subject"), payload.get("text"), payload.get("reply_to"))
        c = self.open()
        try:
            m = EmailMessage()
            sender = self.sender()
            m["From"], m["To"], m["Subject"] = sender, ", ".join(p["to"]), p["subject"]
            m["Date"] = email.utils.formatdate(localtime=False)
            m["Message-ID"] = email.utils.make_msgid(domain=sender.rpartition("@")[2] or "localhost")
            if p.get("reply_to"):
                try:
                    old, _ = self._fetch(c, p["reply_to"], "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID REFERENCES)])")
                    ref = _head(old, "Message-ID").strip()
                    if ref and not _unsafe(ref):
                        m["In-Reply-To"] = ref
                        m["References"] = (_head(old, "References").strip() + " " + ref).strip()[:900]
                except RuntimeError:
                    pass                                 # the mail it answers is gone: the draft stands on its own
            m.set_content(p["text"])
            box = self.drafts(c)
            typ, _ = c.append(_quoted(box), "(\\Draft)", imaplib.Time2Internaldate(time.time()), m.as_bytes())
            if typ != "OK":
                raise _said("the mail server did not take the draft")
            return {"saved": True, "folder": folder_name(box), "to": p["to"], "subject": p["subject"], "sent": False}
        except imaplib.IMAP4.error:
            raise _said("the mail server did not take the draft") from None
        finally:
            _close(c)

    def test(self) -> list[tuple[str, str]]:
        """For the connection test: sign in, count the folders, find the drafts folder."""
        c = self.open()
        try:
            boxes = self.list_folders(c)
            try:
                d = folder_name(self.drafts(c))
            except RuntimeError:
                d = None
            return [("sign-in", "the mail server accepted user name and password"),
                    ("folders", f"{len(boxes)} folders" + (f", drafts go to {d}" if d else ", no drafts folder found: name it in the description"))]
        finally:
            _close(c)


def _said(text: str) -> RuntimeError:
    e = RuntimeError(text)
    e.kora = True                                       # KORA's own words, safe to show
    return e


def _close(c) -> None:
    try:
        c.logout()
    except Exception:                                   # noqa: BLE001, S110  the connection is gone already
        pass


def load_mailbox(spec: dict, path: Path) -> Gateway:
    """The gateway of a mailbox: four commands that are the same for every mailbox."""
    bad = problems(spec)
    if bad:
        raise ValueError(f"{path.name}: " + "; ".join(bad))
    box = Mailbox(spec)
    gw = Gateway(spec["gateway"], spec.get("description", "") or "A mailbox")
    gw.mail = box
    cmds = commands(spec)

    def wrap(fn):
        def call(ctx, **kw):
            try:
                return fn(**kw)
            except imaplib.IMAP4.error:
                raise _said("the mail server did not answer as expected") from None
        call.accepts = list(fn.__code__.co_varnames[1:fn.__code__.co_argcount])
        return call
    for name, fn in (("search", box.search), ("read", box.read), ("folders", box.folders)):
        gw.command(name, level="read", description=cmds[name]["description"], params=cmds[name]["params"])(wrap(fn))

    level = cmds["draft"]["level"]

    def draft(ctx, **kw):
        p = box.prepare(**kw)
        if level == "act":
            return box.lay_down(p)
        return {"summary": f"Mail draft to {', '.join(p['to'])}: {p['subject']}"[:300], "payload": p}
    draft.accepts = ["to", "subject", "text", "reply_to"]
    gw.command("draft", level=level, description=cmds["draft"]["description"], params=cmds["draft"]["params"])(draft)
    if level == "draft":
        gw.on_approve("draft")(lambda payload: box.lay_down(payload))
    return gw
