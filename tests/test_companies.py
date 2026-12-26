"""1.34: several companies of a group in one installation, one taken out into an installation of its own, and two
installations that ask each other over A2A. Every installation has a name that the dashboard shows."""
import json, shutil, time
from pathlib import Path

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent

GROUP = """
roles:
  north-staff:
    skills: [stock-keeper, reorder-check, customer-mail]
    scope: { company: north }
  south-staff:
    skills: [stock-keeper, reorder-check, customer-mail]
    scope: { company: south }
  group-finance:
    skills: [sales-report, stock-keeper]
    scope: { company: from-directory }
  kora-admin: { admin: true, skills: [] }
  ops-scheduler: { skills: [customer-mail, reorder-check] }
mapping:
  G-North: [north-staff]
  G-South: [south-staff]
  G-Finance: [group-finance]
  G-Admins: [kora-admin]
"""


def group_home(tmp_path, monkeypatch, name="group"):
    home = tmp_path / name
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*", "__pycache__"))
    (home / "roles.yaml").write_text(GROUP)
    text = (home / "kora.yaml").read_text()
    start, end = text.index("dev_users:"), text.index("api_keys:")
    text = text[:start] + """dev_users:
  gina:  { groups: [G-North, G-Admins] }
  paul:  { groups: [G-South] }
  fiona: { groups: [G-Finance], company: north }
  fred:  { groups: [G-Finance], company: south }

""" + text[end:]
    text = text.replace("roles: [finance-basic]", "roles: [group-finance]")
    (home / "kora.yaml").write_text(text.replace("installation: demo ", "installation: group ", 1))
    skill = home / "skills" / "reorder-check" / "SKILL.md"
    skill.write_text(skill.read_text().replace("\nmodel:", "\ncompanies: [north]\nmodel:", 1))
    for k, v in {"KORA_HOME": str(home), "KORA_ENGINE": "offline", "KORA_OFFLINE_DELAY": "0"}.items():
        monkeypatch.setenv(k, v)
    return home


def start(home):
    from kora import config, gateway
    gateway.REGISTRY.clear()
    gateway.use(gateway.LocalBackend())
    from kora.runtime import Kora
    from kora.server import create_app
    k = Kora(config.load(home))
    return TestClient(create_app(k, start=True)), k


@pytest.fixture()
def group(tmp_path, monkeypatch):
    c, k = start(group_home(tmp_path, monkeypatch))
    yield c, k
    k.stop()


def ident(k, user):
    from kora import access
    spec = k.cfg.dev_users[user]
    return k.access.identity(user, spec["groups"], spec)


# ------------------------------------------------------------------ a skill of one company only
def test_a_skill_of_one_company_is_closed_to_the_others(group):
    c, k = group
    from kora.access import AccessDenied
    k.access.admit(ident(k, "gina"), "reorder-check")
    with pytest.raises(AccessDenied, match="reorder-check is a skill of north only; paul works for south"):
        k.access.admit(ident(k, "paul"), "reorder-check")
    k.access.admit(ident(k, "paul"), "stock-keeper")              # a skill without companies is open to all


def test_the_planner_never_hears_of_another_companys_skill(group):
    c, k = group
    names = lambda u: {x["name"] for x in k._catalog(ident(k, u))}
    assert "reorder-check" in names("gina") and "reorder-check" not in names("paul")
    assert "reorder-check" in names("fiona") and "reorder-check" not in names("fred")   # from the directory


def test_without_a_company_in_the_sign_in_a_bound_skill_stays_closed(group):
    c, k = group
    from kora.access import AccessDenied, Identity
    with pytest.raises(AccessDenied, match="no company in the sign-in"):
        k.access.admit(Identity(user="x", roles=["north-staff"]), "reorder-check")


def test_a_question_of_power_gets_no_answer_from_norths_skill(group):
    c, k = group
    r = c.post("/api/ask", json={"text": "Which products are below minimum and need reordering?", "wait": 20},
               headers={"X-KORA-User": "paul"}).json()
    assert not k.store.q("SELECT id FROM jobs WHERE skill='reorder-check'")
    assert r["status"] in ("answered", "failed")


def test_the_scheduler_works_for_one_company(tmp_path, monkeypatch):
    home = group_home(tmp_path, monkeypatch)
    (home / "kora.yaml").write_text((home / "kora.yaml").read_text().replace(
        "scheduler_identity:          # scheduled jobs run under this technical identity\n  user: kora-scheduler",
        "scheduler_identity:\n  scope: { company: north }\n  user: kora-scheduler"))
    c, k = start(home)
    try:
        s = k.access.scheduler_identity()
        assert s.scope == {"company": "north"}
        k.access.admit(s, "reorder-check")
    finally:
        k.stop()


def test_companies_must_be_a_list_of_names():
    from kora import skills as skills_mod
    text = "---\nname: x\ndescription: y\ncompanies: {}\n---\nDo it.\n"
    assert skills_mod.parse_text(text.format("[north, south]"), "t").companies == ["north", "south"]
    with pytest.raises(ValueError, match="companies"):
        skills_mod.parse_text(text.format("north"), "t")


# ------------------------------------------------------------------ the name of an installation
def test_every_installation_says_its_name(group):
    c, k = group
    assert c.get("/v1/health").json()["installation"] == "group"
    card = c.get("/.well-known/agent-card.json").json()
    assert card["name"] == "KORA group"
    assert "reorder-check" not in {x["id"] for x in card["skills"]}       # the public card names no company's own skill
    assert c.get("/api/status", headers={"X-KORA-User": "gina"}).json()["installation"] == "group"


def test_the_dashboard_shows_the_installation():
    html = (ROOT / "kora" / "monitor" / "index.html").read_text()
    js = (ROOT / "kora" / "monitor" / "kora.js").read_text()
    assert 'id="installation"' in html and "$('#installation')" in js and "document.title" in js
    assert html.count('id="inst"') + js.count('id="inst"') <= 1          # one id, one element


@pytest.mark.parametrize("name", ["Firm", "my installation", "-x", "a" * 41, 3, "../etc"])
def test_an_installation_name_is_short_and_plain(name):
    from kora import schema
    with pytest.raises(ValueError, match="installation"):
        schema.kora_yaml({"company": "x", "installation": name})
    schema.kora_yaml({"company": "x", "installation": "private"})


# ------------------------------------------------------------------ taking a company out
def test_split_takes_one_company_out_and_leaves_the_others(group, tmp_path):
    c, k = group
    from kora import split
    r = split.write(k.cfg, "south", tmp_path / "south", name="south")
    out = tmp_path / "south"
    assert "reorder-check" in r["left_skills"] and not (out / "skills" / "reorder-check").exists()
    assert (out / "skills" / "stock-keeper" / "SKILL.md").exists()
    roles = yaml.safe_load((out / "roles.yaml").read_text())
    assert set(roles["roles"]) == {"south-staff", "group-finance", "kora-admin", "ops-scheduler"}
    assert roles["roles"]["south-staff"]["skills"] == ["stock-keeper", "customer-mail"]
    assert "G-North" not in roles["mapping"]
    raw = yaml.safe_load((out / "kora.yaml").read_text())
    assert raw["installation"] == "south"
    assert [e["skill"] for e in raw["schedule"]] == ["customer-mail"]       # reorder-check was north's
    assert "Never copied: secrets" in (out / "SPLIT.md").read_text()
    from kora import config
    new = config.load(out)                                                  # loads and passes kora check
    from kora import schema, skills as skills_mod
    assert schema.problems(new, skills_mod.load_all(new.skills_dir)) == []


def test_split_carries_the_history_of_that_company_only(group, tmp_path):
    c, k = group
    for user, text in (("gina", "How much stock do we have?"), ("paul", "How much stock do we have?")):
        assert c.post("/api/ask", json={"text": text, "wait": 20}, headers={"X-KORA-User": user}).status_code == 200
    from kora import split, store as st
    r = split.write(k.cfg, "north", tmp_path / "gen", with_history=True, source=k.store)
    new = st.Store(tmp_path / "gen" / "data" / "kora.db")
    try:
        assert {x["user"] for x in new.q("SELECT user FROM conversations")} == {"gina"}
        assert {x["user"] for x in new.q("SELECT user FROM jobs")} == {"gina"}
        assert new.q("SELECT count(*) n FROM audit")[0]["n"] > 0
        assert all(x["user"] != "paul" for x in new.q("SELECT user FROM audit"))
        assert new.q("SELECT count(*) n FROM secrets")[0]["n"] == 0
        assert r["rows"]["conversations"] == 1
    finally:
        new.close()


def test_split_refuses_a_folder_that_is_not_empty(group, tmp_path):
    c, k = group
    (tmp_path / "busy").mkdir()
    (tmp_path / "busy" / "x").write_text("x")
    from kora import split
    with pytest.raises(RuntimeError, match="not empty"):
        split.write(k.cfg, "south", tmp_path / "busy")


def test_split_from_the_command_line(group, tmp_path, monkeypatch, capsys):
    from kora import cli
    monkeypatch.setattr("sys.argv", ["kora", "split", "--company", "north", "--out", str(tmp_path / "g")])
    cli.main()
    out = capsys.readouterr().out
    assert "north:" in out and "SPLIT.md" in out


# ------------------------------------------------------------------ two installations ask each other
def test_one_installation_asks_another_over_a2a_and_the_other_decides(tmp_path, monkeypatch):
    """The group's controlling asks the installation of north. North applies the roles it gives the
    group's key; nothing but the answer leaves it."""
    gen_home = group_home(tmp_path, monkeypatch, "north")
    text = (gen_home / "kora.yaml").read_text().replace("installation: group ", "installation: north ")
    (gen_home / "kora.yaml").write_text(text)
    users = {"group-controlling": {"groups": ["G-Finance"], "company": "north"}}
    raw = yaml.safe_load(text)
    raw["users"] = users
    raw["api_keys"] = [{"name": "group-controlling", "key_env": "GEN_KEY_GROUP", "user": "group-controlling"}]
    (gen_home / "kora.yaml").write_text(yaml.safe_dump(raw, sort_keys=False))
    monkeypatch.setenv("GEN_KEY_GROUP", "group-key-0123456789")
    monkeypatch.setenv("KORA_PUBLIC_URL", "https://kora-north.example")
    gen_client, gen = start(gen_home)
    try:
        def bridge(request: httpx.Request):
            r = gen_client.request(request.method, request.url.path, headers=dict(request.headers), content=request.content)
            return httpx.Response(r.status_code, headers=r.headers, content=r.content)

        monkeypatch.setenv("NORTH_KEY", "group-key-0123456789")
        spec = tmp_path / "north.yaml"
        spec.write_text((ROOT / "examples" / "group" / "gateways" / "north.yaml").read_text())
        from kora import gateway
        from kora.connectors import load_connector
        load_connector(spec, httpx.Client(transport=httpx.MockTransport(bridge), base_url="https://north.example"))
        out = gateway.run_local({"job": 1, "user": "carla", "roles": [], "scope": {}, "skill": "s"},
                                "north.ask", {"text": "How much stock do we have?"})
        assert out["state"] == "completed" and out["text"]
        conv = gen.store.q("SELECT user, scope FROM conversations")
        assert [x["user"] for x in conv] == ["group-controlling"]
        assert json.loads(conv[0]["scope"]) == {"company": "north"}
        with pytest.raises(Exception):
            gateway.run_local({"job": 1, "user": "carla", "roles": [], "scope": {}, "skill": "s"},
                              "north.delete_everything", {"text": "x"})
    finally:
        gen.stop()
