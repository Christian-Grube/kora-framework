"""Rights in the dashboard and the skill library (1.10)."""
import json, time
import pytest

from test_audit_193 import QUOTE, app, ask, pending, start  # noqa: F401  (fixture)

H = lambda user: {"X-KORA-User": user}
NEW = """---
name: price-list
description: Prices of products, for staff who answer customers.
model: haiku
permission: read
gateways:
  warehouse: [stock.list]
---
List the products asked for with their price.
"""


def propose(c, user, name="price-list", content=NEW, **kw):
    return c.post("/v1/library/proposals", json={"name": name, "content": content, **kw}, headers=H(user))


# ---------------------------------------------------------------- rights
def test_roles_carry_the_new_rights(app):
    c, k = app
    me = lambda u: c.get("/v1/me", headers=H(u)).json()
    assert me("alex")["skill_library"] is None and not me("alex")["monitor"]
    assert me("kim")["skill_library"] == "edit" and not me("kim")["admin"]
    assert me("lee")["monitor"] and not me("lee")["admin"]
    assert me("robin")["admin"] and me("robin")["monitor"] and me("robin")["skill_library"] == "view"


def test_wrong_right_values_stop_the_start():
    from kora import schema
    for spec, word in (({"skill_library": "write"}, "skill_library"), ({"approver": "yes"}, "approver"),
                       ({"monitor": "all"}, "monitor"), ({"approver": []}, "approver")):
        with pytest.raises(ValueError, match=word):
            schema.roles_yaml({"roles": {"r": spec}})
    schema.roles_yaml({"roles": {"r": {"approver": ["quote-writer"], "monitor": True, "skill_library": "manage"}}})


def test_an_approver_for_some_skills_sees_and_decides_only_those(app):
    c, k = app
    k.cfg.roles["sales-lead"] = {"approver": ["quote-writer"], "skills": []}
    k.cfg.roles["mail-lead"] = {"approver": ["customer-mail"], "skills": []}
    k.cfg.mapping.update({"G-Sales-Lead": ["sales-lead"], "G-Mail-Lead": ["mail-lead"]})
    k.cfg.dev_users.update({"pia": {"groups": ["G-Sales-Lead"]}, "mo": {"groups": ["G-Mail-Lead"]}})
    ask(c, "sam", QUOTE)
    aid = pending(c)[0]["id"]
    assert [a["id"] for a in c.get("/v1/approvals", headers=H("pia")).json()] == [aid]
    assert c.get("/v1/approvals", headers=H("mo")).json() == []
    assert c.get(f"/v1/approvals/{aid}", headers=H("mo")).status_code == 404
    assert c.post(f"/v1/approvals/{aid}/approve", headers=H("mo")).status_code == 404
    assert [a["id"] for a in c.get("/api/status", headers=H("pia")).json()["approvals"]] == [aid]
    assert c.get("/api/status", headers=H("mo")).json()["approvals"] == []
    r = c.post(f"/v1/approvals/{aid}/approve", headers=H("pia"))
    assert r.status_code == 200 and r.json()["status"] == "applied"


def test_the_monitor_right_sees_load_without_names_or_text(tmp_path, monkeypatch):
    c, k = start(tmp_path, monkeypatch, keep=True)
    try:
        ask(c, "alex", "stock of ZQSECRET lamps")
        ask(c, "sam", QUOTE)
        s = c.get("/api/status", headers=H("lee")).json()
        text = json.dumps(s)
        assert s["view"] == "all" and s["recent"] and "ZQSECRET" not in text and "Bayside" not in text
        assert all(r["user"] == "" for r in s["recent"]) and all(a["user"] == "" for a in s["approvals"])
        assert {r["skill"] for r in s["recent"]} >= {"stock-keeper", "quote-writer"}
        assert c.get("/v1/admin/audit", headers=H("lee")).status_code == 403
        assert c.get("/v1/admin/schedule", headers=H("lee")).status_code == 403
        robin = c.get("/api/status", headers=H("robin")).json()
        assert {r["user"] for r in robin["recent"]} >= {"alex", "sam"}          # admins see who
        assert c.get("/api/status", headers=H("alex")).json()["view"] == "own"
    finally:
        k.stop()


# ---------------------------------------------------------------- library: who sees what
def test_everyone_sees_their_own_skills_and_the_library_right_sees_all(app):
    c, k = app
    own = c.get("/v1/library/skills", headers=H("alex")).json()
    assert {s["name"] for s in own} == {"stock-keeper", "customer-mail"} and "commands" not in own[0]
    everything = c.get("/v1/library/skills", headers=H("kim")).json()
    assert len(everything) == len(k.skills)
    s = next(x for x in everything if x["name"] == "quote-writer")
    assert s["source"] == "file" and "sales" in s["roles"] and any(cmd["level"] == "draft" for cmd in s["commands"])
    one = c.get("/v1/library/skills/quote-writer", headers=H("kim")).json()
    assert one["content"].startswith("---") and one["versions"] == []
    assert c.get("/v1/library/skills/quote-writer", headers=H("alex")).status_code == 404
    assert "content" not in c.get("/v1/library/skills/stock-keeper", headers=H("alex")).json()
    assert c.get("/v1/library/proposals", headers=H("alex")).status_code == 403


def test_only_the_edit_right_proposes_and_only_manage_pauses(app):
    c, k = app
    k.cfg.roles["skill-viewer"] = {"skill_library": "view", "skills": []}
    k.cfg.roles["skill-manager"] = {"skill_library": "manage", "skills": []}
    k.cfg.mapping.update({"G-View": ["skill-viewer"], "G-Manage": ["skill-manager"]})
    k.cfg.dev_users.update({"vic": {"groups": ["G-View"]}, "max": {"groups": ["G-Manage"]}})
    for user in ("alex", "robin", "vic", "max"):
        assert propose(c, user).status_code == 403, user
    for user in ("alex", "robin", "vic"):
        assert c.post("/v1/library/skills/stock-keeper/pause", headers=H(user)).status_code == 403, user
    assert c.post("/v1/library/skills/stock-keeper/pause", headers=H("max")).status_code == 200
    assert c.get("/v1/library/skills", headers=H("vic")).status_code == 200


# ---------------------------------------------------------------- library: four eyes
def test_a_new_skill_works_after_a_second_person_released_it(app):
    c, k = app
    r = propose(c, "kim", note="for the service desk")
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["status"] == "proposed" and p["changes"]["new"] and p["changes"]["wider"]
    assert p["changes"]["commands_added"] == [{"command": "warehouse.stock.list", "level": "read"}]
    assert "price-list" not in k.skills                                 # nothing changes for workers yet
    own = c.post(f"/v1/library/proposals/{p['id']}/approve", headers=H("kim"))
    assert own.status_code == 403 and "four-eyes" in own.json()["detail"]
    assert c.post(f"/v1/library/proposals/{p['id']}/approve", headers=H("robin")).status_code == 403   # an admin is no editor
    ok = c.post(f"/v1/library/proposals/{p['id']}/approve", json={"note": "fine"}, headers=H("lee"))
    assert ok.status_code == 200 and ok.json()["status"] == "active", ok.text
    assert k.skills["price-list"].version == 1
    s = c.get("/v1/library/skills/price-list", headers=H("kim")).json()
    assert s["source"] == "library" and s["roles"] == [] and s["released_by"] == "lee"
    k.cfg.roles["staff"]["skills"].append("price-list")                 # usable only once a role names it
    try:
        assert "price-list" in {x["name"] for x in c.get("/v1/skills", headers=H("alex")).json()}
    finally:
        k.cfg.roles["staff"]["skills"].remove("price-list")
    kinds = [x["kind"] for x in k.store.q("SELECT kind FROM audit WHERE kind LIKE 'skill.%' ORDER BY id")]
    assert kinds == ["skill.proposed", "skill.released"]
    assert NEW.split("---")[2].strip() not in json.dumps(k.store.q("SELECT detail FROM audit WHERE kind LIKE 'skill.%'"))


def test_a_single_maintainer_can_switch_four_eyes_off(app):
    c, k = app
    k.cfg.skill_library["four_eyes"] = False
    p = propose(c, "kim").json()
    assert c.post(f"/v1/library/proposals/{p['id']}/approve", headers=H("kim")).status_code == 200


def test_a_change_to_a_file_skill_and_its_removal(app):
    c, k = app
    old = c.get("/v1/library/skills/stock-keeper", headers=H("kim")).json()["content"]
    wider = old.replace("permission: read", "permission: draft").replace("warehouse: [stock.list, stock.get]",
                                                                         "warehouse: [stock.list, stock.get]\n  mailbox: [reply.draft]")
    p = propose(c, "kim", "stock-keeper", wider).json()
    assert p["changes"]["permission"] == ["read", "draft"] and p["changes"]["wider"]
    assert p["changes"]["commands_added"] == [{"command": "mailbox.reply.draft", "level": "draft"}]
    assert p["current"] == old
    assert propose(c, "lee", "stock-keeper", wider).status_code == 409           # one open proposal per skill
    assert c.post(f"/v1/library/proposals/{p['id']}/approve", headers=H("lee")).status_code == 200
    assert k.skills["stock-keeper"].permission == "draft" and "mailbox.reply.draft" in k.skills["stock-keeper"].gateway_commands
    gone = propose(c, "lee", "stock-keeper", None, action="remove").json()
    assert gone["changes"]["removes"] is True or gone["action"] == "remove"
    assert c.post(f"/v1/library/proposals/{gone['id']}/approve", headers=H("kim")).status_code == 200
    assert k.skills["stock-keeper"].permission == "read"                         # the file version applies again
    st = [v["status"] for v in c.get("/v1/library/skills/stock-keeper", headers=H("kim")).json()["versions"]]
    assert st == ["removed", "replaced"]


def test_a_skill_text_that_does_not_fit_is_refused_with_reasons(app):
    c, k = app
    bad = NEW.replace("stock.list", "stock.lists").replace("model: haiku", "model: gpt-9").replace("permission: read", "permission: admin")
    r = propose(c, "kim", content=bad)
    assert r.status_code == 422
    problems = " | ".join(r.json()["detail"]["problems"])
    assert "stock.lists" in problems and "did you mean" in problems and "gpt-9" in problems and "permission" in problems
    for name, content, word in (("Price List", NEW, "name"), ("other-name", NEW, "front matter"), ("price-list", "no front matter", "front matter"),
                                ("price-list", NEW.replace("description: Prices of products, for staff who answer customers.\n", ""), "description"),
                                ("price-list", NEW.replace("permission: read", "permision: read"), "permision")):
        r = propose(c, "kim", name, content)
        assert r.status_code == 422 and word in json.dumps(r.json()), (name, r.text)
    chk = c.post("/v1/library/proposals/check", json={"name": "price-list", "content": NEW}, headers=H("kim")).json()
    assert chk["problems"] == [] and chk["changes"]["new"]
    assert k.store.q("SELECT id FROM skill_versions") == []


def test_reject_and_withdraw_change_nothing(app):
    c, k = app
    p = propose(c, "kim").json()
    assert c.post(f"/v1/library/proposals/{p['id']}/withdraw", headers=H("lee")).status_code == 403
    assert c.post(f"/v1/library/proposals/{p['id']}/reject", json={"note": "too wide"}, headers=H("lee")).json()["status"] == "rejected"
    assert c.post(f"/v1/library/proposals/{p['id']}/approve", headers=H("lee")).status_code == 409
    p = propose(c, "kim").json()
    assert c.post(f"/v1/library/proposals/{p['id']}/withdraw", headers=H("kim")).json()["status"] == "withdrawn"
    assert "price-list" not in k.skills and c.get("/v1/library/proposals", headers=H("kim")).json() == []


def test_a_library_skill_a_role_names_cannot_be_removed(app):
    c, k = app
    k.cfg.skill_library["four_eyes"] = False
    p = propose(c, "kim").json()
    c.post(f"/v1/library/proposals/{p['id']}/approve", headers=H("kim"))
    k.cfg.roles["staff"]["skills"].append("price-list")
    try:
        r = propose(c, "kim", "price-list", None, action="remove")
        assert r.status_code == 409 and "staff" in json.dumps(r.json())
    finally:
        k.cfg.roles["staff"]["skills"].remove("price-list")
    assert propose(c, "kim", "price-list", None, action="remove").status_code == 201
    assert propose(c, "lee", "stock-keeper", None, action="remove").status_code == 404   # a file skill has nothing to remove


# ---------------------------------------------------------------- library: pause
def test_a_paused_skill_starts_no_jobs_until_it_is_resumed(app):
    c, k = app
    assert c.post("/v1/library/skills/stock-keeper/pause", json={"note": "wrong numbers"}, headers=H("kim")).status_code == 200
    d = ask(c, "alex", "stock").json()
    assert [j["status"] for j in d["jobs"]] in ([], ["rejected"]), d
    s = c.get("/v1/library/skills/stock-keeper", headers=H("kim")).json()
    assert s["paused"] and s["paused_by"] == "kim" and s["pause_note"] == "wrong numbers"
    assert next(x for x in c.get("/v1/library/skills", headers=H("alex")).json() if x["name"] == "stock-keeper")["paused"]
    assert c.post("/v1/library/skills/stock-keeper/resume", headers=H("kim")).status_code == 200
    d = ask(c, "alex", "stock").json()
    assert [j["status"] for j in d["jobs"]] == ["done"]
    assert c.post("/v1/library/skills/nope/pause", headers=H("kim")).status_code == 404


def test_another_instance_picks_up_releases_and_pauses(tmp_path, monkeypatch):
    c, k = start(tmp_path, monkeypatch)
    from kora import config
    from kora.runtime import Kora
    other = Kora(config.load(tmp_path / "demo"))            # same database, as a second instance would have
    try:
        k.cfg.skill_library["four_eyes"] = False
        p = propose(c, "kim").json()
        c.post(f"/v1/library/proposals/{p['id']}/approve", headers=H("kim"))
        c.post("/v1/library/skills/stock-keeper/pause", headers=H("kim"))
        assert "price-list" not in other.skills
        assert other.library.refresh() is True
        assert "price-list" in other.skills and "stock-keeper" in other.access.paused
        assert other.library.refresh() is False
    finally:
        k.stop(); other.stop()


def test_a_library_version_that_no_longer_fits_falls_back_to_the_file(app):
    c, k = app
    k.cfg.skill_library["four_eyes"] = False
    old = c.get("/v1/library/skills/stock-keeper", headers=H("kim")).json()["content"]
    p = propose(c, "kim", "stock-keeper", old.replace("model: haiku", "model: sonnet")).json()
    c.post(f"/v1/library/proposals/{p['id']}/approve", headers=H("kim"))
    assert k.skills["stock-keeper"].model == "sonnet"
    k.store.x("UPDATE skill_versions SET content=? WHERE id=?", (old.replace("stock.get", "stock.gone"), p["id"]))   # a gateway lost a command
    k.library.refresh(force=True)
    assert k.skills["stock-keeper"].model == "haiku"
    s = c.get("/v1/library/skills/stock-keeper", headers=H("kim")).json()
    assert s["source"] == "file" and "stock.gone" in s["broken"]
