"""What this installation is and what it uses (1.38): version, database, process, disk. For the page System.

Numbers and names only. Nothing here reads a request, an answer or a credential, and nothing is sent anywhere.
"""
from __future__ import annotations

import os
import platform
import shutil
import sys
import time
from pathlib import Path

from . import __version__

STARTED = time.time()
ROWS = ("conversations", "turns", "jobs", "approvals", "audit", "usage", "skill_versions", "systems")


def _memory() -> dict:
    """Memory of this process in bytes, where the system tells it."""
    out = {"now": None, "peak": None}
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                out["now"] = int(line.split()[1]) * 1024
            elif line.startswith("VmHWM:"):
                out["peak"] = int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    if out["peak"] is None:
        try:
            import resource
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            out["peak"] = peak if sys.platform == "darwin" else peak * 1024
        except (ImportError, OSError, ValueError):
            pass
    return out


def _limit() -> int | None:
    """The memory limit of the container, if there is one."""
    for p in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            v = Path(p).read_text().strip()
            if v.isdigit() and int(v) < 1 << 60:
                return int(v)
        except OSError:
            continue
    return None


def _database(store) -> dict:
    kind = store.kind
    out = {"kind": kind, "size": None, "where": None, "rows": {}, "shared": kind != "sqlite"}
    if kind == "sqlite":
        p = Path(store.target)
        out["where"] = p.name                                   # the file name, not the path of the server
        try:
            out["size"] = sum(q.stat().st_size for q in (p, p.with_name(p.name + "-wal")) if q.exists())
        except OSError:
            pass
    for t in ROWS:
        try:
            out["rows"][t] = int((store.one(f"SELECT COUNT(*) AS n FROM {t}") or {}).get("n") or 0)   # nosec B608: fixed names
        except Exception:                                       # noqa: BLE001  a table another version does not have yet
            out["rows"][t] = None
    return out


def _disk(home) -> dict:
    try:
        d = shutil.disk_usage(str(home))
        return {"total": d.total, "free": d.free}
    except OSError:
        return {"total": None, "free": None}


def _tree(path, most: int = 50000) -> dict:
    """How much room a folder takes: bytes and files. Sizes only, no name and no content; it stops after `most`
    files, and says so, so a huge folder does not hold the page up."""
    size = files = 0
    try:
        for root, _dirs, names in os.walk(str(path)):
            for n in names:
                try:
                    size += os.lstat(os.path.join(root, n)).st_size
                except OSError:
                    continue
                files += 1
                if files >= most:
                    return {"size": size, "files": files, "more": True}
    except OSError:
        return {"size": None, "files": None, "more": False}
    return {"size": size, "files": files, "more": False}


def _sizes(cfg) -> dict:
    """1.40: what this installation takes on the disk: the project folder (skills, knowledge, data) and the program
    (KORA and the libraries it needs). The size of a container image cannot be read from inside the container."""
    import sysconfig
    libs = sysconfig.get_paths().get("purelib")
    return {"project": _tree(cfg.home), "program": _tree(Path(__file__).resolve().parent),
            "libraries": _tree(libs) if libs and Path(libs).is_dir() else {"size": None, "files": None, "more": False}}


def view(kora) -> dict:
    cfg = kora.cfg
    cpu = time.process_time()
    try:
        load = os.getloadavg()[0]
    except (OSError, AttributeError):
        load = None
    docker = Path("/.dockerenv").exists()
    return {
        "version": __version__,
        "update": kora.updates.state(),
        "started": STARTED, "uptime": time.time() - STARTED,
        "python": platform.python_version(), "platform": platform.system(), "machine": platform.machine(),
        "container": docker,
        "installation": getattr(cfg, "installation", None) or None,
        "private": bool(kora.store.private),
        "database": _database(kora.store),
        "memory": {**_memory(), "limit": _limit()},
        "cpu": {"seconds": cpu, "cores": os.cpu_count(), "load": load},
        "disk": _disk(cfg.home),
        "sizes": _sizes(cfg),
        "counts": {"skills": len(kora.skills), "models": len(cfg.listed())},
    }
