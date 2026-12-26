"""1.31: skills over time. Every skill names an owner, skills nobody ran for long are named, and a proposal that
overlaps a skill in force needs a reason to be released."""
import sys, time
import pytest

from kora import schema, skilllife, skills as skills_mod
from test_audit_193 import ROOT, app  # noqa: F401  (fixture)


def start(tmp_path, monkeypatch, change=None):
    """The demo, changed before KORA starts."""
    import shutil
    from fastapi.testclient import TestClient
    home = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*"))
    if change:
        change(home)
    monkeypatch.setenv("KORA_HOME", str(home))
    monkeypatch.setenv("KORA_ENGINE", "offline")
    monkeypatch.setenv("KORA_OFFLINE_DELAY", "0")
    from kora import config, gateway
    gateway.REGISTRY.clear()
    from kora.runtime import Kora
    from kora.server import create_app
    k = Kora(config.load(home))
    return TestClient(create_app(k, start=True)), k

H = lambda user: {"X-KORA-User": user}
DAY = 86400
NEW = """---
name: price-list
description: Prices of products, for staff who answer customers.
owner: team-sales
model: haiku
permission: read
gateways:
  warehouse: [stock.list]
---
List the products asked for with their price.
"""
TWIN = """---
name: stock-count
description: Stock levels of products, what is low, how many of an item are left.
owner: team-warehouse
model: haiku
permission: read
gateways:
  warehouse: [stock.list, stock.get]
---
Answer stock questions.
"""


def propose(c, user, name, content):
    return c.post("/v1/library/proposals", json={"name": name, "content": content}, headers=H(user))


# ------------------------------------------------------------------ owner
def test_the_owner_is_read_from_the_front_matter():
    s = skills_mod.parse_text(NEW, "t")
    assert s.owner == "team-sales"
    assert skills_mod.parse_text(NEW.replace("owner: team-sales\n", ""), "t").owner == ""
    with pytest.raises(ValueError, match="owner must be text"):
        skills_mod.parse_text(NEW.replace("owner: team-sales", "owner: [a, b]"), "t")


def test_every_demo_skill_has_an_owner(app):
    c, k = app
    assert k.owner_warnings == [] and skilllife.without_owner(k.skills) == []


def without_owner(home, name="stock-keeper"):
    p = home / "skills" / name / "SKILL.md"
    p.write_text("\n".join(line for line in p.read_text().split("\n") if not line.startswith("owner:")))


def test_a_skill_without_owner_is_named(tmp_path, monkeypatch, capsys):
    c, k = start(tmp_path, monkeypatch, without_owner)
    try:
        assert k.owner_warnings == ["skill stock-keeper names no owner (owner: a person or team in its front matter)"]
        f = [x for x in k.watch.findings(fresh=True) if x["rule"] == "skill_without_owner"]
        assert [x["subject"] for x in f] == ["stock-keeper"] and f[0]["level"] == "info"
        conn = c.get("/v1/admin/connections", headers=H("robin")).json()
        assert next(s for s in conn["skills"] if s["name"] == "stock-keeper")["owner"] is None
        assert next(s for s in conn["skills"] if s["name"] == "sales-report")["owner"] == "team-finance"
    finally:
        k.stop()
    from kora import cli
    monkeypatch.setattr(sys, "argv", ["kora", "check"])
    try:
        cli.main()
    except SystemExit:
        pass
    assert "WARN skill stock-keeper names no owner" in capsys.readouterr().out


def test_required_refuses_to_start(tmp_path, monkeypatch):
    def change(home):
        without_owner(home)
        y = home / "kora.yaml"
        y.write_text(y.read_text() + "\nskill_library:\n  owner: required\n")
    with pytest.raises(RuntimeError, match="stock-keeper names no owner"):
        start(tmp_path, monkeypatch, change)


def test_required_refuses_a_proposal_without_owner(app):
    c, k = app
    k.cfg.skill_library["owner"] = "required"
    r = propose(c, "kim", "price-list", NEW.replace("owner: team-sales\n", ""))
    assert r.status_code == 422 and any("owner is missing" in p for p in r.json()["detail"]["problems"])
    assert propose(c, "kim", "price-list", NEW).status_code == 201


@pytest.mark.parametrize("lib, word", [({"owner": "maybe"}, "skill_library.owner"), ({"unused_days": -1}, "unused_days"),
                                       ({"unused_days": "90"}, "unused_days"), ({"unused_days": True}, "unused_days")])
def test_wrong_settings_are_refused(lib, word):
    with pytest.raises(ValueError, match=word):
        schema.kora_yaml({"company": "x", "skill_library": lib})
    schema.kora_yaml({"company": "x", "skill_library": {"owner": "required", "unused_days": 0}})


# ------------------------------------------------------------------ unused
def age(k, name, days):
    k.store.x("UPDATE skill_seen SET first=? WHERE name=?", (time.time() - days * DAY, name))


def ran(k, name, days_ago):
    k.store.x("INSERT INTO usage(day, kind, model, skill, requests, tokens_in, tokens_out) VALUES(?,?,?,?,1,1,1)",
              (time.strftime("%Y-%m-%d", time.gmtime(time.time() - days_ago * DAY)), "worker", "haiku", name))


def test_a_new_skill_is_not_unused(app):
    c, k = app
    v = skilllife.view(k)
    assert set(v) == set(k.skills) and not any(x["unused"] for x in v.values())
    assert all(x["first_seen"] for x in v.values())


def test_a_skill_nobody_ran_for_long_is_named(app):
    c, k = app
    for n in ("stock-keeper", "sales-report", "reorder-check"):
        age(k, n, 120)
    ran(k, "sales-report", 3)
    v = skilllife.view(k)
    assert v["stock-keeper"]["unused"] and v["stock-keeper"]["idle_days"] >= 119 and v["stock-keeper"]["last_used"] is None
    assert not v["sales-report"]["unused"] and v["sales-report"]["idle_days"] <= 4
    assert not v["reorder-check"]["unused"] and v["reorder-check"]["scheduled"]       # a pre-check that finds nothing is its job
    f = [x for x in k.watch.findings(fresh=True) if x["rule"] == "skill_unused"]
    assert [x["subject"] for x in f] == ["stock-keeper"] and "staff" in f[0]["text"] and "Pause or remove" in f[0]["text"]
    row = c.get("/v1/library/skills/stock-keeper", headers=H("kim")).json()
    assert row["life"]["unused"] and row["life"]["owner"] == "team-warehouse"
    conn = c.get("/v1/admin/connections", headers=H("robin")).json()
    assert next(s for s in conn["skills"] if s["name"] == "stock-keeper")["unused"] is True


def test_an_old_run_counts_from_its_day(app):
    c, k = app
    age(k, "stock-keeper", 300)
    ran(k, "stock-keeper", 100)
    v = skilllife.view(k)["stock-keeper"]
    assert v["unused"] and 99 <= v["idle_days"] <= 101


def test_unused_days_set_the_limit_and_0_switches_it_off(app):
    c, k = app
    age(k, "stock-keeper", 40)
    assert not skilllife.view(k)["stock-keeper"]["unused"]
    k.cfg.skill_library["unused_days"] = 30
    assert skilllife.view(k)["stock-keeper"]["unused"]
    k.cfg.skill_library["unused_days"] = 0
    assert not skilllife.view(k)["stock-keeper"]["unused"]


def test_the_first_day_is_kept(app):
    c, k = app
    age(k, "stock-keeper", 50)
    skilllife.note_seen(k.store, k.skills)
    k.library.refresh(force=True)
    assert skilllife.view(k)["stock-keeper"]["idle_days"] >= 49


# ------------------------------------------------------------------ overlap
def test_a_proposal_that_overlaps_needs_a_reason(app):
    c, k = app
    p = propose(c, "kim", "stock-count", TWIN).json()
    assert p["overlaps"] and "stock-keeper" in p["overlaps"][0]
    shown = next(x for x in c.get("/v1/library/proposals", headers=H("lee")).json() if x["id"] == p["id"])
    assert shown["overlaps"] == p["overlaps"]
    r = c.post(f"/v1/library/proposals/{p['id']}/approve", headers=H("lee"))
    assert r.status_code == 422 and "overlaps 1 skill" in r.json()["detail"]["message"]
    ok = c.post(f"/v1/library/proposals/{p['id']}/approve", json={"note": "counts in the second warehouse"}, headers=H("lee"))
    assert ok.status_code == 200
    import json
    a = k.store.q("SELECT detail FROM audit WHERE kind='skill.released' AND skill='stock-count'")
    assert a and json.loads(a[0]["detail"])["overlaps"] == ["stock-keeper"]


def test_a_distinct_proposal_has_no_overlap(app):
    c, k = app
    p = propose(c, "kim", "price-list", NEW).json()
    assert p["overlaps"] == []
