"""Setting KORA up from an MCP client (1.41): skills, test cases and systems are proposed; people release."""
import json

import pytest

from kora import mcp_server
from kora.docking import TEMPLATES
from test_audit_193 import app  # noqa: F401  (fixture)


class Through:
    """The MCP server talks to the API over HTTP; here it talks to the test client, as one demo user."""
    def __init__(self, client, user):
        self.c, self.h = client, {"X-KORA-User": user}

    def __enter__(self): return self
    def __exit__(self, *a): return False
    def get(self, path, **kw): return self.c.get(path, headers=self.h, **kw)
    def post(self, path, **kw): return self.c.post(path, headers=self.h, **kw)


def as_user(monkeypatch, client, user):
    monkeypatch.setattr(mcp_server, "_client", lambda: Through(client, user))


def test_a_skill_is_checked_and_proposed_and_waits_for_a_person(app, monkeypatch):
    c, k = app
    as_user(monkeypatch, c, "kim")
    o = json.loads(mcp_server.call("setup_options", {}))
    assert o["models"] and o["systems"]
    text = "---\nname: stock-note\ndescription: Says how much of a product is in stock.\nmodel: haiku\npermission: read\ngateways:\n  warehouse: [stock.list]\n---\nAnswer briefly.\n"
    assert json.loads(mcp_server.call("skill_check", {"name": "stock-note", "content": text}))["problems"] == []
    bad = json.loads(mcp_server.call("skill_check", {"name": "stock-note", "content": text.replace("stock.list", "stock.nothing")}))
    assert bad["problems"]
    p = json.loads(mcp_server.call("skill_propose", {"name": "stock-note", "content": text, "note": "from an MCP client"}))
    assert p["name"] == "stock-note" and "stock-note" not in k.skills                 # nothing applies before a release
    assert any(x["name"] == "stock-note" for x in json.loads(mcp_server.call("skill_proposals", {})))
    assert "stock-keeper" in mcp_server.call("skills", {})
    as_user(monkeypatch, c, "alex")                                                   # the rights of the caller apply
    with pytest.raises(mcp_server.Refused, match="403"):
        mcp_server.call("skill_propose", {"name": "stock-note", "content": text})
    with pytest.raises(mcp_server.Refused, match="valid name"):
        mcp_server.call("skills", {"name": "../admin/users"})


def test_a_system_is_proposed_and_never_docked_from_outside(app, monkeypatch):
    c, k = app
    k.docking.four_eyes = lambda: False                 # even where one person alone may dock: a proposal waits
    as_user(monkeypatch, c, "robin")
    text = next(t["text"] for t in TEMPLATES if t["id"] == "rest-key")
    seen = json.loads(mcp_server.call("system_check", {"text": text}))
    assert seen["ok"] and seen["commands"]
    p = json.loads(mcp_server.call("system_propose", {"text": text}))
    assert p["status"] == "pending"
    view = json.loads(mcp_server.call("systems", {}))
    assert [w for w in view["waiting"] if w["id"] == p["change"]] and all(g["name"] != p["name"] for g in view["systems"])
    assert any("gateway: crm" in e["text"] for e in view["examples"])
    as_user(monkeypatch, c, "alex")
    with pytest.raises(mcp_server.Refused, match="403"):
        mcp_server.call("system_propose", {"text": text})


def test_no_tool_takes_a_secret():
    names = {t["name"] for t in mcp_server.TOOLS}
    assert {"skill_propose", "system_propose", "skill_cases", "setup_options"} <= names
    assert not [n for n in names if "secret" in n or "key" in n or "token" in n]
    assert "never holds their values" in next(t for t in mcp_server.TOOLS if t["name"] == "system_propose")["description"]
