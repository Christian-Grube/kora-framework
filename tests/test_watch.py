"""1.19: the watch. Fixed rules over numbers: work that runs twice, work left lying, money that goes unseen."""
import json
import time

from kora import gateway, watch
from test_audit_193 import QUOTE, ask, app, start  # noqa: F401  (fixture)

H = lambda u: {"X-KORA-User": u}  # noqa: E731
DAY = 86400


def rules(k):
    return {f["rule"]: f for f in watch.findings(k)}


def job(k, skill, status="done", source="schedule", tokens=5000, age=600):
    now = time.time()
    return k.store.x("INSERT INTO jobs(skill,source,user,status,tokens_in,tokens_out,created,finished) VALUES(?,?,?,?,?,?,?,?)",
                     (skill, source, "kora-scheduler", status, tokens, 0, now - age, now - age + 5))


def test_a_quiet_installation_has_no_findings(app):
    c, k = app
    ask(c, "alex", "how many lamps are in stock?")
    assert watch.findings(k) == []
    assert c.get("/v1/admin/watch", headers=H("robin")).json()["findings"] == []
    assert c.get("/api/status", headers=H("robin")).json()["watch"] == 0


def test_a_scheduled_skill_that_runs_again_and_again_for_nothing(app):
    _, k = app
    for _ in range(2):
        job(k, "customer-mail")
    assert "repeat" not in rules(k)                                # twice is not yet a pattern
    job(k, "customer-mail")
    f = rules(k)["repeat"]
    assert (f["subject"], f["runs"], f["tokens"]) == ("customer-mail", 3, 15000) and "customer-mail" in f["text"]
    for _ in range(3):                                             # a skill that only reads may run as often as it likes
        job(k, "stock-keeper")
    assert [x["subject"] for x in watch.findings(k) if x["rule"] == "repeat"] == ["customer-mail"]
    a = k.store.add_approval(job=k.store.q("SELECT max(id) i FROM jobs WHERE skill='customer-mail'")[0]["i"], user="x",
                             gateway="mailbox", command="reply.draft", summary="Reply", payload={})
    assert "repeat" not in rules(k) and a                          # something new came of it


def test_runs_without_tokens_are_no_finding(app):
    _, k = app
    for _ in range(5):
        job(k, "customer-mail", status="empty", tokens=0)          # the pre-check said: nothing to do
    assert watch.findings(k) == []


def test_drafts_about_the_same_thing(app):
    _, k = app
    add = lambda **kw: k.store.add_approval(job=1, user="x", gateway="mailbox", command="reply.draft", payload={}, **kw)  # noqa: E731
    a, b = add(summary="Reply to A", key="reply to mail 2"), add(summary="Reply to A, other words", key="reply to mail 2")
    add(summary="Reply to B", key="reply to mail 3")
    f = rules(k)["duplicates"]
    assert (f["subject"], f["n"], f["drafts"]) == ("mailbox.reply.draft", 2, [a, b])


def test_work_left_lying(app):
    _, k = app
    job(k, "stock-keeper", status="running", source="prompt", age=45 * 60)
    k.store.add_approval(job=1, user="x", gateway="shop", command="quote.draft", summary="Quote", payload={})
    k.store.x("UPDATE approvals SET expires=?", (time.time() + 5 * 3600,))
    r = rules(k)
    assert r["stuck"]["n"] == 1 and 44 <= r["stuck"]["minutes"] <= 46
    assert r["expiring"]["n"] == 1 and r["expiring"]["hours"] in (4, 5) and r["expiring"]["level"] == "info"


def test_the_planner_leaving_things_out_and_failing_skills(app):
    _, k = app
    for kind in ("plan.left_out", "plan.left_out", "plan.cut"):
        k.store.audit(user="alex", job=None, skill=None, kind=kind)
    for s in ("failed", "failed", "done", "done", "failed"):
        job(k, "sales-report", status=s, source="prompt", tokens=0)
    r = rules(k)
    assert (r["planner"]["left_out"], r["planner"]["cut"]) == (2, 1)
    assert (r["failures"]["subject"], r["failures"]["failed"], r["failures"]["runs"]) == ("sales-report", 3, 5)


def usage(k, skill, days_ago, runs, tin, requests=None, read=0):
    day = time.strftime("%Y-%m-%d", time.gmtime(time.time() - days_ago * DAY))
    k.store.x("INSERT INTO usage(day,kind,model,skill,calls,requests,tokens_in,tokens_out,cache_read,cache_write) VALUES(?,?,?,?,?,?,?,0,?,0)",
              (day, "worker", "sonnet", skill, runs, requests or runs, tin, read))


def test_a_skill_that_got_dearer_and_a_cache_that_is_not_read(app):
    _, k = app
    usage(k, "quote-writer", 10, 10, 50_000)                       # 5,000 per run the week before
    usage(k, "quote-writer", 1, 10, 90_000, requests=40)           # 9,000 now, four requests per run, nothing from the cache
    usage(k, "sales-report", 10, 10, 20_000)
    usage(k, "sales-report", 1, 10, 22_000, requests=30, read=15_000)
    r = {(f["rule"], f["subject"]): f for f in watch.findings(k)}
    j = r[("cost_jump", "quote-writer")]
    assert (j["before"], j["now"], j["factor"]) == (5000, 9000, 1.8)
    assert r[("cache", "quote-writer")]["share"] == 0 and ("cache", "sales-report") not in r and ("cost_jump", "sales-report") not in r
    k.cfg.prompt_cache = "off"                                     # switched off on purpose: no finding about it
    assert ("cache", "quote-writer") not in {(f["rule"], f["subject"]) for f in watch.findings(k)}


def test_the_budget(app):
    _, k = app
    k.cfg.budget = {**k.cfg.budget, "month": 1}
    usage(k, "quote-writer", 0, 5, 400_000)                        # 1.20 at the demo's price for sonnet
    f = rules(k)["budget_reached"]
    assert f["spent"] >= 1 and f["month"] == 1 and f["currency"] == "USD"


def test_new_findings_go_to_the_audit_and_the_webhook_once(app, monkeypatch):
    _, k = app
    sent = []
    monkeypatch.setattr(gateway, "notify", lambda event, data: sent.append((event, data)))
    for _ in range(3):
        job(k, "customer-mail")
    k.watch.sweep(), k.watch.sweep()                               # the scheduler may have been first: once in any case
    assert k.watch.sweep() == []
    assert len(sent) == 1 and sent[0][0] == "watch.finding" and sent[0][1]["subject"] == "customer-mail"
    a = k.store.q("SELECT skill, detail FROM audit WHERE kind='watch.finding'")
    assert len(a) == 1 and a[0]["skill"] == "customer-mail" and json.loads(a[0]["detail"])["runs"] == 3
    k.store.x("DELETE FROM jobs WHERE skill='customer-mail'")      # gone, and back later: reported again
    assert k.watch.sweep() == []
    for _ in range(3):
        job(k, "customer-mail")
    k.watch.sweep()
    assert len(sent) == 2


def test_the_watch_needs_the_monitor_right_and_shows_no_person(app):
    c, k = app
    assert c.get("/v1/admin/watch", headers=H("alex")).status_code == 403
    assert c.get("/v1/admin/watch", headers=H("lee")).status_code == 200
    ask(c, "sam", QUOTE)
    job(k, "stock-keeper", status="running", source="prompt", age=3600)
    text = json.dumps(c.get("/v1/admin/watch", headers=H("lee")).json())
    assert "sam" not in text and "Bayside" not in text and "stuck" in text
    assert "watch" not in c.get("/api/status", headers=H("alex")).json()
