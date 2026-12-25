"""kora report: the figures of a period, and nothing that names a person or holds text."""
import json

import pytest

from kora import report
from test_audit_193 import ask, start


@pytest.fixture()
def app(tmp_path, monkeypatch):
    c, k = start(tmp_path, monkeypatch)
    yield c, k
    k.stop()


def test_the_report_counts_runs_drafts_and_refusals(app):
    c, k = app
    ask(c, "alex", "How much stock do we have? zebra-question")
    ask(c, "sam", "make a quote for Bayside High")
    ask(c, "alex", "sales figures for March 1996")                      # not in alex's roles
    draft = c.get("/v1/approvals", headers={"X-KORA-User": "robin"}).json()[0]
    assert c.post(f"/v1/approvals/{draft['id']}/reject", json={"note": "zebra-note"}, headers={"X-KORA-User": "robin"}).status_code == 200
    k.store.add_job(conversation=None, turn=None, skill="reorder-check", task="", source="schedule", ident=k.access.person_now("robin"),
                    model="haiku", profile="draft", status="empty")
    r = report.build(k, 30)
    by = {s["skill"]: s for s in r["skills"]}
    assert by["stock-keeper"]["runs"] == 1 and by["quote-writer"]["runs"] == 1
    assert by["sales-report"]["runs"] == 0 and by["sales-report"]["refused"] == 1
    assert by["reorder-check"]["ended_by_precheck"] == 1 and r["totals"]["precheck_share"] == 1.0
    assert r["totals"]["requests"] == 3 and r["stopped"]["requests_refused_by_role"] == 1
    assert r["drafts"]["drafts"] == 1 and r["drafts"]["rejected"] == 1 and r["drafts"]["approved_share"] == 0.0
    assert r["drafts"]["by_command"][0]["command"] == "shop.quote.draft"
    text = json.dumps(r) + report.table(r)
    for secret in ("alex", "sam", "robin", "zebra", "Bayside"):
        assert secret not in text, secret


def test_an_anonymous_report_names_no_skill_model_or_command(app):
    c, k = app
    ask(c, "alex", "How much stock do we have?")
    ask(c, "sam", "make a quote for Bayside High")
    text = json.dumps(report.build(k, 30, anonymous=True))
    for name in [*k.skills, *k.cfg.models, "shop.quote", "warehouse", "haiku", "sonnet"]:
        assert f'"{name}' not in text, name
    assert '"skill-1"' in text and '"command-1"' in text


def test_the_report_command_leaves_the_other_commands_alone(tmp_path, monkeypatch, capsys):
    """Its `import json` inside main() once made json a local name there, and `kora bench` ended with an error."""
    import sys
    from kora import cli
    monkeypatch.setattr(sys, "argv", ["kora", "bench", "--users", "3", "--questions", "1"])
    cli.main()
    assert '"users": 3' in capsys.readouterr().out
