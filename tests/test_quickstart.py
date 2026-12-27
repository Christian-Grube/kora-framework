"""1.35.1: the demo starts with `docker compose up` alone. No file to copy, no secret to make up, no key needed:
the gateway writes the secret both services share at its first start, and without a Claude key the demo runs
without a model until the key is entered in the dashboard."""
import os, shutil, stat, threading
from pathlib import Path

import pytest
import yaml

from kora import engine as engine_mod
from kora.ticket import TicketError, secret_file, secret_from_env

ROOT = Path(__file__).resolve().parent.parent


# ------------------------------------------------------------------ the shared secret
def test_the_first_start_writes_the_secret_readable_by_its_own_user_only(tmp_path):
    p = tmp_path / "gateway-secret"
    s = secret_file(str(p))
    assert len(s) >= 32 and p.read_text().strip() == s
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert secret_file(str(p)) == s                     # every later start reads the same value
    assert [f.name for f in tmp_path.iterdir()] == ["gateway-secret"]   # no temporary file left behind


def test_two_first_starts_at_once_end_with_one_value(tmp_path):
    p, got = tmp_path / "gateway-secret", []
    ts = [threading.Thread(target=lambda: got.append(secret_file(str(p)))) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(got) == 8 and len(set(got)) == 1 and got[0] == p.read_text().strip()


def test_a_value_set_in_the_environment_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("KORA_GATEWAY_SECRET", "x" * 40)
    monkeypatch.setenv("KORA_GATEWAY_SECRET_FILE", str(tmp_path / "gateway-secret"))
    assert secret_from_env() == b"x" * 40
    assert not (tmp_path / "gateway-secret").exists()


def test_an_empty_value_from_a_copied_env_file_falls_back_to_the_file(tmp_path, monkeypatch):
    monkeypatch.setenv("KORA_GATEWAY_SECRET", "")       # .env.example copied as it is
    monkeypatch.setenv("KORA_GATEWAY_SECRET_FILE", str(tmp_path / "gateway-secret"))
    assert secret_from_env() == (tmp_path / "gateway-secret").read_text().strip().encode()


def test_without_both_it_still_stops(monkeypatch):
    monkeypatch.delenv("KORA_GATEWAY_SECRET", raising=False)
    monkeypatch.delenv("KORA_GATEWAY_SECRET_FILE", raising=False)
    with pytest.raises(TicketError, match="at least 32"):
        secret_from_env()


def test_a_short_value_in_the_file_is_not_used(tmp_path):
    p = tmp_path / "gateway-secret"
    p.write_text("short\n")
    with pytest.raises(TicketError, match="no usable secret"):
        secret_file(str(p))


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs a folder the user cannot write to")
def test_a_reader_that_cannot_write_waits_and_then_says_why(tmp_path):
    ro = tmp_path / "shared"
    ro.mkdir()
    ro.chmod(0o500)                                     # the core mounts the volume read-only
    try:
        with pytest.raises(TicketError, match="start the gateway first"):
            secret_file(str(ro / "gateway-secret"), wait=0.3)
    finally:
        ro.chmod(0o700)


# ------------------------------------------------------------------ no key: the demo runs without a model
@pytest.fixture
def demo(tmp_path, monkeypatch):
    home = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*", "__pycache__"))
    monkeypatch.setenv("KORA_HOME", str(home))
    monkeypatch.setenv("KORA_OFFLINE_DELAY", "0")
    for k in ("KORA_ENGINE", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"):
        monkeypatch.delenv(k, raising=False)
    return home


def _cfg(home):
    from kora import config
    return config.load(home)


def test_without_a_key_and_with_the_fallback_the_demo_runs_without_a_model(demo, monkeypatch):
    monkeypatch.setenv("KORA_ENGINE_FALLBACK", "offline")
    e = engine_mod.make(_cfg(demo))
    assert isinstance(e, engine_mod.OfflineEngine) and e.fallback


def test_without_the_fallback_nothing_changes(demo, monkeypatch):
    monkeypatch.delenv("KORA_ENGINE_FALLBACK", raising=False)
    assert not isinstance(engine_mod.make(_cfg(demo)), engine_mod.OfflineEngine)


def test_with_a_key_the_fallback_does_not_apply(demo, monkeypatch):
    monkeypatch.setenv("KORA_ENGINE_FALLBACK", "offline")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")  # gitleaks:allow (made-up test token)
    assert not isinstance(engine_mod.make(_cfg(demo)), engine_mod.OfflineEngine)


def test_the_dashboard_asks_for_the_key_and_the_status_says_offline(demo, monkeypatch):
    monkeypatch.setenv("KORA_ENGINE_FALLBACK", "offline")
    from kora import gateway
    from kora.runtime import Kora
    gateway.REGISTRY.clear()
    k = Kora(_cfg(demo))
    try:
        st = k.docking.setup(0)["engine"]
        assert st["fallback"] and not st["offline"] and not st["done"]     # the card offers "Enter the key"
        assert k.engine_name() == "offline"
        assert k._status_rows()["engine"] == "offline"
    finally:
        k.stop()


# ------------------------------------------------------------------ the compose file
def test_compose_needs_no_prepared_file_and_shares_the_secret_read_only_with_the_core():
    c = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    kora, gw = c["services"]["kora"], c["services"]["gateway"]
    for svc in (kora, gw):
        assert all(isinstance(f, dict) and f["required"] is False for f in svc["env_file"])
        assert svc["environment"]["KORA_GATEWAY_SECRET_FILE"] == "/app/shared/gateway-secret"
    assert "kora-shared:/app/shared:ro" in kora["volumes"]
    assert "kora-shared:/app/shared" in gw["volumes"]
    assert kora["environment"]["KORA_ENGINE_FALLBACK"] == "offline"
    assert "KORA_ENGINE_FALLBACK" not in gw["environment"]
    assert "/app/shared" in (ROOT / "Dockerfile").read_text()                # the volume starts owned by the kora user
