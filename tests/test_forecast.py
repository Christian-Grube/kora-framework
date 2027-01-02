"""1.43: what a schedule entry is likely to cost in a month, and what fewer runs would change. Numbers, no names."""
import json
import time

import pytest

from kora import forecast
from test_audit_193 import app  # noqa: F401  (fixture)

H = lambda u: {"X-KORA-User": u}  # noqa: E731
HOUR = 3600
PRICES = {"prices": {"sonnet": {"in": 4, "out": 20}}, "currency": "eur"}


def past(k, skill, runs, tokens_out=1000, model="sonnet", step=HOUR):
    """runs: tokens read per run, oldest first. 0 is a run whose pre-check found nothing, None one that failed."""
    now = time.time()
    k.store.x("DELETE FROM jobs")
    k.store.x("DELETE FROM usage")
    for i, t in enumerate(runs):
        status = "failed" if t is None else "done" if t else "empty"
        k.store.x("INSERT INTO jobs(skill,task,source,user,status,model,tokens_in,tokens_out,created) VALUES(?,?,?,?,?,?,?,?,?)",
                  (skill, "", "schedule", "kora-scheduler", status, model, t or 0, tokens_out if t else 0, now - (len(runs) - i) * step))
        if t:
            k.store.count_usage("worker", model, skill, t, tokens_out)


def plan(k, cron="0 * * * *", skill="customer-mail"):
    k.cfg.schedule = [{"skill": skill, "cron": cron, "task": ""}]
    k.cfg.budget = PRICES


def test_runs_without_work_cost_nothing(app):  # noqa: F811
    _, k = app
    plan(k)
    past(k, "customer-mail", [100_000, 0, 0, 0] * 50)
    f = forecast.build(k)[0]
    assert f["runs"] in (719, 720, 721) and f["seen"] == 200 and f["seen_working"] == 50
    assert f["working"] == pytest.approx(f["runs"] / 4, abs=0.1)
    assert f["per_run"] == pytest.approx(0.42) and f["month"] == pytest.approx(f["runs"] / 4 * 0.42, abs=0.01)
    assert f["currency"] == "EUR" and f["early"] is False


def test_fewer_runs_save_only_what_every_run_takes(app):  # noqa: F811
    _, k = app
    plan(k)
    past(k, "customer-mail", [50_000, 150_000, 0, 0] * 50, tokens_out=0)       # every second hour pair has work
    f = forecast.build(k)[0]
    half, quarter = f["less_often"]
    assert half["factor"] == 2 and half["working"] == pytest.approx(f["working"] / 2, abs=0.1)
    # mean 100000, smallest 50000: half of a run is there every time, and half of the runs fall away
    assert half["month"] == pytest.approx(f["month"] * 0.75, rel=0.001)
    assert quarter["month"] == pytest.approx(half["month"], rel=0.001)          # a run every four hours always finds work
    past(k, "customer-mail", [80_000, 0, 0, 0, 0, 0, 0, 0] * 30, tokens_out=0)  # alone every eight hours: nothing to share
    f = forecast.build(k)[0]
    assert [o["month"] for o in f["less_often"]] == [pytest.approx(f["month"], rel=0.001)] * 2


def test_a_changed_interval_does_not_halve_the_work(app):  # noqa: F811
    _, k = app
    runs = [50_000, 150_000, 0, 0] * 50
    plan(k)
    past(k, "customer-mail", runs, tokens_out=0)
    hourly = forecast.build(k)[0]
    plan(k, "0 */2 * * *")                                     # the history is still the one of every hour
    f = forecast.build(k)[0]
    assert f["runs"] in (359, 360, 361) and f["month"] == pytest.approx(hourly["less_often"][0]["month"], rel=0.01)


def test_little_to_go_on_is_said(app):  # noqa: F811
    _, k = app
    plan(k)
    past(k, "customer-mail", [])
    assert forecast.build(k) == [None]
    past(k, "customer-mail", [None, 1000, 0])                 # the failed run says nothing about the work
    f = forecast.build(k)[0]
    assert f["seen"] == 2 and f["early"] is True and f["less_often"] == []
    assert f["month"] is None and f["working"] is None and f["per_run"]          # three hours are no day: no number for the month
    past(k, "customer-mail", [1000, 0] * 15)
    f = forecast.build(k)[0]
    assert f["month"] > 0 and f["early"] is True
    past(k, "customer-mail", [0] * 24 * 8)                    # never anything to do: no cost, and that is known
    f = forecast.build(k)[0]
    assert f["month"] == 0 and f["working"] == 0 and f["less_often"] == []


def test_without_a_price_there_are_tokens_and_no_money(app):  # noqa: F811
    _, k = app
    plan(k)
    past(k, "customer-mail", [1000] * 30, model="other")
    f = forecast.build(k)[0]
    assert f["month"] is None and f["per_run"] is None and f["tokens"] == f["runs"] * 2000 and f["less_often"] == []


def test_a_daily_entry_gets_no_advice_and_what_came_from_the_cache_is_cheaper(app):  # noqa: F811
    _, k = app
    plan(k, "0 19 * * *")
    past(k, "customer-mail", [100_000] * 10, tokens_out=0, step=24 * HOUR)
    k.store.x("UPDATE usage SET cache_read=tokens_in")
    f = forecast.build(k)[0]
    assert f["runs"] == 30 and f["month"] == pytest.approx(30 * 0.04) and f["less_often"] == []


def test_the_schedule_shows_it_and_never_fails_because_of_it(app, monkeypatch):  # noqa: F811
    c, k = app
    past(k, "customer-mail", [1000, 0])
    rows = c.get("/v1/admin/schedule", headers=H("robin")).json()
    assert rows[0]["forecast"]["seen"] == 2 and rows[1]["forecast"] is None
    assert "kora-scheduler" not in json.dumps(rows[0]["forecast"])
    monkeypatch.setattr(forecast, "build", lambda kora: 1 / 0)
    rows = c.get("/v1/admin/schedule", headers=H("robin")).json()
    assert [r["forecast"] for r in rows] == [None, None] and rows[0]["next_run"]
