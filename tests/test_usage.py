"""Usage (1.16): tokens by model, skill and day, and their cost where kora.yaml names prices. Numbers, no names."""
import json
import time

import pytest
import yaml

from kora import schema
from test_audit_193 import QUOTE, ask, app, start  # noqa: F401  (fixture)

H = lambda u: {"X-KORA-User": u}  # noqa: E731


def test_every_job_is_counted_by_model_and_skill(app):
    c, k = app
    work = k.engine.work

    def counted(*a, **kw):                           # the offline engine calls no model and so reports no tokens
        r = work(*a, **kw)
        r.tokens_in, r.tokens_out = 1200, 300
        return r
    k.engine.work = counted
    ask(c, "sam", QUOTE)
    ask(c, "alex", "how many lamps are in stock?")
    u = c.get("/v1/admin/usage", headers=H("robin")).json()
    jobs = k.store.q("SELECT skill, model, tokens_in, tokens_out FROM jobs WHERE status='done'")
    assert jobs and u["total"]["tokens"] == 1500 * len(jobs) == sum(j["tokens_in"] + j["tokens_out"] for j in jobs)
    assert u["total"]["tokens_in"] == sum(j["tokens_in"] for j in jobs) and u["total"]["calls"] == len(jobs)
    assert {(s["skill"], s["model"]) for s in u["skills"]} == {(j["skill"], j["model"]) for j in jobs}
    assert sum(m["tokens"] for m in u["models"]) == u["total"]["tokens"] and all(m["platform"] for m in u["models"])
    assert len(u["daily"]) == 30 and u["daily"][-1]["tokens"] == u["total"]["tokens"] and u["daily"][0]["tokens"] == 0
    assert u["priced"] is True and u["currency"] == "USD" and u["total"]["cost"] > 0          # the demo company names prices
    k.cfg.budget = {}                                                                        # without prices: tokens, no money
    u = c.get("/v1/admin/usage", headers=H("robin")).json()
    assert u["priced"] is False and u["currency"] is None and u["budget"]["share"] is None and u["total"]["cost"] == 0
    assert u["total"]["tokens"] == 1500 * len(jobs) == u["total"]["unpriced"]


def test_the_numbers_name_no_person_and_no_text(app):
    c, k = app
    ask(c, "alex", "stock of ZQSECRET lamps")
    text = json.dumps(c.get("/v1/admin/usage", headers=H("robin")).json()) + json.dumps(k.store.q("SELECT * FROM usage"))
    assert "ZQSECRET" not in text and "alex" not in text
    assert {col for col, _ in __import__("kora.store", fromlist=["TABLES"]).TABLES["usage"]} == {
        "id", "day", "kind", "model", "skill", "calls", "requests", "tokens_in", "tokens_out", "cache_read", "cache_write"}


def test_only_people_who_watch_the_load_see_the_usage(app):
    c, _ = app
    assert c.get("/v1/admin/usage", headers=H("alex")).status_code == 403
    assert c.get("/v1/admin/usage", headers=H("kim")).status_code == 403
    assert c.get("/v1/admin/usage", headers=H("lee")).status_code == 200          # operations: monitor, no admin
    assert c.get("/v1/admin/usage?days=0", headers=H("robin")).status_code == 422
    assert c.get("/v1/admin/usage?days=7", headers=H("robin")).json()["days"] == 7


def test_prices_turn_tokens_into_cost_and_a_share_of_the_month(tmp_path, monkeypatch):
    c, k = start(tmp_path, monkeypatch)
    try:
        k.cfg.budget = {"currency": "eur", "month": 2, "prices": {"sonnet": {"in": 3, "out": 15}}}
        day = time.strftime("%Y-%m-%d", time.gmtime())
        k.store.count_usage("worker", "sonnet", "quote-maker", 100_000, 20_000)
        k.store.count_usage("worker", "sonnet", "quote-maker", 100_000, 20_000)
        k.store.count_usage("orchestrator", "sonnet", "", 10_000, 1_000)
        k.store.count_usage("worker", "haiku", "stock-keeper", 50_000, 5_000)          # no price for it
        u = c.get("/v1/admin/usage?days=7", headers=H("robin")).json()
        assert u["currency"] == "EUR" and u["priced"] is True
        sonnet = next(m for m in u["models"] if m["model"] == "sonnet")
        assert sonnet["calls"] == 3 and sonnet["cost"] == pytest.approx((210_000 * 3 + 41_000 * 15) / 1e6) and sonnet["unpriced"] == 0
        haiku = next(m for m in u["models"] if m["model"] == "haiku")
        assert haiku["cost"] == 0 and haiku["unpriced"] == 55_000 and haiku["price"] is None
        assert u["total"]["cost"] == pytest.approx(sonnet["cost"]) and u["total"]["unpriced"] == 55_000
        assert u["budget"]["month"] == 2 and u["budget"]["share"] == pytest.approx(sonnet["cost"] / 2, abs=1e-4)
        assert {x["kind"] for x in u["kinds"]} == {"worker", "orchestrator"}
        assert [s["skill"] for s in u["skills"]] == ["quote-maker", "stock-keeper"]      # no row for the orchestrator
        assert u["daily"][-1]["day"] == day and len(k.store.q("SELECT id FROM usage")) == 3   # one row per day, kind, model, skill
    finally:
        k.stop()


def test_old_numbers_fall_out_of_the_period_and_are_deleted_after_400_days(app):
    c, k = app
    old = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 40 * 86400))
    ancient = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 500 * 86400))
    for day in (old, ancient):
        k.store.x("INSERT INTO usage(day,kind,model,skill,calls,tokens_in,tokens_out) VALUES(?,?,?,?,1,?,?)", (day, "worker", "haiku", "x", 10, 5))
    assert c.get("/v1/admin/usage?days=30", headers=H("robin")).json()["total"]["tokens"] == 0
    assert c.get("/v1/admin/usage?days=90", headers=H("robin")).json()["total"]["tokens"] == 15
    k.store.purge()
    assert [r["day"] for r in k.store.q("SELECT day FROM usage")] == [old]


def test_a_failing_count_does_not_fail_the_job(app, monkeypatch):
    c, k = app
    monkeypatch.setattr(k.store, "count_usage", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("down")))
    r = ask(c, "alex", "how many lamps are in stock?")
    assert r.status_code == 200 and r.json()["status"] == "answered", r.text
    assert k.store.q("SELECT count(*) n FROM jobs WHERE status='done'")[0]["n"] >= 1


def test_the_budget_section_of_kora_yaml_is_checked():
    base = yaml.safe_load("company: X\nbudget:\n  currency: EUR\n  month: 50\n  prices:\n    sonnet: {in: 3, out: 15}\n")
    assert schema.kora_yaml(base)["budget"]["prices"]["sonnet"] == {"in": 3, "out": 15}
    for bad, word in (({"currency": "Euro"}, "three letters"), ({"month": 0}, "above 0"), ({"prices": {"sonnet": {"in": 3}}}, "out"),
                      ({"prices": {"sonnet": {"in": "3", "out": 1}}}, "number"), ({"limit": 5}, "unknown key"), ({"prices": [1]}, "map")):
        with pytest.raises(ValueError, match=word):
            schema.kora_yaml({"company": "X", "budget": bad})
