"""One command updates an installation (1.41.1): update.sh. Here without Docker: what it says and when it stops."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "init.defaultBranch=main"]


def run(cmd, cwd):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=60)


@pytest.fixture
def installation(tmp_path):
    """A published repository with version 1.0.0 and a clone of it: the installation."""
    if shutil.which("git") is None or shutil.which("sh") is None:
        pytest.skip("needs git and sh")
    src = tmp_path / "src"
    (src / "kora").mkdir(parents=True)
    (src / "kora" / "__init__.py").write_text('__version__ = "1.0.0"\n')
    shutil.copy(ROOT / "update.sh", src / "update.sh")
    os.chmod(src / "update.sh", 0o755)
    assert run(GIT + ["init", "-q"], src).returncode == 0
    run(GIT + ["add", "-A"], src)
    assert run(GIT + ["commit", "-qm", "one"], src).returncode == 0
    run(GIT + ["clone", "-q", "--bare", str(src), str(tmp_path / "origin.git")], tmp_path)
    run(GIT + ["clone", "-q", str(tmp_path / "origin.git"), str(tmp_path / "inst")], tmp_path)

    def publish(version):
        (src / "kora" / "__init__.py").write_text(f'__version__ = "{version}"\n')
        run(GIT + ["commit", "-qam", version], src)
        assert run(GIT + ["push", "-q", str(tmp_path / "origin.git"), "HEAD"], src).returncode == 0
    return tmp_path / "inst", publish


def test_it_says_when_nothing_is_new_and_what_is_available(installation):
    inst, publish = installation
    r = run(["sh", "update.sh"], inst)
    assert r.returncode == 0 and "KORA 1.0.0 is up to date." in r.stdout
    publish("1.1.0")
    r = run(["sh", "update.sh", "--check"], inst)
    assert r.returncode == 0 and "KORA 1.0.0 runs here, 1.1.0 is available" in r.stdout
    assert '"1.0.0"' in (inst / "kora" / "__init__.py").read_text()          # a check changes nothing


def test_files_changed_by_hand_stop_the_update(installation):
    inst, publish = installation
    publish("1.1.0")
    (inst / "kora" / "__init__.py").write_text('__version__ = "1.0.0"\n# mine\n')
    r = run(["sh", "update.sh"], inst)
    assert r.returncode == 1 and "were changed in this folder" in r.stderr
    assert "# mine" in (inst / "kora" / "__init__.py").read_text()
    assert run(["git", "rev-list", "--count", "HEAD"], inst).stdout.strip() == "1"   # nothing was pulled


def test_the_system_page_shows_the_one_line():
    js = (ROOT / "kora" / "monitor" / "kora.js").read_text()
    assert "const SY_UPDATE = './update.sh';" in js
    assert os.access(ROOT / "update.sh", os.X_OK)
