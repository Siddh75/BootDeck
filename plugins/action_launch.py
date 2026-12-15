"""Action: start an app or command in your desktop session.

    - {type: launch, command: /path/to/app --some-flag}
    - {type: launch, desktop: org.gnome.TextEditor}   # an installed .desktop app id

The app is started with `systemd-run --user` as its own transient unit, the
same way GNOME starts apps. That matters: it keeps running if the autoboot
daemon restarts or stops, and it gets the session's DISPLAY / WAYLAND_DISPLAY.
`command` is split like a shell would (quotes work) but no shell runs it; use
the `shell` action for pipes, &&, etc.
"""

import os
import re
import shlex
import shutil
import time
import subprocess
import uuid

from autoboot.plugin import Action, ActionError, Field


def find_app(app_id: str):
    """Display name of an installed .desktop app, False if missing, None if we can't tell."""
    try:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio
    except (ImportError, ValueError):
        return None
    try:
        info = Gio.DesktopAppInfo.new(app_id + ".desktop")
    except TypeError:  # PyGObject raises "constructor returned NULL" for an unknown id
        return False
    return info.get_display_name() if info else False


class LaunchAction(Action):
    TYPE = "launch"
    DESCRIPTION = "Start an app (a command, or a .desktop app id) in your session."
    SCOPES = frozenset({"user"})
    FIELDS = {
        "command": Field((str, list), help="program and arguments, e.g. /usr/bin/firefox --new-window"),
        "desktop": Field(str, help="desktop app id, e.g. firefox or org.gnome.Nautilus (see /usr/share/applications)"),
        "cwd": Field(str, help="working directory (default: your home)"),
        "check_after": Field((int, float), default=2,
                             help="seconds to wait before checking the app is still running"),
    }
    EXAMPLE = {"command": "gnome-text-editor"}

    @classmethod
    def check(cls, config):
        if bool(config.get("command")) == bool(config.get("desktop")):
            return ["give exactly one of 'command' or 'desktop'"]
        return []

    def run(self, event):
        c = self.config
        if c["desktop"]:
            app_id = c["desktop"].removesuffix(".desktop")
            name = find_app(app_id)
            if name is False:
                raise ActionError(f"no installed application with id '{app_id}' "
                                  "(search with: autoboot apps <words>)")
            argv = ["gtk-launch", app_id]
            label = app_id
        else:
            argv = shlex.split(c["command"]) if isinstance(c["command"], str) else [str(x) for x in c["command"]]
            argv[0] = os.path.expanduser(argv[0])
            label = os.path.basename(argv[0])
        if not shutil.which(argv[0]):
            raise ActionError(f"program not found or not executable: {argv[0]}")
        cwd = os.path.expanduser(c["cwd"] or "~")

        if shutil.which("systemd-run"):
            slug = re.sub(r"[^A-Za-z0-9_.-]", "-", label)[:40] or "app"
            unit = f"autoboot-{slug}-{uuid.uuid4().hex[:6]}"
            # gtk-launch (and many launcher scripts) start the app and exit at once.
            # By default systemd then stops the unit and kills the app with it, so
            # keep the unit alive for as long as any of its processes run.
            keep_alive = "ExitType=cgroup" if _systemd_version() >= 250 else "RemainAfterExit=yes"
            self.ctx.run(["systemd-run", "--user", "--collect", "--quiet", f"--unit={unit}",
                          f"--property={keep_alive}", f"--working-directory={cwd}", "--", *argv],
                         timeout=30)
            self._check_started(unit, label)
        else:  # no systemd-run: detach into our own session instead
            if self.ctx.dry_run:
                self.log.info("[dry-run] would start: %s", shlex.join(argv))
                return
            subprocess.Popen(argv, cwd=cwd, start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.log.info("started %s", label)


    def _check_started(self, unit: str, label: str) -> None:
        """Look again after a moment, so an app that dies at startup is reported."""
        if self.ctx.dry_run:
            return
        time.sleep(self.config["check_after"])
        state = self.ctx.run(["systemctl", "--user", "is-active", unit], readonly=True,
                             check=False).stdout.strip()
        if state not in ("active", "activating"):
            # --collect removes a failed unit at once, so ask the journal how it ended.
            log = self.ctx.run(["journalctl", "--user", "-u", unit, "-n", "15", "-o", "cat",
                                "--no-pager"], readonly=True, check=False).stdout.splitlines()
            if any("Failed with result" in line for line in log) or state == "failed":
                output = [l for l in log if not re.match(
                    r"(Started|Stopped|Starting|Stopping) |.*(Main process exited|Failed with result|Consumed )", l)]
                raise ActionError(f"{label} exited with an error right after starting"
                                  + (":\n  " + "\n  ".join(output[-5:]) if output else "")
                                  + f"\n(see journalctl --user -u {unit})")
        if state in ("active", "activating"):
            self.log.info("started %s; it is running as unit %s (journalctl --user -u %s)",
                          label, unit, unit)
        else:  # exited cleanly: e.g. it handed off to an instance that was already open
            self.log.info("started %s; it finished within %gs (already running elsewhere, or "
                          "D-Bus activated)", label, self.config["check_after"])


_SYSTEMD_VERSION = None


def _systemd_version() -> int:
    global _SYSTEMD_VERSION
    if _SYSTEMD_VERSION is None:
        try:
            out = subprocess.run(["systemctl", "--version"], capture_output=True, text=True).stdout
            _SYSTEMD_VERSION = int(re.search(r"systemd (\d+)", out).group(1))
        except (OSError, AttributeError, ValueError):
            _SYSTEMD_VERSION = 0
    return _SYSTEMD_VERSION


def register(registry):
    registry.add_action(LaunchAction)
