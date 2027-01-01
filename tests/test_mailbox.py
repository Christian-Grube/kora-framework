"""A mailbox as a system (1.38): reads over IMAP without marking anything, writes drafts only, never sends."""
import email
import imaplib

import pytest

from kora import gateway, mailbox
from test_audit_193 import app, start  # noqa: F401  (fixture)
from test_docking import H, P, _key, ctx, dock  # noqa: F401

MAIL = """gateway: mail
type: mailbox
description: The mailbox of the office
host: imap.example.com
address: office@example.com
auth:
  type: basic
  user_env: MAIL_USER
  password_env: MAIL_PASSWORD
"""
RAW = (b"From: Dana <dana@example.com>\r\nTo: office@example.com\r\nSubject: Service B\r\nDate: Mon, 28 Dec 2026 10:00:00 +0000\r\n"
       b"Message-ID: <m1@example.com>\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nWhen can I bring my bike?\r\n")
HTML = (b"From: shop@example.com\r\nSubject: News\r\nDate: Tue, 29 Dec 2026 10:00:00 +0000\r\nContent-Type: text/html\r\n\r\n"
        b"<html><head><style>p{color:red}</style></head><body><p>Hello</p><script>alert(1)</script><p>Sale on Friday</p></body></html>")


class Server:
    """What a mail server would do, as far as the mailbox asks."""
    def __init__(self):
        self.said, self.appended, self.password = [], [], "right"
        self.boxes = {"INBOX": {7: RAW, 9: HTML}, "Entw&APw-rfe": {}, "Trash": {3: RAW}}
        self.flags = {"INBOX": "\\HasNoChildren", "Entw&APw-rfe": "\\Drafts", "Trash": "\\Trash"}

    def connect(self, host, port, timeout):
        self.said.append(("CONNECT", host, port))
        return Conn(self)


class Conn:
    def __init__(self, s):
        self.s, self.box, self.literal = s, None, None

    def login(self, user, password):
        if password != self.s.password:
            raise imaplib.IMAP4.error("LOGIN failed for user with password " + password)

    def logout(self):
        pass

    def list(self):
        return "OK", [f'({f}) "/" "{n}"'.encode() for n, f in self.s.flags.items()]

    def select(self, name, readonly=False):
        self.s.said.append(("SELECT", name, readonly))
        self.box = name.strip('"')
        return ("OK" if self.box in self.s.boxes else "NO"), [b""]

    def uid(self, cmd, *args):
        self.s.said.append((cmd, *args, self.literal))
        self.literal = None
        mails = self.s.boxes[self.box]
        if cmd == "SEARCH":
            return "OK", [b" ".join(str(u).encode() for u in sorted(mails))]
        out = []
        for u in args[0].split(","):
            if int(u) in mails:
                out += [(f"{u} (UID {u} FLAGS (\\Seen) BODY[] {{1}}".encode(), mails[int(u)]), b")"]
        return "OK", out

    def append(self, box, flags, when, raw):
        self.s.appended.append((box, flags, raw))
        return "OK", [b""]


@pytest.fixture
def box(monkeypatch):
    s = Server()
    monkeypatch.setattr(mailbox, "connect", s.connect)
    monkeypatch.setattr("kora.secretstore.resolves_badly", lambda url: None)
    return s


def enter(c, password="right"):
    for name, value in (("MAIL_USER", "office@example.com"), ("MAIL_PASSWORD", password)):
        assert c.post(f"{P}/systems/mail/secrets/{name}", json={"value": value}, headers=H("robin")).status_code == 200


def run(name, **kw):
    g, cmd = gateway.find(f"mail.{name}")
    return cmd.fn(ctx(), **kw)


def test_a_mailbox_is_docked_with_four_fixed_commands(app, box):
    c, k = app
    r = c.post(f"{P}/systems/check", json={"text": MAIL}, headers=H("robin")).json()
    assert r["ok"], r
    dock(c, MAIL)
    cat = gateway.BACKEND.catalog()
    assert {n: cat[n]["level"] for n in cat if n.startswith("mail.")} == {"mail.search": "read", "mail.read": "read", "mail.folders": "read", "mail.draft": "draft"}
    with pytest.raises(Exception, match="MAIL_USER"):
        run("folders")                                                # no credentials yet
    enter(c)
    assert [f["folder"] for f in run("folders")] == ["INBOX", "Entwürfe", "Trash"]
    t = c.post(f"{P}/systems/mail/test", headers=H("robin")).json()
    assert t["ok"] and "drafts go to Entwürfe" in t["steps"][1]["detail"], t


def test_reading_never_marks_and_leaves_trash_out(app, box):
    c, _ = app
    dock(c, MAIL); enter(c)
    r = run("search", query="bike", days=30)
    assert [m["id"] for m in r["mails"]] == ["INBOX:9", "INBOX:7"] and r["folders_searched"] == 1      # newest first, no trash, no drafts
    assert r["mails"][1]["subject"] == "Service B" and "text" not in r["mails"][1]
    m = run("read", id="INBOX:7")
    assert m["text"].strip() == "When can I bring my bike?" and m["from"] == "Dana <dana@example.com>"
    assert run("read", id="INBOX:9")["text"] == "Hello\nSale on Friday"                                  # no markup, no script
    assert all(x[2] is True for x in box.said if x[0] == "SELECT")                                       # opened read-only
    fetched = [x for x in box.said if x[0] == "FETCH"]
    assert fetched and all("BODY.PEEK" in x[2] for x in fetched)                                         # nothing is marked as read
    assert not box.appended


def test_a_value_cannot_start_a_command_of_its_own(app, box):
    c, _ = app
    dock(c, MAIL); enter(c)
    for bad in ({"query": 'x"\r\nA1 DELETE INBOX'}, {"folder": "INBOX\r\nA1 LOGOUT"}):
        with pytest.raises(Exception):
            run("search", **bad)
    with pytest.raises(ValueError):
        run("read", id="INBOX\r\nX:7")
    run("search", query="Grüße")
    s = [x for x in box.said if x[0] == "SEARCH"][-1]
    assert s[1:3] == ("CHARSET", "UTF-8") and s[-1] == "Grüße".encode()                                  # sent as a literal
    run("search", query='say "hi"')
    assert '"say \\"hi\\""' in [x for x in box.said if x[0] == "SEARCH"][-1]


def test_a_draft_waits_for_a_person_and_is_never_sent(app, box):
    c, _ = app
    dock(c, MAIL); enter(c)
    d = run("draft", to="dana@example.com", subject="Re: Service B", text="Thursday at ten.", reply_to="INBOX:7")
    assert d["summary"] == "Mail draft to dana@example.com: Re: Service B" and not box.appended          # nothing written yet
    g, cmd = gateway.find("mail.draft")
    out = cmd.apply(d["payload"])
    assert out == {"saved": True, "folder": "Entwürfe", "to": ["dana@example.com"], "subject": "Re: Service B", "sent": False}
    where, flags, raw = box.appended[0]
    m = email.message_from_bytes(raw)
    assert where == '"Entw&APw-rfe"' and flags == "(\\Draft)"
    assert m["From"] == "office@example.com" and m["To"] == "dana@example.com" and m["In-Reply-To"] == "<m1@example.com>"
    for bad in ({"to": "dana"}, {"to": "a@example.com\r\nBcc: x@example.com"}, {"subject": "a\r\nBcc: x@example.com"}, {"text": " "}):
        with pytest.raises(ValueError):
            run("draft", **{"to": "dana@example.com", "subject": "s", "text": "t", **bad})
    assert not hasattr(mailbox.Mailbox, "send") and "smtplib" not in open(mailbox.__file__).read()


def test_what_a_mailbox_may_not_say(app, box):
    c, _ = app
    check = lambda text: c.post(f"{P}/systems/check", json={"text": text}, headers=H("robin")).json()  # noqa: E731
    assert any("OAuth2" in p for p in check(MAIL.replace("type: basic", "type: oauth2"))["problems"])
    assert any(p.startswith("host") for p in check(MAIL.replace("imap.example.com", "169.254.169.254"))["problems"])
    assert any(p.startswith("host") for p in check(MAIL.replace("imap.example.com", "imap.example.com/x"))["problems"])
    assert any("commands" in p for p in check(MAIL + "commands:\n  delete: {path: /x}\n")["problems"])
    assert check(MAIL + "draft_level: act\n")["ok"]


def test_a_wrong_password_is_said_without_repeating_it(app, box):
    c, _ = app
    dock(c, MAIL); enter(c, "wrong-secret")
    t = c.post(f"{P}/systems/mail/test", headers=H("robin")).json()
    assert not t["ok"] and "refused the user name or the password" in t["steps"][0]["detail"] and "wrong-secret" not in str(t)


def test_folder_names_in_both_directions():
    assert mailbox.folder_name("Entw&APw-rfe") == "Entwürfe" and mailbox.folder_raw("Entwürfe") == "Entw&APw-rfe"
    assert mailbox.folder_raw("A & B") == "A &- B" and mailbox.folder_name("A &- B") == "A & B"
