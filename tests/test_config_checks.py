"""A mistyped key must not switch a safeguard off: unknown keys and loose ends between the files stop the start."""
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def home(tmp_path, monkeypatch):
    h = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", h, ignore=shutil.ignore_patterns("*.db*"))
    monkeypatch.setenv("KORA_HOME", str(h))
    monkeypatch.setenv("KORA_ENGINE", "offline")
    monkeypatch.delenv("KORA_GATEWAY_URL", raising=False)
    from kora import gateway
    gateway.REGISTRY.clear()
    return h


def start(home):
    from kora import config
    from kora.runtime import Kora
    k = Kora(config.load(home))
    k.store.close()
    return k


def edit(path: Path, old: str, new: str):
    text = path.read_text()
    assert old in text, f"{old!r} not in {path.name}"
    path.write_text(text.replace(old, new, 1))


def connector(tmp_path, text: str):
    from kora import gateway
    from kora.connectors import load_connector
    gateway.REGISTRY.clear()
    f = tmp_path / "sys.yaml"
    f.write_text(text)
    return load_connector(f)


def test_the_demo_and_the_examples_load(home):
    start(home)
    from kora import gateway
    from kora.connectors import load_connector
    for f in sorted((ROOT / "examples" / "gateways").glob("*.yaml")):
        gateway.REGISTRY.clear()
        load_connector(f)


def test_mistyped_level_does_not_become_read(tmp_path):
    with pytest.raises(ValueError, match="unknown key 'levl' .did you mean 'level'"):
        connector(tmp_path, "gateway: erp\nbase_url: http://erp.test\ncommands:\n"
                            "  quote.create: {levl: draft, method: POST, path: /quotes, body: {a: 1}}\n")


def test_a_write_without_level_is_refused(tmp_path):
    with pytest.raises(ValueError, match="quote.create: level missing"):
        connector(tmp_path, "gateway: erp\nbase_url: http://erp.test\ncommands:\n"
                            "  quote.create: {method: POST, path: /quotes}\n")
    gw = connector(tmp_path, "gateway: erp\nbase_url: http://erp.test\ncommands:\n"
                             "  orders.open: {path: /orders}\n  quote.create: {level: draft, method: POST, path: /quotes}\n")
    assert gw.commands["orders.open"].level == "read" and gw.commands["quote.create"].level == "draft"


def test_mcp_tools_and_a2a_commands_state_their_level(tmp_path):
    with pytest.raises(ValueError, match="tool search: level missing"):
        connector(tmp_path, "gateway: wiki\ntype: mcp\nurl: http://wiki.test/mcp\ntools:\n  search: {description: Search}\n")
    with pytest.raises(ValueError, match="command ask: level missing"):
        connector(tmp_path, "gateway: travel\ntype: a2a\nagent_card_url: http://a.test/card.json\ncommands:\n  ask: {description: Ask}\n")
    with pytest.raises(ValueError, match="unknown key 'forward_usr'"):
        connector(tmp_path, "gateway: wiki\ntype: mcp\nurl: http://wiki.test/mcp\nforward_usr: true\ntools:\n  search: {level: read}\n")


def test_mistyped_auth_of_a_system(tmp_path):
    with pytest.raises(ValueError, match="auth: unknown key 'tokn_env'"):
        connector(tmp_path, "gateway: erp\nbase_url: http://erp.test\nauth: {type: bearer, tokn_env: X}\ncommands: {}\n")
    with pytest.raises(ValueError, match="unknown type 'oauth'"):
        connector(tmp_path, "gateway: erp\nbase_url: http://erp.test\nauth: {type: oauth}\ncommands: {}\n")


def test_mistyped_role_key(home):
    edit(home / "roles.yaml", "approver: true", "aprover: true")
    with pytest.raises(ValueError, match="unknown key 'aprover' .did you mean 'approver'"):
        start(home)


def test_mistyped_kora_yaml_keys(home):
    edit(home / "kora.yaml", "orchestrator_model:", "orchestrator_modle:")
    with pytest.raises(ValueError, match="kora.yaml: unknown key 'orchestrator_modle'"):
        start(home)


def test_mistyped_pool_and_auth(home):
    (home / "kora.yaml").write_text((home / "kora.yaml").read_text() + "\napprovals: {self_aproval: true}\n")
    with pytest.raises(ValueError, match="approvals: unknown key 'self_aproval'"):
        start(home)


def test_unknown_auth_mode_and_incomplete_oidc(home):
    from kora import schema
    with pytest.raises(ValueError, match="auth.mode 'oicd' unknown"):
        schema.kora_yaml({"auth": {"mode": "oicd"}})
    with pytest.raises(ValueError, match="jwks_url missing"):
        schema.kora_yaml({"auth": {"mode": "oidc", "issuer": "https://idp.test", "audience": "kora"}})
    schema.kora_yaml({"auth": {"mode": "oidc", "issuer": "https://idp.test", "audience": "kora", "jwks_url": "https://idp.test/keys"}})


def test_mistyped_model_entry_does_not_fall_back_to_another_endpoint():
    from kora import schema
    with pytest.raises(ValueError, match="models.local: unknown key 'bas_url' .did you mean 'base_url'"):
        schema.kora_yaml({"models": {"local": {"engine": "openai", "id": "llama", "bas_url": "http://127.0.0.1:11434/v1", "no_key": True}}})


def test_mistyped_skill_key(home):
    edit(home / "skills" / "stock-keeper" / "SKILL.md", "permission:", "permision:")
    with pytest.raises(ValueError, match="skill stock-keeper .SKILL.md.: unknown key 'permision'"):
        start(home)


def test_loose_ends_between_the_files_are_listed_together(home):
    edit(home / "roles.yaml", "sales-report", "sales-reprot")
    edit(home / "skills" / "stock-keeper" / "SKILL.md", "knowledge: [company.md]", "knowledge: [company.md, ruels.md]")
    (home / "kora.yaml").write_text((home / "kora.yaml").read_text() + "\nscheduler_identity: {user: kora-scheduler, roles: [nobody]}\n"
                                    if "scheduler_identity" not in (home / "kora.yaml").read_text() else (home / "kora.yaml").read_text())
    with pytest.raises(RuntimeError) as e:
        start(home)
    text = str(e.value)
    assert "names the skill 'sales-reprot', which does not exist (did you mean 'sales-report'?)" in text
    assert "knowledge file 'ruels.md' not found" in text


def test_group_mapped_to_a_role_that_does_not_exist(home):
    edit(home / "roles.yaml", "mapping:", "mapping:\n  TR-Typo: [manger]")
    with pytest.raises(RuntimeError, match="group TR-Typo is mapped to the role 'manger', which does not exist .did you mean 'manager'"):
        start(home)


def test_skill_with_unknown_gateway_command_names_the_skill(home):
    edit(home / "skills" / "stock-keeper" / "SKILL.md", "stock.list", "stock.lst")
    with pytest.raises(RuntimeError, match="skill stock-keeper: gateway command 'warehouse.stock.lst' does not exist"):
        start(home)


def test_unknown_database_scheme(home, monkeypatch):
    monkeypatch.setenv("KORA_DB_URL", "mysql://db.test/kora")
    from kora import config
    with pytest.raises(ValueError, match="database mysql://... is not supported"):
        config.load(home)


def test_number_from_the_environment_that_is_no_number(home, monkeypatch):
    monkeypatch.setenv("KORA_MAX_WORKERS", "3   three workers")
    from kora import config
    with pytest.raises(ValueError, match="KORA_MAX_WORKERS"):
        config.load(home)


def test_setup_mistakes_get_one_line():
    import httpx
    from kora.cli import _explain
    assert "no KORA server answers" in _explain(httpx.ConnectError("refused"))
    e = ModuleNotFoundError("No module named 'psycopg'"); e.name = "psycopg"
    assert 'pip install -e ".[postgres]"' in _explain(e)
    assert _explain(KeyError("secret ERP_TOKEN not configured")) == "secret ERP_TOKEN not configured"
    assert _explain(KeyError("name")) is None and _explain(ZeroDivisionError()) is None


def test_environment_value_with_a_comment_behind_it(home, monkeypatch):
    from kora import config
    monkeypatch.setenv("KORA_KEEP_DAYS", "90           days metadata is kept")
    with pytest.raises(ValueError, match="KORA_KEEP_DAYS must be a number"):
        config.load(home)
    monkeypatch.setenv("KORA_KEEP_DAYS", "90")
    monkeypatch.setenv("KORA_KEEP_CONTENT", "1         keep them in the database")
    with pytest.raises(ValueError, match="KORA_KEEP_CONTENT must be 1 or 0"):
        config.load(home)


def test_env_example_has_no_text_behind_a_value():
    for line in (ROOT / ".env.example").read_text().splitlines():
        name, eq, value = line.lstrip("# ").partition("=")
        if eq and name.isupper() and name.replace("_", "").isalnum():
            assert " " not in value.strip(), line


def test_claude_api_without_credentials_is_named(home):
    from kora import config
    from kora.engine import AnthropicEngine, EngineError

    class NoKey:
        class messages:
            @staticmethod
            def create(**kw):
                raise TypeError('"Could not resolve authentication method. Expected either api_key or auth_token to be set."')

    e = AnthropicEngine(config.load(home), client=NoKey(), platform="anthropic")
    with pytest.raises(EngineError, match="no credentials for the Claude API. Set ANTHROPIC_API_KEY"):
        e.complete("s", [{"role": "user", "content": "q"}], "sonnet")


def test_an_mcp_server_that_is_down_is_asked_once(tmp_path):
    import httpx
    asked = []

    def down(request):
        asked.append(request.url.path)
        return httpx.Response(503, text="down")

    from kora import gateway
    from kora.connectors import load_connector
    gateway.REGISTRY.clear()
    f = tmp_path / "wiki.yaml"
    f.write_text("gateway: wiki\ntype: mcp\nurl: http://wiki.test/mcp\ntools:\n"
                 + "".join(f"  t{n}: {{level: read}}\n" for n in range(6)))
    load_connector(f, httpx.Client(transport=httpx.MockTransport(down)))
    catalog = gateway.local_catalog()
    assert len(catalog) == 6 and len(asked) == 1


def test_openapi_lists_no_internal_paths(home):
    from fastapi.testclient import TestClient
    from kora import config
    from kora.runtime import Kora
    from kora.server import create_app
    k = Kora(config.load(home))
    paths = TestClient(create_app(k, start=False)).get("/openapi.json").json()["paths"]
    k.store.close()
    assert any(p.startswith("/v1/") for p in paths) and not any(p.startswith("/api/") for p in paths)
