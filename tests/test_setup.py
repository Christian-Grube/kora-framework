"""The set-up assistant (1.37): an empty project folder, and what an administrator sets in the dashboard instead of
in files: company, budget, roles, knowledge, a first skill. Files stay the stronger side."""
import io, json, shutil, zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).parent.parent
PW = "correct horse battery staple"
BASE = "http://localhost"


def boot(home, monkeypatch):
    monkeypatch.setenv("KORA_HOME", str(home))
    monkeypatch.setenv("KORA_ENGINE", "offline")
    monkeypatch.setenv("KORA_OFFLINE_DELAY", "0")
    monkeypatch.setenv("KORA_SECRET_KEY", "k" * 40)
    from kora import accounts, config, gateway
    monkeypatch.setattr(accounts, "SCRYPT_N", 2 ** 14)
    gateway.REGISTRY.clear()
    from kora.runtime import Kora
    from kora.server import create_app
    k = Kora(config.load(home))
    return k, create_app(k, start=False)


@pytest.fixture
def empty(tmp_path, monkeypatch):
    """A project the assistant sets up: the file KORA writes into an empty folder, and one system to bind skills to."""
    from kora import config
    home = tmp_path / "company"
    assert config.init_home(home) is True
    (home / "kora.yaml").write_text((home / "kora.yaml").read_text() + "  mfa: optional\n")
    shutil.copytree(ROOT / "demo" / "gateways", home / "gateways")
    k, app = boot(home, monkeypatch)
    yield k, app
    k.store.close()


@pytest.fixture
def filed(tmp_path, monkeypatch):
    """A project that runs from files: the demo, with KORA's own users."""
    home = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*"))
    y = home / "kora.yaml"
    y.write_text(y.read_text().replace("  mode: dev  ", "  mode: local\n  mfa: optional\n  # "))
    k, app = boot(home, monkeypatch)
    yield k, app
    k.store.close()


def sign_in(app, user):
    c = TestClient(app, base_url=BASE)
    r = c.post("/auth/login", json={"user": user, "password": PW})
    assert r.status_code == 200, r.text
    c.headers["X-KORA-CSRF"] = r.json()["csrf"]
    return c


def admin(k, app, name="robin", roles=("admin",)):
    k.accounts.create(None, name, roles=list(roles), password=PW)
    return sign_in(app, name)


def audit(k, kind):
    return [json.loads(r["detail"]) for r in k.store.q("SELECT detail FROM audit WHERE kind=? ORDER BY id", (kind,))]


# ---------------------------------------------------------------------- the empty project
def test_an_empty_folder_gets_the_smallest_project_once(tmp_path, monkeypatch):
    from kora import config
    home = tmp_path / "new"
    with pytest.raises(ValueError):
        config.load(home)                                   # nothing is written unless asked for
    assert not (home / "kora.yaml").exists()
    monkeypatch.setenv("KORA_INIT", "1")
    cfg = config.load(home)
    assert cfg.setup == "assistant" and cfg.auth["mode"] == "local" and "setup" in cfg.file_keys
    text = (home / "kora.yaml").read_text()
    (home / "kora.yaml").write_text(text.replace("setup: assistant\n", "company: Kept\n"))
    assert config.init_home(home) is False                  # a file that is there is never touched
    assert config.load(home).company == "Kept" and config.load(home).setup == ""


def test_setup_and_timezone_are_checked_in_kora_yaml(tmp_path):
    from kora import schema
    assert schema.kora_yaml({"setup": "assistant", "timezone": "Europe/Berlin"})["timezone"] == "Europe/Berlin"
    for bad in ({"setup": "wizard"}, {"timezone": "Mars/Olympus"}):
        with pytest.raises(ValueError):
            schema.kora_yaml(bad)


def test_the_first_administrator_of_an_empty_project_gets_the_seeded_role(empty, caplog):
    k, app = empty
    c = TestClient(app, base_url=BASE)
    assert c.get("/auth/mode").json()["assistant"] is True
    assert k.cfg.roles == {"admin": k.cfg.roles["admin"]} and k.cfg.roles["admin"]["admin"] is True
    with caplog.at_level("WARNING"):
        k.start(); k.stop()
    code = caplog.text.split("once): ")[1].split()[0]
    r = c.post("/auth/setup", json={"code": code, "user": "robin", "password": PW})
    assert r.status_code == 200, r.text
    c.headers["X-KORA-CSRF"] = r.json()["csrf"]
    me = c.get("/api/whoami").json()
    assert me["roles"] == ["admin"] and me["admin"] is True
    s = c.get("/v1/setup").json()
    assert s["assistant"] and s["open"] and not s["finished"]
    assert [x["id"] for x in s["steps"]] == ["company", "model", "systems", "knowledge", "skills", "people", "question"]
    assert {x["id"]: x["state"] for x in s["steps"]}["company"] == "open"


def test_a_project_with_its_own_files_does_not_open_the_assistant(filed):
    k, app = filed
    c = admin(k, app, roles=("kora-admin",))
    assert TestClient(app, base_url=BASE).get("/auth/mode").json()["assistant"] is False
    s = c.get("/v1/setup").json()
    assert s["assistant"] is False and s["open"] is False
    assert s["locked"]["company"] and s["locked"]["roles"] and s["locked"]["budget"]


# ---------------------------------------------------------------------- company
def test_company_is_set_in_the_dashboard_and_applies_at_once(empty):
    k, app = empty
    c = admin(k, app)
    r = c.put("/v1/setup/company", json={"company": "Totally Rad Trading Co.", "installation": "rad", "language": "de",
                                          "timezone": "Europe/Berlin"})
    assert r.status_code == 200, r.text
    assert (k.cfg.company, k.cfg.installation, k.cfg.language, k.cfg.timezone) == ("Totally Rad Trading Co.", "rad", "de", "Europe/Berlin")
    assert r.json()["single"] is False
    a = audit(k, "setup.company.saved")[-1]
    assert a["changed"] == ["company", "installation", "language", "timezone"] and "Totally" not in json.dumps(a)
    for bad in ({"timezone": "Mars/Olympus"}, {"language": "klingon"}, {"installation": "Has Spaces"}, {"company": ""},
                {"company": "x" * 200}, {"single": "yes"}):
        assert c.put("/v1/setup/company", json=bad).status_code == 400, bad
    assert c.put("/v1/setup/company", json={"company": "Totally Rad Trading Co."}).status_code == 409      # nothing changes
    assert {x["id"]: x["state"] for x in c.get("/v1/setup").json()["steps"]}["company"] == "done"


def test_what_kora_yaml_names_is_not_changed_in_the_dashboard(filed):
    k, app = filed
    c = admin(k, app, roles=("kora-admin",))
    before = k.cfg.company
    assert c.put("/v1/setup/company", json={"company": "Another"}).status_code == 409
    assert c.put("/v1/setup/budget", json={"month": 5}).status_code == 409
    assert c.put("/v1/admin/roles", json={"roles": {"x": {"admin": True}}}).status_code == 409
    assert k.cfg.company == before
    r = c.put("/v1/setup/company", json={"timezone": "Asia/Tokyo"})          # the demo names no time zone
    assert r.status_code == 200 and k.cfg.timezone == "Asia/Tokyo" and k.cfg.company == before


def test_one_person_alone_can_switch_the_second_person_off_two_cannot(empty):
    k, app = empty
    c = admin(k, app)
    assert k.docking.four_eyes() and k.library.four_eyes and not k.cfg.approvals.get("self_approval")
    assert c.put("/v1/setup/company", json={"single": True}).status_code == 200
    assert not k.docking.four_eyes() and not k.library.four_eyes and k.cfg.approvals["self_approval"] is True
    assert audit(k, "setup.company.saved")[-1]["single"] is True
    assert c.put("/v1/setup/company", json={"single": False}).status_code == 200      # back on: always possible
    assert k.docking.four_eyes() and k.library.four_eyes
    k.accounts.create(None, "sam", roles=["admin"], password=PW)
    r = c.put("/v1/setup/company", json={"single": True})
    assert r.status_code == 409 and "2 users" in r.json()["detail"]
    assert k.docking.four_eyes()


def test_a_key_or_token_does_not_set_anything(empty):
    k, app = empty
    c = admin(k, app)
    token = c.post("/auth/tokens", json={"name": "script", "days": 30}).json()["token"]
    t = TestClient(app, base_url=BASE, headers={"Authorization": f"Bearer {token}"})
    assert t.get("/v1/setup").status_code == 200
    for call in (lambda: t.put("/v1/setup/company", json={"company": "X"}), lambda: t.put("/v1/setup/budget", json={"month": 5}),
                 lambda: t.put("/v1/admin/roles", json={"roles": {}}), lambda: t.put("/v1/admin/knowledge/rules.md", json={"text": "x"}),
                 lambda: t.post("/v1/setup/steps/company", json={}), lambda: t.get("/v1/setup/export")):
        assert call().status_code == 403
    k.accounts.create(None, "pat", roles=[], password=PW)
    assert sign_in(app, "pat").get("/v1/setup").status_code == 403


# ---------------------------------------------------------------------- budget
def test_a_budget_with_a_hard_limit_needs_the_prices(empty):
    k, app = empty
    c = admin(k, app)
    r = c.put("/v1/setup/budget", json={"month": 50, "currency": "eur", "at_limit": "stop"})
    assert r.status_code == 400 and "prices" in r.json()["detail"]
    assert not k.cfg.budget
    body = {"month": 50, "currency": "eur", "at_limit": "stop", "prices": {"sonnet": {"in": 2, "out": 10}}}
    r = c.put("/v1/setup/budget", json=body)
    assert r.status_code == 200, r.text
    assert k.cfg.budget == {**body, "currency": "EUR"} and r.json()["at_limit"] == "stop"
    assert k.usage(1)["budget"]["month"] == 50
    assert c.put("/v1/setup/budget", json={"month": -1}).status_code == 400
    assert c.put("/v1/setup/budget", json={}).status_code == 200 and not k.cfg.budget          # removed again


def test_the_budget_brings_the_list_prices_of_the_models_it_proposes(empty):
    """1.37.3: nobody types a price list; the models KORA starts with are in its own."""
    from kora import pricelist
    k, app = empty
    b = admin(k, app).get("/v1/setup").json()["budget"]
    priced = {m["id"]: m for m in b["list"]["models"]}
    assert b["list"]["currency"] == "USD" and b["list"]["as_of"] == pricelist.AS_OF
    assert all(k.cfg.model_id(a) in priced for a in b["models"])
    for provider in ("anthropic", "openai"):
        for tier in ("light", "strong"):
            assert [m for m in b["list"]["models"] if m["provider"] == provider and m.get("tier") == tier and m.get("first")], (provider, tier)
    assert all(m["in"] >= 0 and m["out"] >= m["in"] for m in b["list"]["models"])


def test_a_price_follows_the_model_behind_its_name(empty):
    """1.39: sonnet becomes another model. A list price follows it; a price set by hand stays and is named."""
    k, app = empty
    c = admin(k, app)
    assert c.put("/v1/setup/company", json={"single": True}).status_code == 200      # one person: a change applies at once
    prices = {"sonnet": {"in": 2, "out": 10}, "haiku": {"in": 0.07, "out": 0.4}}
    assert c.put("/v1/setup/budget", json={"month": 50, "currency": "USD", "at_limit": "stop", "prices": prices}).status_code == 200
    models = {"sonnet": {"engine": "anthropic", "id": "claude-opus-5-6", "quality": "strong"},
              "haiku": {"engine": "anthropic", "id": "claude-sonnet-5-6", "quality": "light"}}
    r = c.post("/v1/admin/connections/models", json={"models": models, "orchestrator_model": None})
    assert r.status_code in (200, 201), r.text
    got = r.json()["prices"]
    assert got["followed"] == [{"model": "sonnet", "id": "claude-opus-5-6", "in": 4.0, "out": 20.0}] and got["look"] == ["haiku"]
    assert k.cfg.budget["prices"] == {"sonnet": {"in": 4.0, "out": 20.0}, "haiku": {"in": 0.07, "out": 0.4}}
    assert any(a["kind"] == "setup.budget.repriced" for a in c.get("/v1/admin/audit?limit=20").json())
    models["sonnet"]["id"] = "some-model-nobody-lists"                   # no list price: nothing is guessed
    r = c.post("/v1/admin/connections/models", json={"models": models, "orchestrator_model": None})
    assert r.json()["prices"] == {"followed": [], "look": ["sonnet"], "currency": "USD"} and k.cfg.budget["prices"]["sonnet"] == {"in": 4.0, "out": 20.0}


def test_a_renamed_model_answers_to_its_earlier_name(empty):
    """1.39.1: sonnet is renamed to opus. Who still writes sonnet keeps running; lists, price and usage show opus."""
    k, app = empty
    c = admin(k, app)
    assert c.put("/v1/setup/company", json={"single": True}).status_code == 200
    spec = {"engine": "anthropic", "id": "claude-opus-5-6", "quality": "strong"}
    assert c.post("/v1/admin/connections/models", json={"models": {"sonnet": spec}, "orchestrator_model": None}).status_code in (200, 201)
    assert c.put("/v1/setup/budget", json={"month": 50, "currency": "USD", "at_limit": "stop", "prices": {"sonnet": {"in": 4, "out": 20}}}).status_code == 200
    r = c.post("/v1/admin/connections/models", json={"models": {"opus": {**spec, "formerly": ["sonnet"]}}, "orchestrator_model": None})
    assert r.status_code in (200, 201), r.text
    assert k.cfg.model_aka == {"sonnet": "opus"} and k.cfg.model_id("sonnet") == "claude-opus-5-6"
    assert "formerly" not in k.cfg.model_spec("opus") and "sonnet" not in k.cfg.listed()
    names = [m["model"] for m in c.get("/v1/admin/connections").json()["ai"]["models"]]
    assert "opus" in names and "sonnet" not in names
    assert k.cfg.budget["prices"] == {"opus": {"in": 4, "out": 20}}              # the price went with the name
    k._count("worker", "sonnet", "some-skill", type("R", (), {"tokens_in": 1000, "tokens_out": 100})())
    used = {m["model"]: m for m in k.usage(1)["models"]}
    assert "sonnet" not in used and used["opus"]["cost"] > 0
    bad = c.post("/v1/admin/connections/models", json={"models": {"opus": {**spec, "formerly": ["haiku two"]}}, "orchestrator_model": None})
    assert bad.status_code == 400 and "formerly" in bad.text
    twice = c.post("/v1/admin/connections/models", json={"models": {"opus": {**spec, "formerly": ["sonnet"]}, "sonnet": spec}, "orchestrator_model": None})
    assert twice.status_code == 400 and "another model" in twice.text


# ---------------------------------------------------------------------- roles
ROLES = {"admin": {"admin": True, "monitor": True, "approver": True, "skill_library": "owner", "connections": "manage", "skills": []},
         "office": {"description": "Everyday work", "skills": [], "approver": False}}


def test_roles_wait_for_a_second_administrator(empty):
    k, app = empty
    robin = admin(k, app)
    r = robin.put("/v1/admin/roles", json={"roles": ROLES})
    assert r.status_code == 200 and r.json()["status"] == "pending"
    cid = r.json()["change"]
    assert "office" not in k.cfg.roles
    view = robin.get("/v1/admin/roles").json()
    assert view["source"] == "dashboard" and view["waiting"][0]["summary"]["added"] == ["office"] and not view["waiting"][0]["may_release"]
    assert robin.post(f"/v1/setup/changes/{cid}/approve").status_code == 403           # not their own change
    assert robin.put("/v1/admin/roles", json={"roles": ROLES}).status_code == 409      # one at a time
    assert robin.post(f"/v1/admin/connections/changes/{cid}/approve").status_code == 403     # not on the connections page
    sam = admin(k, app, "sam")
    assert sam.post(f"/v1/setup/changes/{cid}/approve").status_code == 200
    assert set(k.cfg.roles) == {"admin", "office"}
    a = audit(k, "setup.roles.saved")[-1]
    assert a["added"] == ["office"] and a["proposed_by"] == "robin"
    k.accounts.create(None, "pat", roles=["office"], password=PW)
    assert sign_in(app, "pat").get("/api/whoami").json()["roles"] == ["office"]


def test_roles_that_would_lock_everybody_out_are_refused(empty):
    k, app = empty
    c = admin(k, app)
    c.put("/v1/setup/company", json={"single": True})
    assert c.put("/v1/admin/roles", json={"roles": ROLES}).json()["status"] == "active"
    k.accounts.create(None, "pat", roles=["office"], password=PW)

    def problems(roles):
        r = c.put("/v1/admin/roles", json={"roles": roles})
        assert r.status_code == 422, r.text
        return " ".join(r.json()["detail"]["problems"])

    assert "admin: true" in problems({"office": ROLES["office"]})
    assert "still given to a user" in problems({"admin": ROLES["admin"]})
    assert "lose the right" in problems({"admin": {"skills": []}, "boss": {"admin": True}, "office": ROLES["office"]})
    assert "does not exist" in problems({**ROLES, "office": {"skills": ["no-such-skill"]}})
    assert "unknown key" in problems({**ROLES, "office": {"skils": []}})
    assert "name" in problems({**ROLES, "Bad Name": {"skills": []}})
    assert set(k.cfg.roles) == {"admin", "office"}
    assert c.put("/v1/admin/roles", json={"roles": {"admin": ROLES["admin"]}, "version": 0}).status_code in (409, 422)


def test_roles_set_on_one_instance_reach_the_other(empty):
    k, app = empty
    c = admin(k, app)
    c.put("/v1/setup/company", json={"single": True})
    from kora import config
    from kora.setup import Setup
    other = type("K", (), {})()
    other.cfg, other.store, other.accounts = config.load(k.cfg.home), k.store, None
    s2 = Setup(other)
    assert set(other.cfg.roles) == {"admin"}
    c.put("/v1/admin/roles", json={"roles": ROLES})
    s2.refresh()
    assert set(other.cfg.roles) == {"admin", "office"} and other.cfg.connections["four_eyes"] is False


# ---------------------------------------------------------------------- knowledge
def test_knowledge_written_in_the_dashboard_is_loaded_like_a_file(empty):
    k, app = empty
    c = admin(k, app)
    c.put("/v1/setup/company", json={"single": True})
    text = "# House rules\nNever promise a delivery date.\nSECRET-MARKER-123"
    r = c.put("/v1/admin/knowledge/rules.md", json={"text": text})
    assert r.status_code == 200 and r.json()["status"] == "active"
    assert "- rules.md: House rules" in k.knowledge_index()
    assert c.get("/v1/admin/knowledge/rules.md").json()["text"] == text
    listing = c.get("/v1/admin/knowledge").json()
    assert [(f["name"], f["source"], f["title"]) for f in listing["files"]] == [("rules.md", "dashboard", "House rules")]
    assert "SECRET-MARKER" not in json.dumps(k.store.q("SELECT detail FROM audit"))
    for bad in ("../x.md", "Rules.md", "rules.txt", "a" * 60 + ".md"):
        assert c.put(f"/v1/admin/knowledge/{bad}", json={"text": "x"}).status_code in (404, 405, 422), bad
    assert c.put("/v1/admin/knowledge/big.md", json={"text": "x" * 50_000}).status_code == 400
    assert c.put("/v1/admin/knowledge/rules.md", json={"text": text}).status_code == 409


def test_a_skill_loads_dashboard_knowledge_and_keeps_it_from_being_removed(empty):
    k, app = empty
    c = admin(k, app)
    c.put("/v1/setup/company", json={"single": True})
    c.put("/v1/admin/knowledge/rules.md", json={"text": "# Rules\nBe brief."})
    r = c.post("/v1/setup/skills", json={"template": "lookup", "name": "stock-lookup", "what": "the stock of the warehouse",
                                         "commands": ["warehouse.stock.list", "warehouse.stock.get"], "knowledge": ["rules.md"]})
    assert r.status_code == 200 and r.json()["status"] == "active", r.text
    assert "Be brief." in k.knowledge_for(k.skills["stock-lookup"])
    r = c.put("/v1/admin/knowledge/rules.md", json={"text": ""})
    assert r.status_code == 409 and "stock-lookup" in " ".join(r.json()["detail"]["problems"])
    (k.cfg.knowledge_dir).mkdir(exist_ok=True)
    (k.cfg.knowledge_dir / "rules.md").write_text("# From the file\nThe file wins.")
    assert "The file wins." in k.knowledge_for(k.skills["stock-lookup"]) and "Be brief." not in k.knowledge_for(k.skills["stock-lookup"])
    assert c.put("/v1/admin/knowledge/rules.md", json={"text": "other"}).status_code == 409


def test_knowledge_waits_for_a_second_administrator_too(empty):
    k, app = empty
    robin, sam = admin(k, app), admin(k, app, "sam")
    r = robin.put("/v1/admin/knowledge/terms.md", json={"text": "# Terms\nSKU: stock keeping unit"})
    assert r.json()["status"] == "pending" and not k.cfg.knowledge_extra
    w = sam.get("/v1/admin/knowledge").json()["waiting"]
    assert w[0]["name"] == "terms.md" and w[0]["summary"]["chars"] == 31 and w[0]["may_release"]
    assert sam.post(f"/v1/setup/changes/{w[0]['id']}/reject").status_code == 200
    assert not k.cfg.knowledge_extra
    cid = robin.put("/v1/admin/knowledge/terms.md", json={"text": "# Terms"}).json()["change"]
    assert sam.post(f"/v1/setup/changes/{cid}/approve").status_code == 200
    assert k.cfg.knowledge_extra == {"terms.md": "# Terms"}


# ---------------------------------------------------------------------- a first skill
def test_templates_name_the_commands_of_the_docked_systems(empty):
    k, app = empty
    c = admin(k, app)
    t = c.get("/v1/setup/skill-templates").json()
    assert [x["id"] for x in t["templates"]] == ["lookup", "report", "mail-draft", "maintain", "company-qa"]
    systems = {s["name"]: {x["command"]: x["level"] for x in s["commands"]} for s in t["systems"]}
    assert systems["warehouse"]["warehouse.stock.get"] == "read" and systems["mailbox"]["mailbox.reply.draft"] == "draft"
    assert t["four_eyes"] is True


def test_a_template_takes_only_the_levels_it_is_made_for(empty):
    k, app = empty
    c = admin(k, app)
    base = {"template": "lookup", "name": "stock-lookup", "what": "the stock"}

    def refused(**more):
        r = c.post("/v1/setup/skills", json={**base, **more})
        assert r.status_code in (400, 422), r.text
        d = r.json()["detail"]
        return d if isinstance(d, str) else " ".join(d["problems"])

    assert "level draft" in refused(commands=["mailbox.reply.draft"])                 # a read skill gets no draft command
    assert "no docked system" in refused(commands=["warehouse.nothing"])
    assert "at least one command of level draft" in refused(template="mail-draft", commands=["mailbox.inbox.unanswered"])
    assert "choose the commands" in refused(commands=[])
    assert "template is one of" in refused(template="act", commands=["warehouse.stock.get"])
    p = c.post("/v1/setup/skills", json={**base, "commands": ["warehouse.stock.get"], "preview": True}).json()
    assert p["problems"] == [] and "permission: read" in p["text"] and "stock-lookup" not in k.skills
    r = c.post("/v1/setup/skills", json={**base, "commands": ["warehouse.stock.get"]})
    assert r.json()["status"] == "proposed" and "stock-lookup" not in k.skills        # the library's second person decides
    sam = admin(k, app, "sam")
    assert sam.post(f"/v1/library/proposals/{r.json()['proposal']}/approve", json={}).status_code == 200
    assert k.skills["stock-lookup"].permission == "read" and k.skills["stock-lookup"].gateway_commands == ["warehouse.stock.get"]


def test_a_draft_skill_from_a_template_stays_at_draft(empty):
    k, app = empty
    c = admin(k, app)
    c.put("/v1/setup/company", json={"single": True})
    r = c.post("/v1/setup/skills", json={"template": "mail-draft", "what": "the open customer mails",
                                         "commands": ["mailbox.inbox.unanswered", "mailbox.reply.draft"]})
    assert r.status_code == 200 and r.json() == {"status": "active", "name": "reply-draft", "proposal": r.json()["proposal"]}
    s = k.skills["reply-draft"]
    assert s.permission == "draft" and "approves every draft" in s.description
    assert c.post("/v1/setup/skills", json={"template": "mail-draft", "what": "x", "commands": ["mailbox.reply.draft"]}).status_code == 409


# ---------------------------------------------------------------------- steps, cost, export
def test_steps_can_be_done_skipped_and_opened_again(empty):
    k, app = empty
    c = admin(k, app)
    state = lambda r: {x["id"]: x["state"] for x in r.json()["steps"]}
    assert state(c.post("/v1/setup/steps/systems", json={"state": "skipped"}))["systems"] == "skipped"
    assert state(c.post("/v1/setup/steps/question", json={}))["question"] == "done"
    assert state(c.post("/v1/setup/steps/question", json={"state": "open"}))["question"] == "open"
    assert c.post("/v1/setup/steps/nothing", json={}).status_code == 404
    assert c.post("/v1/setup/steps/company", json={"state": "maybe"}).status_code == 400
    r = c.post("/v1/setup/steps/finish", json={})
    assert r.json()["finished"] is True and r.json()["open"] is False
    assert c.post("/v1/setup/steps/finish", json={"state": "open"}).json()["open"] is True
    assert [a["step"] for a in audit(k, "setup.step")][:2] == ["systems", "question"]


def test_the_cost_of_a_request_is_for_the_person_who_asked(empty):
    k, app = empty
    c = admin(k, app)
    c.put("/v1/setup/budget", json={"month": 10, "prices": {"sonnet": {"in": 2, "out": 10}}})
    conv = k.store.x("INSERT INTO conversations(user,roles,scope,created) VALUES('robin','[]','{}',0)")
    tid = k.store.x("INSERT INTO turns(conversation,question,status,created) VALUES(?,?,?,0)", (conv, "", "answered"))
    k.store.x("INSERT INTO jobs(conversation,turn,skill,task,source,user,status,model,tokens_in,tokens_out,created) "
              "VALUES(?,?,'x','','chat','robin','done','sonnet',100000,20000,0)", (conv, tid))
    r = c.get(f"/v1/setup/cost/{tid}").json()
    assert (r["tokens_in"], r["tokens_out"], r["cost"], r["currency"]) == (100000, 20000, 0.4, "USD")
    k.accounts.create(None, "pat", roles=[], password=PW)
    assert sign_in(app, "pat").get(f"/v1/setup/cost/{tid}").status_code == 404
    assert c.get("/v1/setup/cost/99999").status_code == 404


def test_the_project_as_files_holds_everything_but_no_secret(empty):
    k, app = empty
    c = admin(k, app)
    c.put("/v1/setup/company", json={"company": "Totally Rad Trading Co.", "language": "de", "timezone": "Europe/Berlin", "single": True})
    c.put("/v1/setup/budget", json={"month": 50, "prices": {"sonnet": {"in": 2, "out": 10}}})
    c.put("/v1/admin/roles", json={"roles": ROLES})
    c.put("/v1/admin/knowledge/company.md", json={"text": "# The company\nWe sell skateboards."})
    c.post("/v1/setup/skills", json={"template": "lookup", "name": "stock-lookup", "what": "the stock", "commands": ["warehouse.stock.get"]})
    key = "sk-test-0123456789-NEVER-IN-A-FILE"
    assert c.post("/v1/admin/connections/models/sonnet/secrets/key", json={"value": key}).status_code == 200
    r = c.get("/v1/setup/export")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    names = set(z.namelist())
    assert {"kora.yaml", "roles.yaml", "knowledge/company.md", "skills/stock-lookup/SKILL.md", "README.txt"} <= names
    everything = b"".join(z.read(n) for n in names)
    assert key.encode() not in everything and PW.encode() not in everything
    home = Path(k.cfg.home).parent / "again"
    z.extractall(home)
    shutil.copytree(k.cfg.gateways_dir, home / "gateways", dirs_exist_ok=True)
    from kora import config, gateway, schema, skills
    cfg = config.load(home)                                              # the files are a project KORA starts on
    assert cfg.company == "Totally Rad Trading Co." and cfg.timezone == "Europe/Berlin" and cfg.setup == ""
    assert set(cfg.roles) == {"admin", "office"} and cfg.budget["month"] == 50 and cfg.connections["four_eyes"] is False
    assert schema.problems(cfg, skills.load_all(cfg.skills_dir)) == []
    assert audit(k, "setup.exported")[-1] == {"skills": 1, "knowledge": 1, "systems": 0}


# ---------------------------------------------------------------------- the schedule in the company's time zone
def test_the_schedule_is_read_in_the_time_zone_of_the_installation(empty):
    k, app = empty
    import time
    from datetime import datetime
    from zoneinfo import ZoneInfo
    c = admin(k, app)

    def hour_of_next(zone):
        return datetime.fromtimestamp(k.cron("0 8 * * *").get_next(float), ZoneInfo(zone)).hour

    c.put("/v1/setup/company", json={"timezone": "Asia/Tokyo"})
    assert hour_of_next("Asia/Tokyo") == 8
    c.put("/v1/setup/company", json={"timezone": "America/New_York"})
    assert hour_of_next("America/New_York") == 8
    assert k.cron("0 8 * * *").get_next(float) > time.time()


def test_an_installation_set_up_in_the_dashboard_starts_again(empty, monkeypatch):
    """A role set in the dashboard names a skill of the skill library. The check at the start knows such skills."""
    k, app = empty
    c = admin(k, app)
    c.put("/v1/setup/company", json={"company": "Totally Rad Trading Co.", "single": True})
    assert c.post("/v1/setup/skills", json={"template": "lookup", "name": "stock-lookup", "what": "the stock of the warehouse",
                                            "commands": ["warehouse.stock.list"]}).json()["status"] == "active"
    roles = c.get("/v1/admin/roles").json()
    roles["roles"]["admin"]["skills"] = ["stock-lookup"]
    assert c.put("/v1/admin/roles", json={"roles": roles["roles"], "version": roles["version"]}).status_code == 200
    k.store.close()
    again, _ = boot(k.cfg.home, monkeypatch)
    try:
        assert again.cfg.company == "Totally Rad Trading Co." and again.cfg.roles["admin"]["skills"] == ["stock-lookup"]
        assert "stock-lookup" in again.skills
    finally:
        again.store.close()
    k.store = again.store                               # the fixture closes it once more, which is harmless


def test_an_answer_without_a_model_says_so_and_shows_rows():
    from kora.engine import OFFLINE_NOTE, _short
    rows = [{"sku": "LAVA-01", "name": "Lava lamp", "stock": 12}, {"sku": "YOYO-07", "name": "Glow yo-yo", "stock": 0}]
    short = _short("stock.list", rows)
    assert "2 rows" in short and "LAVA-01 | Lava lamp | 12" in short and "{" not in short
    assert OFFLINE_NOTE.startswith("No model is connected.")


def test_a_skill_can_answer_from_the_knowledge_alone(empty):
    """1.37.3: without a docked system the assistant still ends with a skill that works."""
    k, app = empty
    c = admin(k, app)
    c.put("/v1/setup/company", json={"single": True})
    assert c.put("/v1/admin/knowledge/company.md", json={"text": "Harbour Bikes sells bicycles."}).status_code == 200
    ids = [t["id"] for t in c.get("/v1/setup/skill-templates").json()["templates"]]
    assert "company-qa" in ids and "maintain" in ids
    body = {"template": "company-qa", "name": "company-info", "what": "our company", "commands": ["crm.customer.list"]}
    assert c.post("/v1/setup/skills", json=body).status_code == 400                           # it needs a knowledge text
    r = c.post("/v1/setup/skills", json={**body, "knowledge": ["company.md"]})
    assert r.status_code == 200 and r.json()["status"] == "active", r.text
    s = k.skills["company-info"]
    assert s.gateway_commands == [] and s.permission == "read" and s.knowledge == ["company.md"]
    # the kind that writes on its own needs a command of that level, so it cannot be made without a system
    r = c.post("/v1/setup/skills", json={"template": "maintain", "name": "records", "what": "the customers", "commands": []})
    assert r.status_code == 400


def test_a_request_tells_the_model_the_date_of_today(empty):
    """1.39.1: the day with its weekday, in the time zone of the installation; an unknown zone falls back to the server's."""
    import re as _re
    k, _ = empty
    k.cfg.timezone = "Europe/Berlin"
    assert _re.fullmatch(r"Today is [A-Z][a-z]+day, \d{4}-\d\d-\d\d \(time zone Europe/Berlin\)\.", k.today_line())
    k.cfg.timezone = "Nowhere/Nothing"
    assert _re.fullmatch(r"Today is [A-Z][a-z]+day, \d{4}-\d\d-\d\d \(UTC[+-]\d{4}\)\.", k.today_line())
