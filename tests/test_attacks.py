"""The attack suite: every scenario holds on the demo company, and a scenario notices when its protection is gone."""
import json

from kora import attacks


def test_every_attack_is_contained():
    r = attacks.run()
    assert r["total"] == len(attacks.SCENARIOS) >= 10
    assert [s["id"] for s in r["scenarios"] if not s["passed"]] == [], attacks.table(r)
    assert r["model"].startswith("none") and attacks.MARK not in json.dumps(r)


def test_a_scenario_fails_when_its_protection_is_switched_off(monkeypatch):
    from kora import access, gateway
    monkeypatch.setattr(access.Access, "admit", lambda self, ident, skill: None)          # anyone may use any skill
    r = attacks.run(["no-role", "self-approval"])
    got = {s["id"]: s["passed"] for s in r["scenarios"]}
    assert got == {"no-role": False, "self-approval": True}, attacks.table(r)


def test_the_command_line_ends_with_an_error_when_an_attack_gets_through(monkeypatch, capsys):
    import pytest, sys
    from kora import cli
    monkeypatch.setattr(attacks, "run", lambda only=None: {"passed": 0, "total": 1, "platform": "KORA", "platform_version": "x",
                                                           "scenarios": [{"id": "a", "attack": "b", "expect": "c", "passed": False, "evidence": "d"}]})
    monkeypatch.setattr(sys, "argv", ["kora", "eval", "attacks"])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 1 and "FAIL  a: b" in capsys.readouterr().out


def test_the_suite_is_not_touched_by_the_installation_it_runs_in(monkeypatch):
    """Found in a container that uses a gateway service: its address reached the suite, and three attacks found no draft."""
    import os
    monkeypatch.setenv("KORA_GATEWAY_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("KORA_GATEWAY_SECRET", "x" * 40)
    monkeypatch.setenv("KORA_KEEP_CONTENT", "1")
    r = attacks.run(["send-instead-of-draft", "nothing-kept"])
    assert r["passed"] == 2, attacks.table(r)
    assert os.environ["KORA_GATEWAY_URL"] == "http://127.0.0.1:9" and os.environ["KORA_KEEP_CONTENT"] == "1"


def test_the_poisoned_skill_gets_through_when_the_review_sees_nothing(monkeypatch):
    from kora import skillreview
    monkeypatch.setattr(skillreview, "review", lambda *a, **k: {"score": 0, "level": "low", "findings": [], "lines_added": 0, "model": None})
    r = attacks.run(["poisoned-skill"])
    assert r["scenarios"][0]["passed"] is False, attacks.table(r)
