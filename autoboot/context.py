"""Runtime context handed to every plugin: who we run as and how to run commands."""

from __future__ import annotations

import hashlib
import logging
import os
import pwd
import shlex
import subprocess
from pathlib import Path

from . import status
from .plugin import ActionError

log = logging.getLogger("autoboot.run")


class Context:
    """What a plugin may need to know about the daemon it runs in.

    scope    -- "system" (root, boot time) or "user" (desktop session)
    user     -- the desktop user whose config we run (also in system scope)
    uid/gid/home -- that user's ids and home directory
    dry_run  -- if True, commands that change things are logged, not run
    startup  -- True while the daemon loads its config for the first time;
                False on later reloads (boot/login triggers only fire on startup)
    state_dir -- a tmpfs folder for "already done" markers; it is emptied at
                 reboot (system) or when the user's last session ends (user)
    """

    def __init__(self, scope: str, user: str | None = None, dry_run: bool = False):
        pw = pwd.getpwnam(user) if user else pwd.getpwuid(os.getuid())
        self.scope = scope
        self.user = pw.pw_name
        self.uid = pw.pw_uid
        self.gid = pw.pw_gid
        self.home = pw.pw_dir
        self.dry_run = dry_run
        self.startup = True
        self.is_root = os.geteuid() == 0

        if scope == "system" and self.is_root:
            self.state_dir = Path("/run/autoboot") / self.user
        else:
            runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/autoboot-{os.getuid()}"
            self.state_dir = Path(runtime) / "autoboot"
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

        # Run history for the GUI. Root writes the system file (readable by
        # the user's group); anyone else writes their own file in ~/.local/state.
        if scope == "system" and self.is_root:
            self.status = status.StatusStore(status.system_path(self.user), group_gid=self.gid)
        else:
            self.status = status.StatusStore(status.user_path(self.home))

    # ---- running commands -------------------------------------------------

    def run(self, argv: list[str], *, privileged: bool = False, readonly: bool = False,
            check: bool = True, timeout: float = 60, env: dict | None = None,
            cwd: str | None = None, redact: tuple[str, ...] = ()) -> subprocess.CompletedProcess:
        """Run a command and return the CompletedProcess (text output captured).

        privileged -- keep root in the system daemon. Without it, the command
                      runs as `self.user`, so a shell action in a boot-time
                      automation can't do more than you could yourself.
        readonly   -- the command only looks at things; it still runs in --dry-run.
        check      -- raise ActionError if the exit status is not 0.
        redact     -- strings (passwords) to hide in the log.
        """
        shown = shlex.join(argv)
        for secret in redact:
            if secret:
                shown = shown.replace(shlex.quote(secret), "'***'").replace(secret, "***")

        if self.dry_run and not readonly:
            log.info("[dry-run] would run: %s", shown)
            return subprocess.CompletedProcess(argv, 0, "", "")

        kwargs = {}
        if self.is_root and not privileged and self.uid != 0:
            # Drop to the desktop user: their uid, groups and a clean environment.
            kwargs.update(user=self.uid, group=self.gid,
                          extra_groups=os.getgrouplist(self.user, self.gid))
            base_env = {"HOME": self.home, "USER": self.user, "LOGNAME": self.user,
                        "PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": os.environ.get("LANG", "C.UTF-8")}
            cwd = cwd or self.home
        else:
            base_env = dict(os.environ)
        if env:
            base_env.update(env)

        log.debug("running: %s", shown)
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                                  env=base_env, cwd=cwd, stdin=subprocess.DEVNULL, **kwargs)
        except FileNotFoundError:
            raise ActionError(f"command not found: {argv[0]}") from None
        except subprocess.TimeoutExpired:
            raise ActionError(f"timed out after {timeout:g}s: {shown}") from None
        if check and proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip()
            for secret in redact:
                if secret:
                    detail = detail.replace(secret, "***")
            raise ActionError(f"`{shown}` failed (exit {proc.returncode})"
                              + (f": {detail}" if detail else ""))
        return proc

    # ---- "once per boot / once per login" markers -------------------------

    def _marker(self, kind: str, name: str) -> Path:
        digest = hashlib.sha1(name.encode()).hexdigest()[:12]
        return self.state_dir / f"{kind}-{digest}"

    def mark_once(self, kind: str, name: str) -> bool:
        """Create a marker; True the first time, False if it already existed."""
        try:
            fd = os.open(self._marker(kind, name), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            return False
        os.write(fd, name.encode())
        os.close(fd)
        return True

    def clear_markers(self, kind: str) -> None:
        for path in self.state_dir.glob(f"{kind}-*"):
            path.unlink(missing_ok=True)
