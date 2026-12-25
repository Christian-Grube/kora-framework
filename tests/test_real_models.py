"""1.18: what a test with real models found. A model words the same draft differently each time, decides slower
than a human clicks, and fails after it was paid."""
import json
import time

from kora import engine, runtime
from kora.gateway import find
from test_audit_193 import QUOTE, ask, app, start  # noqa: F401  (fixture)

H = lambda u: {"X-KORA-User": u}  # noqa: E731


class Ctx:
    user, scope = "sam", {}


def test_a_draft_about_the_same_thing_waits_once_however_it_is_worded(app):
    _, k = app
    s = k.store
    a = s.add_approval(job=1, user="sam", gateway="mailbox", command="reply.draft", summary="Reply", payload={"text": "Hello"},
                       key="reply to mail 2")
    assert s.open_draft_like("mailbox", "reply.draft", {"text": "Hi there, other words"}, key="reply to mail 2") == a
    assert s.open_draft_like("mailbox", "reply.draft", {"text": "Hello"}, key="reply to mail 3") is None
    assert s.open_draft_like("mailbox", "reply.draft", {"text": "Hello"}) == a               # no key: the same payload
    assert s.open_draft_like("mailbox", "reply.draft", {"text": "Other"}) is None


def test_a_mail_with_a_draft_is_not_offered_to_the_next_run(app):
    count, unanswered, draft = (find(f"mailbox.{n}")[1].fn for n in ("inbox.open", "inbox.unanswered", "reply.draft"))
    n = len(count(Ctx()))
    assert n >= 2 and "reply to mail 2" in count(Ctx()) and len(unanswered(Ctx())) == n
    assert count(Ctx()) == [] and len(unanswered(Ctx())) == n       # read once: no second run wakes up, a person still sees them
    d = draft(Ctx(), mail_id=2, text="Thanks")
    assert d["key"] == "reply to mail 2"
    assert 2 not in [m["id"] for m in unanswered(Ctx())] and len(unanswered(Ctx())) == n - 1


def test_products_with_an_order_draft_do_not_wake_the_reorder_run_again(app):
    count, draft = find("warehouse.below_min.open")[1].fn, find("purchasing.po.draft")[1].fn
    due = count(Ctx())
    assert len(due) == 1
    assert draft(Ctx())["key"] == due[0]                 # the pre-check names the work by the key its draft gets
    assert count(Ctx()) == [] and find("warehouse.below_min")[1].fn(Ctx())       # a person still sees what is low


def test_the_approver_sees_the_margin_of_a_quote(app):
    quote = find("shop.quote.draft")[1].fn
    low = quote(Ctx(), customer="Bayside High", product="neon windbreakers", quantity=120, discount_percent=30)["summary"]
    assert "BELOW the 30 % floor" in low and "margin 3.0 %" in low
    assert "BELOW" not in quote(Ctx(), customer="Bayside High", product="56k modem", quantity=2)["summary"]


def test_products_are_found_the_way_people_name_them(app):
    stock, margin = find("warehouse.stock.get")[1].fn, find("books.margin")[1].fn
    assert stock(Ctx(), "see-through pager")[0]["sku"] == "PAGE-CL"
    assert stock(Ctx(), "glow yo-yo")[0]["sku"] == "YOYO-GL"
    assert margin(Ctx(), "cassette tapes")["product"] == "Cassette tape C90"
    assert stock(Ctx(), "hoverboard") == []


def test_a_job_that_fails_after_the_model_answered_is_still_counted(app):
    c, k = app

    def broken(*a, **kw):
        e = RuntimeError("the platform went away")
        used = engine._Sum()
        for _ in range(3):
            used.add(300, 100 / 3)
        used.tout = 100
        engine._spent(e, used)
        raise e
    k.engine.work = broken
    ask(c, "alex", "how many lamps are in stock?")
    u = c.get("/v1/admin/usage", headers=H("robin")).json()
    assert u["total"]["tokens"] == 1000 and u["skills"][0]["requests"] == 3 and u["skills"][0]["calls"] == 1
    assert k.store.q("SELECT tokens_in FROM jobs WHERE status='failed'")[0]["tokens_in"] == 900


def test_usage_says_what_one_run_takes_and_what_a_cheaper_model_would_cost(app):
    c, k = app
    work = k.engine.work

    def counted(*a, **kw):
        r = work(*a, **kw)
        r.tokens_in, r.tokens_out, r.requests = 6000, 1000, 4
        return r
    k.engine.work = counted
    ask(c, "sam", QUOTE)
    s = next(x for x in c.get("/v1/admin/usage", headers=H("robin")).json()["skills"] if x["skill"] == "quote-writer")
    p = k.cfg.budget["prices"]
    assert s["per_run"] == {"tokens": 7000, "requests": 4.0, "cost": round((6000 * p[s["model"]]["in"] + 1000 * p[s["model"]]["out"]) / 1e6, 5)}
    assert s["on_other"] and all(o["cost"] < s["cost"] and 0 < o["saves"] < 1 for o in s["on_other"])
    assert s["on_other"] == sorted(s["on_other"], key=lambda o: o["cost"]) and s["model"] not in [o["model"] for o in s["on_other"]]


def test_the_planner_is_told_about_drafts_the_limit_and_what_it_leaves_out(app):
    _, k = app
    text = runtime.ROUTER.format(company="X", max_jobs=runtime.MAX_PLAN_JOBS, catalog="", knowledge="")
    assert "is held until the draft is decided" in text and "at most 12 jobs" in text and '"not_planned"' in text
    me = type("I", (), {"roles": ["sales"], "user": "sam"})()
    cat = k.catalog_text(k._catalog(me))
    assert "quote-writer (allowed: yes, drafts)" in cat and "stock-keeper (allowed: yes)" in cat


def test_what_the_planner_left_out_reaches_the_person(app):
    c, k = app
    plan = k.engine.plan
    k.engine.plan = lambda q, cat: {**plan(q, cat), "not_planned": "the mail to the customer: no skill of yours sends mail"}
    r = ask(c, "alex", "how many lamps are in stock?")
    assert r.json()["answer"].rstrip().endswith("Not planned: the mail to the customer: no skill of yours sends mail")
    assert k._left_out == {}


def test_a_later_step_and_the_answer_learn_what_became_of_the_draft(app):
    c, k = app
    r = ask(c, "sam", QUOTE)
    a = k.store.q("SELECT id, job FROM approvals ORDER BY id DESC")[0]
    job = {"id": 0, "task": "write the mail", "waits_for": json.dumps([a["job"]]), "user": "sam", "skill": "customer-mail"}
    assert "still waits for approval" in k._task_with_earlier(job)
    assert c.post(f"/api/approvals/{a['id']}/approve", headers=H("robin")).status_code == 200
    assert f"Draft #{a['id']} (quote.draft) was approved by a human and carried out." in k._task_with_earlier(job)
