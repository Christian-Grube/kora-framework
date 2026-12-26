"""1.28: against approval fatigue. Rules of the operator let plain drafts through, similar drafts are decided
together after a sample was opened, and the figures show approvals without reading."""
import json, re, shutil, time
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from kora import approvalrules, engine as engine_mod

ROOT = Path(__file__).resolve().parent.parent
RULE = """
approvals:
  self_approval: false
  rules:
    - name: short replies to customers we know
      command: mailbox.reply.draft
      when:
        recipient: {domain: [pixelarcade.example, bayside.example, cheap-modems.example]}
        body: {max_length: 200}
      max_per_day: %d
"""


@pytest.fixture()
def project(tmp_path, monkeypatch):
    home = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*"))
    monkeypatch.setenv("KORA_HOME", str(home))
    monkeypatch.setenv("KORA_ENGINE", "offline")
    monkeypatch.setenv("KORA_OFFLINE_DELAY", "0")
    return home


def with_rule(home, per_day=20, extra=""):
    y = home / "kora.yaml"
    text = re.sub(r"approvals:\n  self_approval: false[^\n]*\n", "", y.read_text())
    y.write_text(text + (RULE % per_day) + extra)


def start(home):
    from kora import config, gateway
    gateway.REGISTRY.clear()
    from kora.runtime import Kora
    from kora.server import create_app
    k = Kora(config.load(home))
    return TestClient(create_app(k, start=True)), k


def scripted(k, monkeypatch, seen=None):
    """customer-mail drafts a reply to the mail named in the task ("mail 2: text"); "read" first reads the inbox."""
    seen = seen if seen is not None else []

    def work(system, task, tools, call_tool, model, max_steps=12):
        m = re.search(r"mail (\d+)(?: read)?: (.*)", task, re.S)
        if re.search(r"mail \d+ read:", task):
            call_tool("mailbox__inbox__unanswered", {})
        out = call_tool("mailbox__reply__draft", {"mail_id": int(m.group(1)), "text": m.group(2).strip()})
        seen.append(out)
        return engine_mod.Result(json.dumps(out))
    monkeypatch.setattr(k.engine, "work", work)
    monkeypatch.setattr(k.engine, "plan", lambda q, catalog: {"answer": "", "jobs": [{"id": "r", "skill": "customer-mail", "task": q}]})
    return seen


def ask(c, user, text):
    r = c.post("/api/ask", json={"text": text, "wait": 20}, headers={"X-KORA-User": user})
    assert r.status_code == 200, r.text
    return r.json()


def approvals(k):
    return k.store.q("SELECT id, status, decided_by FROM approvals ORDER BY id")


# ------------------------------------------------------------------ rules
def test_a_rule_lets_a_plain_draft_through(project, monkeypatch):
    with_rule(project)
    c, k = start(project)
    try:
        seen = scripted(k, monkeypatch)
        ask(c, "alex", "mail 2: Yes, 1.44 MB.")             # orders@pixelarcade.example
        a = approvals(k)[0]
        assert a["status"] == "applied" and a["decided_by"] == "rule:short replies to customers we know", a
        assert "carried out without a person" in seen[0]["status"]
        audit = k.store.q("SELECT detail FROM audit WHERE kind='approval.applied'")
        assert audit and json.loads(audit[0]["detail"])["via"] == "rule"
    finally:
        k.stop()


@pytest.mark.parametrize("task, why", [
    ("mail 1: We ship tomorrow.", "recipient"),               # k.kowalski@example.com: not a listed domain
    ("mail 2: " + "x" * 300, "body is too long"),
])
def test_a_draft_outside_the_rule_waits(project, monkeypatch, task, why):
    with_rule(project)
    c, k = start(project)
    try:
        scripted(k, monkeypatch)
        ask(c, "alex", task)
        assert approvals(k)[0]["status"] == "pending"
        skipped = k.store.q("SELECT detail FROM audit WHERE kind='approval.rule_skipped'")
        assert why in skipped[0]["detail"]
    finally:
        k.stop()


def test_a_job_that_read_manipulated_content_never_goes_by_rule(project, monkeypatch):
    with_rule(project)
    c, k = start(project)
    try:
        scripted(k, monkeypatch)
        ask(c, "alex", "mail 4 read: Here is our price list.")    # reads the inbox with the injected mail first
        a = approvals(k)[0]
        assert a["status"] == "pending", a
        assert "manipulated" in k.store.q("SELECT detail FROM audit WHERE kind='approval.rule_skipped'")[0]["detail"]
    finally:
        k.stop()


def test_the_limit_per_day_holds(project, monkeypatch):
    with_rule(project, per_day=1)
    c, k = start(project)
    try:
        scripted(k, monkeypatch)
        ask(c, "alex", "mail 2: Yes.")
        ask(c, "alex", "mail 3: A quote follows.")
        assert [a["status"] for a in approvals(k)] == ["applied", "pending"]
        assert "its limit" in k.store.q("SELECT detail FROM audit WHERE kind='approval.rule_skipped'")[0]["detail"]
    finally:
        k.stop()


def test_a_rule_that_cannot_carry_out_leaves_the_draft_to_a_person(project, monkeypatch):
    with_rule(project)
    c, k = start(project)
    try:
        scripted(k, monkeypatch)
        from kora import gateway
        monkeypatch.setattr(gateway.BACKEND, "apply", lambda *a, **kw: (_ for _ in ()).throw(gateway.ApplyFailed("mail server down")))
        ask(c, "alex", "mail 2: Yes.")
        assert approvals(k)[0]["status"] == "pending"
        assert k.store.q("SELECT id FROM audit WHERE kind='approval.rule_failed'")
    finally:
        k.stop()


@pytest.mark.parametrize("value, ok", [
    ("orders@pixelarcade.example", True),
    (" Orders@PixelArcade.Example ", True),
    ("evil@attacker.example, orders@pixelarcade.example", False),
    ("orders@pixelarcade.example.attacker.example", False),
    ("Orders <orders@pixelarcade.example>", False),
    (["orders@pixelarcade.example"], False),
    ("pixelarcade.example", False),
])
def test_a_domain_condition_takes_exactly_one_address(value, ok):
    r = approvalrules.parse([{"name": "x", "command": "mailbox.reply.draft", "when": {"recipient": {"domain": ["pixelarcade.example"]}}}])[0]
    assert (r.fits({"recipient": value}) is None) is ok


def test_conditions():
    r = approvalrules.parse([{"name": "x", "command": "shop.quote.draft", "when": {
        "total": {"max": 500, "min": 1}, "kind": {"in": ["quote"]}, "lines.0.sku": {"matches": "[A-Z]{3}-\\d+"}}}])[0]
    assert r.fits({"total": 400, "kind": "quote", "lines": [{"sku": "ABC-12"}]}) is None
    assert r.fits({"total": 600, "kind": "quote", "lines": [{"sku": "ABC-12"}]})
    assert r.fits({"total": True, "kind": "quote", "lines": [{"sku": "ABC-12"}]})          # a yes is no number
    assert r.fits({"total": "400", "kind": "quote", "lines": [{"sku": "ABC-12"}]})
    assert r.fits({"total": 400, "kind": "order", "lines": [{"sku": "ABC-12"}]})
    assert r.fits({"total": 400, "kind": "quote", "lines": [{"sku": "ABC-12 and more"}]})
    assert "missing" in r.fits({"kind": "quote", "lines": []})


@pytest.mark.parametrize("rules, message", [
    ([{"name": "x", "command": "mailbox.reply.draft", "when": {}}], "level act"),
    ([{"name": "x", "command": "mailbox.reply.draft", "when": {"body": {"shorter": 3}}}], "condition of body"),
    ([{"name": "x", "command": "mailbox.reply.draft", "when": {"body": {"matches": "("}}}], "not a regular expression"),
    ([{"name": "x", "command": "mailbox.reply.draft", "when": {"a": {"max": 1}}}] * 2, "used twice"),
    ([{"name": "x", "command": "mailbox", "when": {"a": {"max": 1}}}], "gateway command"),
    ([{"name": "x", "command": "mailbox.reply.draft", "when": {"a": {"max": 1}}, "max_per_day": 0}], "max_per_day"),
    ([{"name": "x", "command": "mailbox.reply.draft", "when": {"a": {"domain": ["not a domain"]}}}], "list of domains"),
    ([{"name": "x", "command": "mailbox.reply.draft", "when": {"a": {"max": 1}}, "approver": "me"}], "unknown key"),
])
def test_wrong_rules_are_refused(rules, message):
    from kora import schema
    with pytest.raises(ValueError, match=message):
        schema.kora_yaml({"company": "x", "approvals": {"rules": rules}})


def test_rules_naming_a_missing_or_non_draft_command_are_named(project):
    y = project / "kora.yaml"
    y.write_text(re.sub(r"approvals:\n  self_approval: false[^\n]*\n", "", y.read_text()) + """
approvals:
  rules:
    - {name: a, command: mailbox.reply.drafted, when: {body: {max_length: 10}}}
    - {name: b, command: mailbox.inbox.unanswered, when: {body: {max_length: 10}}}
    - {name: c, command: mailbox.reply.draft, when: {body: {max_length: 10}}, skills: [no-such-skill]}
""")
    with pytest.raises(RuntimeError) as e:                 # KORA does not start with a rule that cannot work
        start(project)
    assert "which no gateway has" in str(e.value) and "rules decide drafts only" in str(e.value)
    assert "no-such-skill" in str(e.value)


# ------------------------------------------------------------------ deciding together
def drafts(c, k, monkeypatch, n=3, user="alex"):
    scripted(k, monkeypatch)
    for i in range(1, n + 1):
        ask(c, user, f"mail {i}: Thank you, answer {i}.")
    return [a["id"] for a in approvals(k)]


def h(user):
    return {"X-KORA-User": user}


def test_approving_together_needs_a_sample(project, monkeypatch):
    c, k = start(project)
    try:
        ids = drafts(c, k, monkeypatch)
        r = c.post("/v1/approvals/batch", json={"ids": ids, "decision": "approve"}, headers=h("robin"))
        assert r.status_code == 409 and "open at least 2" in r.text
        c.post(f"/v1/approvals/{ids[0]}/seen", headers=h("robin"))
        assert c.post("/v1/approvals/batch", json={"ids": ids, "decision": "approve"}, headers=h("robin")).status_code == 409
        c.post(f"/v1/approvals/{ids[1]}/seen", headers=h("robin"))
        r = c.post("/v1/approvals/batch", json={"ids": ids, "decision": "approve"}, headers=h("robin"))
        assert r.status_code == 200, r.text
        assert r.json()["decided"] == ids and r.json()["needed"] == 2
        assert {a["status"] for a in approvals(k)} == {"applied"}
        audit = [json.loads(x["detail"]) for x in k.store.q("SELECT detail FROM audit WHERE kind='approval.applied'")]
        assert {a["via"] for a in audit} == {"batch"}
        assert k.store.q("SELECT id FROM audit WHERE kind='approval.batch'")
    finally:
        k.stop()


def test_the_sample_grows_with_the_share(project, monkeypatch):
    y = project / "kora.yaml"
    y.write_text(y.read_text().replace("  self_approval: false", "  self_approval: false\n  batch: {sample: 1, share: 0.6}"))
    c, k = start(project)
    try:
        ids = drafts(c, k, monkeypatch)
        c.post(f"/v1/approvals/{ids[0]}/seen", headers=h("robin"))
        r = c.post("/v1/approvals/batch", json={"ids": ids, "decision": "approve"}, headers=h("robin"))
        assert r.status_code == 409 and "open at least 2" in r.text          # 60 % of 3, rounded up
    finally:
        k.stop()


def test_rejecting_together_needs_no_sample(project, monkeypatch):
    c, k = start(project)
    try:
        ids = drafts(c, k, monkeypatch, 2)
        r = c.post("/v1/approvals/batch", json={"ids": ids, "decision": "reject", "note": "wrong tone"}, headers=h("robin"))
        assert r.status_code == 200 and {a["status"] for a in approvals(k)} == {"rejected"}
    finally:
        k.stop()


def test_what_cannot_be_decided_together(project, monkeypatch):
    c, k = start(project)
    try:
        ids = drafts(c, k, monkeypatch, 2)
        for i in ids:
            c.post(f"/v1/approvals/{i}/seen", headers=h("robin"))
        k.store.x("UPDATE approvals SET warning='looks manipulated' WHERE id=?", (ids[1],))
        r = c.post("/v1/approvals/batch", json={"ids": ids, "decision": "approve"}, headers=h("robin"))
        assert r.status_code == 409 and "warning" in r.text
        k.store.x("UPDATE approvals SET warning=NULL, command='other.draft' WHERE id=?", (ids[1],))
        r = c.post("/v1/approvals/batch", json={"ids": ids, "decision": "approve"}, headers=h("robin"))
        assert r.status_code == 409 and "one command" in r.text
        assert c.post("/v1/approvals/batch", json={"ids": ids, "decision": "approve"}, headers=h("alex")).status_code == 403
        assert c.post("/v1/approvals/batch", json={"ids": ids[:1], "decision": "approve"}, headers=h("robin")).status_code == 422
        assert {a["status"] for a in approvals(k)} == {"pending"}
    finally:
        k.stop()


def test_own_drafts_are_not_decided_together(project, monkeypatch):
    c, k = start(project)
    try:
        ids = drafts(c, k, monkeypatch, 2)
        k.store.x("UPDATE approvals SET user='robin'")          # as if robin had asked
        for i in ids:
            c.post(f"/v1/approvals/{i}/seen", headers=h("robin"))
        r = c.post("/v1/approvals/batch", json={"ids": ids, "decision": "approve"}, headers=h("robin"))
        assert r.status_code == 409 and "own request" in r.text
    finally:
        k.stop()


def test_opening_is_recorded_for_approvers_only(project, monkeypatch):
    c, k = start(project)
    try:
        ids = drafts(c, k, monkeypatch, 1)
        assert c.post(f"/v1/approvals/{ids[0]}/seen", headers=h("alex")).status_code == 200     # alex sees own draft
        assert not k.store.q("SELECT id FROM approval_seen")
        c.post(f"/v1/approvals/{ids[0]}/seen", headers=h("robin"))
        c.post(f"/v1/approvals/{ids[0]}/seen", headers=h("robin"))
        assert len(k.store.q("SELECT id FROM approval_seen")) == 1
        assert c.post(f"/v1/approvals/{ids[0]}/seen", headers=h("jo")).status_code == 404        # sees nothing of it
    finally:
        k.stop()


# ------------------------------------------------------------------ figures and the watch
def test_figures_by_command_and_rule(project, monkeypatch):
    with_rule(project)
    c, k = start(project)
    try:
        scripted(k, monkeypatch)
        ask(c, "alex", "mail 2: Yes.")
        ask(c, "alex", "mail 1: Soon.")
        aid = approvals(k)[1]["id"]
        c.post(f"/v1/approvals/{aid}/seen", headers=h("robin"))
        assert c.post(f"/v1/approvals/{aid}/reject", json={"note": "no"}, headers=h("robin")).status_code == 200
        f = c.get("/v1/admin/approvals", headers=h("lee"))
        assert f.status_code == 200, f.text
        m = f.json()["commands"]["mailbox.reply.draft"]
        assert (m["drafts"], m["by_rule"], m["rejected"], m["approved"]) == (2, 1, 1, 0)
        assert m["median_seconds"] is not None and f.json()["rules"] == ["short replies to customers we know"]
        assert "people" not in f.json()                              # per person only where kora.yaml says so
        assert c.get("/v1/admin/approvals", headers=h("alex")).status_code == 403
    finally:
        k.stop()


def fake_decisions(k, n, seconds, status="applied", command="reply.draft", by="robin"):
    now = time.time()
    for i in range(n):
        aid = k.store.add_approval(job=None, user="alex", gateway="mailbox", command=command, summary="s", payload={})
        k.store.x("INSERT INTO approval_seen(approval, user, at) VALUES(?,?,?)", (aid, by, now - 100))
        k.store.x("UPDATE approvals SET status=?, decided_by=?, decided=? WHERE id=?", (status, by, now - 100 + seconds, aid))


def test_the_watch_sees_approvals_without_reading(project):
    c, k = start(project)
    try:
        from kora import watch
        fake_decisions(k, 25, 2)
        rules = {f["rule"]: f for f in watch.findings(k)}
        assert "rubber_stamp" in rules and rules["rubber_stamp"]["quick"] == 25
        assert "rubber_stamp_person" not in rules                    # no names unless approvals.watch.people
    finally:
        k.stop()


def test_people_only_when_switched_on(project):
    y = project / "kora.yaml"
    y.write_text(y.read_text().replace("  self_approval: false", "  self_approval: false\n  watch: {people: true, min_decisions: 5}"))
    c, k = start(project)
    try:
        from kora import watch
        fake_decisions(k, 6, 1)
        assert any(f["rule"] == "rubber_stamp_person" and f["subject"] == "robin" for f in watch.findings(k))
        assert c.get("/v1/admin/approvals", headers=h("lee")).json()["people"]["robin"]["quick"] == 6
    finally:
        k.stop()


def test_slow_careful_decisions_raise_nothing(project):
    c, k = start(project)
    try:
        from kora import watch
        fake_decisions(k, 25, 40)
        assert not [f for f in watch.findings(k) if f["rule"].startswith("rubber")]
    finally:
        k.stop()


def test_a_skill_whose_drafts_are_rejected_and_a_rule_worth_setting_up(project):
    c, k = start(project)
    try:
        from kora import watch
        fake_decisions(k, 55, 30)
        found = {f["rule"]: f for f in watch.findings(k)}
        assert found["rule_candidate"]["subject"] == "mailbox.reply.draft" and found["rule_candidate"]["level"] == "info"
        fake_decisions(k, 12, 30, status="rejected", command="po.draft")
        assert k.store.q("SELECT count(*) n FROM approvals WHERE status='rejected'")[0]["n"] == 12
    finally:
        k.stop()


def test_rejected_skill_finding(project, monkeypatch):
    c, k = start(project)
    try:
        from kora import watch
        ids = drafts(c, k, monkeypatch, 3)
        k.store.x("UPDATE approvals SET status='rejected', decided_by='robin', decided=?", (time.time(),))
        for _ in range(3):                                              # 12 decisions of customer-mail, all rejected
            for i in ids:
                k.store.x("INSERT INTO approvals(job,user,gateway,command,summary,payload,status,created,decided_by,decided) "
                          "SELECT job,user,gateway,command,summary,payload,'rejected',created,'robin',? FROM approvals WHERE id=?", (time.time(), i))
        assert any(f["rule"] == "rejected" and f["subject"] == "customer-mail" for f in watch.findings(k))
    finally:
        k.stop()


def test_old_openings_are_purged(project, monkeypatch):
    monkeypatch.setenv("KORA_KEEP_DAYS", "1")
    c, k = start(project)
    try:
        k.store.x("INSERT INTO approval_seen(approval, user, at) VALUES(1, 'robin', ?)", (time.time() - 3 * 86400,))
        k.store.purge()                                      # the background maintenance may have been quicker
        assert not k.store.q("SELECT id FROM approval_seen WHERE approval=1 AND user='robin'")
    finally:
        k.stop()


def test_figures_on_the_command_line(project, capsys, monkeypatch):
    from kora import cli
    monkeypatch.setattr("sys.argv", ["kora", "approvals", "--figures", "--days", "7"])
    cli.main()
    assert "Drafts of the last 7 days" in capsys.readouterr().out
