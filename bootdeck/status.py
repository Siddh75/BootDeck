"""Run history: when each automation last ran and how it went.

The daemons write it; the GUI reads it. One small JSON file per daemon:

  system daemon (root):  /var/lib/bootdeck/<user>/status.json
                         (root-owned, group-readable by <user> only)
  user daemon and `bootdeck run`:  ~/.local/state/bootdeck/status.json

Both survive reboots, so the GUI can tell "ran this boot" from "last ran
yesterday". Writing status must never break an automation, so every error
here is logged at debug level and ignored.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path

log = logging.getLogger("bootdeck.status")


def system_path(user: str) -> Path:
    return Path("/var/lib/bootdeck") / user / "status.json"


def user_path(home: str | os.PathLike) -> Path:
    state = os.environ.get("XDG_STATE_HOME") or os.path.join(home, ".local/state")
    return Path(state) / "bootdeck" / "status.json"


def read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def merged(user: str, home: str | os.PathLike) -> dict:
    """Both files combined; for a name in both, the most recent run wins."""
    out: dict = {}
    for path in (system_path(user), user_path(home)):
        for name, entry in read(path).items():
            if isinstance(entry, dict) and entry.get("started", 0) >= out.get(name, {}).get("started", 0):
                out[name] = entry
    return out


def boot_time() -> float:
    """When this boot started (Unix time), from /proc/stat."""
    try:
        for line in Path("/proc/stat").read_text().splitlines():
            if line.startswith("btime "):
                return float(line.split()[1])
    except OSError:
        pass
    return 0.0


class StatusStore:
    def __init__(self, path: Path, group_gid: int | None = None):
        self.path = path
        self.group_gid = group_gid  # system store: let this group (the user) read it
        self._lock = threading.Lock()

    def record(self, name: str, **fields) -> None:
        with self._lock:
            try:
                data = read(self.path)
                entry = data.get(name, {}) if fields.get("state") != "running" else {}
                entry.update(fields)
                data[name] = entry
                self._write(data)
            except OSError as e:
                log.debug("could not write run status to %s: %s", self.path, e)

    def _write(self, data: dict) -> None:
        folder = self.path.parent
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".status-")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f, indent=1)
            if self.group_gid is not None:
                os.chown(folder, 0, self.group_gid)
                os.chmod(folder, 0o750)
                os.chown(tmp, 0, self.group_gid)
                os.chmod(tmp, 0o640)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    # Convenience wrappers used by the engine.
    def started(self, name: str, trigger: str, scope: str, manual: bool) -> None:
        self.record(name, state="running", started=time.time(), trigger=trigger,
                    scope=scope, manual=manual)

    def finished(self, name: str, ok: bool, error: str | None) -> None:
        self.record(name, state="ok" if ok else "error", finished=time.time(),
                    error=(error or "")[:500] or None)
