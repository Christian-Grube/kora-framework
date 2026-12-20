"""Contract tests: YAML connector commands against the system's OpenAPI description."""
import shutil
from pathlib import Path
import httpx
import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def erp(tmp_path, monkeypatch):
    from kora import gateway
    gateway.REGISTRY.clear()
    shutil.copy(ROOT / "examples/gateways/erp.yaml", tmp_path / "erp.yaml")
    shutil.copy(ROOT / "examples/gateways/erp-openapi.yaml", tmp_path / "erp-openapi.yaml")
    monkeypatch.setenv("ERP_URL", "https://erp.example.com/api")
    return tmp_path


def check(folder, client=None):
    from kora import contracts, gateway
    from kora.connectors import load_connector
    gateway.REGISTRY.clear()
    load_connector(folder / "erp.yaml", client)
    return contracts.check_all(gateway.REGISTRY)


def test_example_connector_fits_its_system(erp):
    issues, checked = check(erp)
    assert checked == ["erp"] and issues == []


def change(folder, fn):
    p = folder / "erp-openapi.yaml"
    spec = yaml.safe_load(p.read_text())
    fn(spec)
    p.write_text(yaml.safe_dump(spec))


def test_renamed_path_is_an_error(erp):
    change(erp, lambda s: s["paths"].__setitem__("/sales-orders", s["paths"].pop("/orders")))
    issues, _ = check(erp)
    assert [(i.command, i.level) for i in issues] == [("orders.open", "error")] and "not in the system" in issues[0].text


def test_new_required_field_and_removed_method(erp):
    def f(s):
        s["components"]["schemas"]["QuoteIn"]["required"].append("currency")
        s["paths"]["/orders"]["post"] = s["paths"]["/orders"].pop("get")
    change(erp, f)
    texts = {i.command: i.text for i in check(erp)[0]}
    assert "GET not allowed" in texts["orders.open"] and "'currency' is required" in texts["quote.create"]


def test_new_required_query_and_unknown_field(erp):
    def f(s):
        s["paths"]["/orders"]["get"]["parameters"].append({"name": "company", "in": "query", "required": True})
        s["components"]["schemas"]["QuoteIn"]["properties"].pop("requested_by")
        s["components"]["schemas"]["QuoteIn"]["additionalProperties"] = False
    change(erp, f)
    lines = [i.line() for i in check(erp)[0]]
    assert any("ERROR erp.orders.open: query parameter 'company'" in l for l in lines)
    assert any("ERROR erp.quote.create: body field 'requested_by' is unknown" in l for l in lines)


def test_live_description_is_fetched_with_the_connector_credentials(erp, monkeypatch):
    monkeypatch.setenv("ERP_CLIENT_ID", "id"); monkeypatch.setenv("ERP_CLIENT_SECRET", "sec")
    spec = (erp / "erp-openapi.yaml").read_text()
    seen = []
    def handler(req):
        seen.append(req)
        if req.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "t", "expires_in": 3600})
        return httpx.Response(200, text=spec)
    p = erp / "erp.yaml"
    p.write_text(p.read_text().replace("openapi: erp-openapi.yaml", "openapi: /openapi.yaml"))
    issues, checked = check(erp, httpx.Client(transport=httpx.MockTransport(handler)))
    assert issues == [] and str(seen[-1].url) == "https://erp.example.com/api/openapi.yaml"
    assert seen[-1].headers["authorization"] == "Bearer t"


def test_unreadable_description_is_reported(erp):
    (erp / "erp-openapi.yaml").unlink()
    issues, _ = check(erp)
    assert issues[0].level == "error" and "not readable" in issues[0].text


def test_bench_runs_without_errors():
    """The load measurement itself: KORA in its own process, offline engine, a few people at once."""
    from kora.bench import run
    r = run(users=8, questions=1, poll=0.1)
    assert r["errors"] == 0 and r["requests"] == 8 and r["jobs"] >= 1
    assert r["queue_wait_p95"] < 0.5
