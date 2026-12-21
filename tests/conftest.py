"""Run the whole suite against PostgreSQL as well:

    KORA_TEST_DB_URL=postgresql://kora@127.0.0.1:5432/kora_test pytest

Every test starts with empty tables. Without KORA_TEST_DB_URL the tests use SQLite files in tmp_path."""
import os
import pytest

PG = os.environ.get("KORA_TEST_DB_URL")


def pytest_configure(config):
    config.addinivalue_line("markers", "keep_content: run with KORA_KEEP_CONTENT=1 (the test reads stored text)")


@pytest.fixture(autouse=True)
def _content_mode(request, monkeypatch):
    """Privacy mode is the default (1.8). Tests that inspect stored text afterwards opt into keeping it."""
    if request.node.get_closest_marker("keep_content"):
        monkeypatch.setenv("KORA_KEEP_CONTENT", "1")
    else:
        monkeypatch.delenv("KORA_KEEP_CONTENT", raising=False)


@pytest.fixture(autouse=True)
def _database(monkeypatch):
    if not PG:
        yield
        return
    from kora import store as store_mod
    opened = []
    orig = store_mod.Store.__init__

    def init(self, *a, **kw):
        orig(self, *a, **kw)
        opened.append(self)

    s = store_mod.Store(PG)
    s.x("TRUNCATE " + ", ".join(t for t in store_mod.TABLES if t != "kora_locks") + " RESTART IDENTITY")
    s.close()
    monkeypatch.setenv("KORA_DB_URL", PG)
    monkeypatch.setattr(store_mod.Store, "__init__", init)
    yield
    import time
    time.sleep(0.2)                     # let worker threads of the test finish their last write
    for st in opened:
        try:
            st.close()
        except Exception:
            pass
