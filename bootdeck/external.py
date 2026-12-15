"""Things set to start automatically *outside* BootDeck: find them, report
whether they ran, and switch them on/off.

Sources:

  autostart   ~/.config/autostart/*.desktop       (GNOME "Startup Applications")
              /etc/xdg/autostart/*.desktop        (installed by packages)
  cron        `crontab -l`, /etc/crontab, /etc/cron.d/*
  timers      systemd timers, system and user
  services    enabled systemd services, system and user (+ ones switched off here)

Each item is `custom` when someone added it by hand or with an installer
script, as opposed to a .deb package or snap.

Has it run? (Item.run)
  autostart  GNOME starts each app in a systemd scope "app-gnome-<id>-<pid>.scope",
             so a live scope means it was started and is still running.
  services   systemd's own timestamps and result.
  timers     the timer's last trigger time + the result of the service it starts.
  cron       cron logs every run to the journal ("CMD (...)"); exit codes aren't logged.

Controls (control()):
  autostart  sets X-GNOME-Autostart-enabled in the .desktop file, exactly like
             GNOME Tweaks. A package's entry is switched off with an override copy
             in ~/.config/autostart (marked X-BootDeck-Override), never by editing /etc.
  services   systemctl enable/disable (start at boot) and start/stop.
  timers     systemctl enable --now / disable --now; "run" starts its service.
  cron       your crontab only: a line is switched off by commenting it out
             with "#bootdeck-off# ". System cron files need root; read-only here.
System-wide systemd changes go through polkit, so GNOME asks for your password.
"""

from __future__ import annotations

import configparser
import datetime as dt
import json
import os
import re
import shlex
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import status as run_status


@dataclass
class Item:
    kind: str            # "autostart", "cron", "timer", "service"
    scope: str           # "user" or "system"
    name: str
    when: str            # human summary: "at login", "@reboot", "daily 06:00", ...
    command: str
    enabled: bool = True
    custom: bool = True  # False = shipped by an installed package
    path: str | None = None
    notes: list[str] = field(default_factory=list)
    unit: str | None = None          # systemd unit (service/timer)
    target: str | None = None        # the service a timer starts
    cron_line: str | None = None     # exact line in your crontab
    critical: bool = False           # part of the GNOME session: don't offer switching off
    # Has it run: {"state": running|ok|error|never|stopped|unknown, "when": unix ts|None, "detail": str}
    run: dict = field(default_factory=lambda: {"state": "unknown", "when": None, "detail": ""})

    @property
    def can_toggle(self) -> bool:
        if self.critical or (self.kind == "cron" and self.scope == "system"):
            return False
        return self.kind != "autostart" or bool(self.path and os.path.exists(self.path))

    @property
    def can_run(self) -> bool:
        if self.kind == "cron":
            return self.scope == "user"
        if self.kind == "autostart":
            return bool(self.path and os.path.exists(self.path)) and not self.critical
        return bool(self.unit)

    @property
    def can_stop(self) -> bool:
        return self.kind == "service" and self.run["state"] == "running"


KINDS = {
    "autostart": "Apps that start at login",
    "cron": "Scheduled commands (cron)",
    "timer": "systemd timers",
    "service": "systemd services started at boot/login",
}

OFF_MARK = "#bootdeck-off# "
OVERRIDE_KEY = "X-BootDeck-Override"
# Written by this app before it was renamed from "Autoboot"; still recognised.
OLD_OFF_MARK = "#autoboot-off# "
OLD_OVERRIDE_KEY = "X-Autoboot-Override"


def _run(argv: list[str], timeout: float = 10) -> str:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _systemctl(user: bool) -> list[str]:
    return ["systemctl", "--user"] if user else ["systemctl"]


def _is_ours(name: str) -> bool:
    return name.startswith(("bootdeck", "autoboot"))  # autoboot = this app's old name


def _unit_name_unescape(s: str) -> str:
    return re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), s)


def _ts(value: str) -> float | None:
    """systemctl --timestamp=unix gives '@1797...'; empty or 0 means never."""
    value = (value or "").strip().lstrip("@")
    try:
        t = float(value)
        return t if t > 0 else None
    except ValueError:
        return None


# ---- things we switched off, so they stay listed ------------------------------

def _memory_path() -> Path:
    return run_status.user_path(Path.home()).parent / "external-off.json"


def _manual_runs_path() -> Path:
    return _memory_path().with_name("external-runs.json")


def _manual_runs() -> dict:
    try:
        return json.loads(_manual_runs_path().read_text())
    except (OSError, ValueError):
        return {}


def _record_manual_run(key: str) -> None:
    runs = _manual_runs()
    runs[key] = time.time()
    path = _manual_runs_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(runs))


def _remembered() -> set[str]:
    try:
        return set(json.loads(_memory_path().read_text()))
    except (OSError, ValueError):
        return set()


def _remember(key: str, on: bool) -> None:
    keys = _remembered()
    (keys.add if on else keys.discard)(key)
    path = _memory_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sorted(keys)))


# ---- autostart ----------------------------------------------------------------

def _read_desktop(path: Path) -> dict:
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.optionxform = str  # keep key case (Exec, X-GNOME-...)
    try:
        cp.read(path, encoding="utf-8")
        return dict(cp["Desktop Entry"])
    except (configparser.Error, KeyError, UnicodeDecodeError, OSError):
        return {}


def _clean_cmd(cmd: str) -> str:
    """'"/usr/bin/copyq"' -> '/usr/bin/copyq' (re-quote only where needed)."""
    try:
        return shlex.join(shlex.split(cmd))
    except ValueError:
        return cmd


def _system_autostart_dirs() -> list[Path]:
    return [Path(d) / "autostart" for d in
            (os.environ.get("XDG_CONFIG_DIRS") or "/etc/xdg").split(":") if d]


def _running_apps() -> dict[str, float | None]:
    """desktop id -> start time, for apps GNOME started that are still running."""
    out = _run(["systemctl", "--user", "list-units", "--type=scope,service", "--state=running",
                "--no-legend", "--plain", "app-gnome-*", "bootdeck-ext-*"])
    names = [l.split()[0] for l in out.splitlines() if l.strip()]
    starts = {u: _ts(p.get("ActiveEnterTimestamp", ""))
              for u, p in _show(names, True, "Id,ActiveEnterTimestamp").items()}
    apps = {}
    for unit in names:
        m = (re.fullmatch(r"app-gnome-(.+)-\d+\.scope", unit) or
             re.fullmatch(r"bootdeck-ext-(.+)-[0-9a-f]{6}\.service", unit))
        if m:
            app = _unit_name_unescape(m.group(1))
            apps[app] = min(filter(None, [apps.get(app), starts.get(unit)]), default=None)
    return apps


def autostart(home: str | os.PathLike) -> list[Item]:
    """User entries override system entries with the same file name, like GNOME does."""
    system_dirs = _system_autostart_dirs()
    user_dir = Path(home) / ".config/autostart"
    found: dict[str, tuple[str, Path]] = {}
    for scope, folder in [("system", d) for d in reversed(system_dirs)] + [("user", user_dir)]:
        for path in sorted(folder.glob("*.desktop")) if folder.is_dir() else []:
            found[path.name] = (scope, path)

    running = _running_apps()
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "GNOME").split(":")
    items = []
    for fname, (scope, path) in sorted(found.items()):
        app_id = fname.removesuffix(".desktop")
        e = _read_desktop(path)
        if not e:
            broken = path.is_symlink() and not path.exists()
            note = (f"broken link to {os.readlink(path)} (app uninstalled?); GNOME skips it"
                    if broken else "could not be read; GNOME probably skips it")
            items.append(Item("autostart", scope, app_id, "at login", "", False,
                              custom=scope == "user", path=str(path), notes=[note]))
            continue
        cmd = _clean_cmd(re.sub(r"\s%[a-zA-Z]", "", e.get("Exec", "")).strip())  # drop %U, %f ...
        notes = []
        enabled = True
        if e.get("Hidden", "").lower() == "true":
            enabled, notes = False, notes + ["hidden (turned off)"]
        if e.get("X-GNOME-Autostart-enabled", "").lower() == "false":
            enabled, notes = False, notes + ["switched off"]
        only = [x for x in e.get("OnlyShowIn", "").split(";") if x]
        never = [x for x in e.get("NotShowIn", "").split(";") if x]
        not_here = bool((only and not set(only) & set(desktop)) or set(never) & set(desktop))
        if not_here:
            enabled = False
            notes.append(f"not used on {':'.join(desktop)}")
        overrides = scope == "user" and any((d / fname).exists() for d in system_dirs)
        ours = "true" in (e.get(OVERRIDE_KEY, "").lower(), e.get(OLD_OVERRIDE_KEY, "").lower())
        if overrides:
            notes.append("switched off here (override in ~/.config/autostart)" if ours
                         else "your copy overrides the system entry")
        critical = bool(e.get("X-GNOME-Autostart-Phase"))
        if critical:
            notes.append("part of the GNOME session itself; can't be switched off here")
        if e.get("X-GNOME-Autostart-Delay"):
            notes.append(f"starts after {e['X-GNOME-Autostart-Delay']}s")

        item = Item("autostart", scope, e.get("Name", app_id), "at login", cmd, enabled,
                    custom=scope == "user" and not ours, path=str(path), notes=notes,
                    critical=critical or not_here)
        if app_id in running:
            item.run = {"state": "running", "when": running[app_id], "detail": "running now"}
        elif enabled:
            item.run = {"state": "stopped", "when": None,
                        "detail": "not running now (it may have started and quit, or been closed)"}
        else:
            item.run = {"state": "never", "when": None, "detail": "switched off"}
        items.append(item)
    return items


# ---- cron ---------------------------------------------------------------------

_ENV_LINE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\s*=")


def _cron_lines(text: str, has_user_field: bool, source: str, scope: str, path: str | None) -> list[Item]:
    items = []
    for raw in text.splitlines():
        line = raw.strip()
        enabled = True
        for mark in (OFF_MARK, OLD_OFF_MARK):
            if scope == "user" and line.startswith(mark.strip()):
                line, enabled = line[len(mark.strip()):].strip(), False
        if not line or line.startswith("#") or _ENV_LINE.match(line):
            continue
        parts = line.split(None, 1 if line.startswith("@") else 5)
        if line.startswith("@"):
            if len(parts) < 2:
                continue
            when, rest = parts[0], parts[1]
        else:
            if len(parts) < 6:
                continue
            when, rest = " ".join(parts[:5]), parts[5]
        run_as = None
        if has_user_field:
            run_as, _, rest = rest.partition(" ")
            rest = rest.strip()
        notes = [f"from {source}"] + ([f"runs as {run_as}"] if run_as else [])
        if when == "@reboot":
            notes.append("runs at every boot")
        if not enabled:
            notes.append("switched off here (commented out)")
        short = rest if len(rest) < 70 else rest[:67] + "…"
        items.append(Item("cron", scope, short, when, rest, enabled, custom=scope == "user",
                          path=path, notes=notes, cron_line=raw.strip() if scope == "user" else None))
    return items


def _cron_runs() -> dict[str, float]:
    """command -> last time cron ran it this boot (from the journal's CRON lines)."""
    out = _run(["journalctl", "-t", "CRON", "-b", "-o", "json", "--output-fields=MESSAGE",
                "--no-pager"], timeout=15)
    last = {}
    for line in out.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        m = re.match(r"\(([^)]*)\) CMD \((.*)\)$", str(entry.get("MESSAGE", "")))
        if m:
            last[m.group(2)] = int(entry["__REALTIME_TIMESTAMP"]) / 1e6
    return last


def cron() -> list[Item]:
    items = _cron_lines(_run(["crontab", "-l"]), False, "your crontab (crontab -e)", "user", None)
    sources = [Path("/etc/crontab")] + sorted(Path("/etc/cron.d").glob("*"))
    for path in sources:
        if path.is_file() and not path.name.startswith("."):
            try:
                text = path.read_text(errors="replace")
            except OSError:
                continue
            items += _cron_lines(text, True, str(path), "system", str(path))
    runs, manual = _cron_runs(), _manual_runs()
    for item in items:
        when = runs.get(item.command)
        by_hand = manual.get(f"cron:{item.command}")
        if by_hand and by_hand > (when or 0):
            item.run = {"state": "ok", "when": by_hand, "detail": "run by hand from BootDeck"}
        elif when:
            item.run = {"state": "ok", "when": when, "detail": "cron doesn't record whether it succeeded"}
        else:
            item.run = {"state": "never", "when": None, "detail": "no run logged this boot"}
    return items


# ---- systemd ------------------------------------------------------------------

def _show(units: list[str], user: bool, props: str) -> dict[str, dict]:
    """`systemctl show` for many units in one call -> {unit: {prop: value}}."""
    if not units:
        return {}
    out = _run([*_systemctl(user), "show", "--timestamp=unix", "-p", props, "--", *units])
    result, current = {}, {}
    for line in out.splitlines() + [""]:
        if not line.strip():
            if current.get("Id"):
                result[current["Id"]] = current
            current = {}
            continue
        key, _, value = line.partition("=")
        current[key] = value
    return result


def _exec(value: str) -> str:
    m = re.search(r"argv\[\]=(.*?) ;", value or "")
    return m.group(1).strip() if m else ""


def _when_from_timer(props: dict) -> str:
    parts = []
    for key in ("TimersCalendar", "TimersMonotonic"):
        for m in re.finditer(r"\{ (\w+)=(.*?) ; next_elapse", props.get(key, "")):
            what, value = m.groups()
            label = {"OnCalendar": "", "OnBootSec": "after boot +", "OnStartupSec": "after start +",
                     "OnUnitActiveSec": "every ", "OnUnitInactiveSec": "every ",
                     "OnActiveSec": "after +"}.get(what.replace("USec", "Sec"), what + " ")
            parts.append(f"{label}{value}".strip())
    return "; ".join(parts) or "on a timer"


SERVICE_PROPS = ("Id,Description,FragmentPath,ExecStart,WantedBy,UnitFileState,ActiveState,SubState,"
                 "Result,ExecMainStatus,ExecMainCode,Type,ActiveEnterTimestamp,ExecMainStartTimestamp,"
                 "ExecMainExitTimestamp,InactiveEnterTimestamp")

# Service types that keep running (daemons), as opposed to oneshot jobs that finish.
LONG_RUNNING = {"simple", "exec", "notify", "notify-reload", "forking", "dbus", "idle"}


def _service_run(p: dict) -> dict:
    active, sub, result = p.get("ActiveState"), p.get("SubState"), p.get("Result")
    status = p.get("ExecMainStatus", "0")
    if active in ("active", "reloading") and sub not in ("exited",):
        return {"state": "running", "when": _ts(p.get("ActiveEnterTimestamp")), "detail": f"running ({sub})"}
    if result in ("exec-condition", "condition"):
        return {"state": "never", "when": None,
                "detail": "skipped: its start condition wasn't met (normal for optional services)"}
    if active == "activating":
        return {"state": "running", "when": _ts(p.get("ActiveEnterTimestamp")), "detail": "starting"}
    if active == "failed" or (result and result != "success"):
        return {"state": "error", "when": _ts(p.get("ExecMainExitTimestamp")) or _ts(p.get("InactiveEnterTimestamp")),
                "detail": f"failed: {result}" + (f", exit code {status}" if status not in ("", "0") else "")}
    exited = _ts(p.get("ExecMainExitTimestamp"))
    if p.get("Type") in LONG_RUNNING and sub != "exited":
        # A daemon that isn't running is "stopped", unless it finished on its own
        # (main process exited normally, code 1 = CLD_EXITED), like anacron does.
        if exited and p.get("ExecMainCode") == "1":
            return {"state": "ok", "when": exited, "detail": "ran and finished on its own"}
        detail = "not running" + (" (starts on demand via D-Bus)" if p.get("Type") == "dbus" else "")
        return {"state": "stopped", "when": _ts(p.get("InactiveEnterTimestamp")) or exited,
                "detail": detail}
    finished = exited or (_ts(p.get("ActiveEnterTimestamp")) if sub == "exited" else None)
    if finished:
        return {"state": "ok", "when": finished, "detail": "finished successfully"}
    return {"state": "never", "when": None, "detail": "hasn't run since boot"}


def _last_stop_times(units: list[str], user: bool) -> dict[str, float]:
    """When each unit last stopped this boot, from the journal.

    systemd forgets a stopped unit's timestamps once it unloads it, but the
    journal keeps "Stopped ..." / "Deactivated" lines.
    """
    if not units:
        return {}
    args = ["journalctl", *(["--user"] if user else []), "-b", "-o", "json", "--no-pager",
            "--output-fields=MESSAGE,UNIT,USER_UNIT"]
    for u in units:
        args += ["--user-unit" if user else "--unit", u]
    out = _run(args, timeout=15)
    stops = {}
    for line in out.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        unit = e.get("USER_UNIT") if user else e.get("UNIT")
        msg = str(e.get("MESSAGE", ""))
        if unit in units and (msg.startswith("Stopped ") or "Deactivated successfully" in msg):
            stops[unit] = int(e["__REALTIME_TIMESTAMP"]) / 1e6
    return stops


def _unit_files(user: bool, kind: str, state: str) -> list[str]:
    out = _run([*_systemctl(user), "list-unit-files", f"--type={kind}", f"--state={state}",
                "--no-legend", "--plain"])
    return [l.split()[0] for l in out.splitlines()
            if l.strip() and "@." not in l.split()[0] and not _is_ours(l.split()[0])]


def _custom_unit(path: str, home: str) -> bool:
    return path.startswith(("/etc/systemd/", str(Path(home) / ".config/systemd"), "/usr/local/"))


def timers(home: str | os.PathLike) -> list[Item]:
    items = []
    remembered = _remembered()
    for user in (True, False):
        scope = "user" if user else "system"
        raw = _run([*_systemctl(user), "list-timers", "--all", "-o", "json"])
        try:
            listed = {t["unit"]: t for t in (json.loads(raw) if raw.strip() else [])}
        except ValueError:
            listed = {}
        # Timers switched off (here or elsewhere) drop out of list-timers; keep the ones
        # you added yourself or switched off here, so they can be switched back on.
        names = set(listed)
        for name in _unit_files(user, "timer", "disabled"):
            if f"{scope}:{name}" in remembered:
                names.add(name)
        names = sorted(n for n in names if not _is_ours(n))
        props = _show(names, user, "Id,Description,FragmentPath,TimersCalendar,TimersMonotonic,"
                                   "UnitFileState,ActiveState,Triggers,LastTriggerUSec")
        disabled_custom = [n for n, p in props.items() if n not in listed and
                           _custom_unit(p.get("FragmentPath", ""), str(home))]
        targets = {n: (listed.get(n, {}).get("activates") or props[n].get("Triggers", "").split(" ")[0])
                   for n in props}
        tprops = _show(sorted(set(filter(None, targets.values()))), user, SERVICE_PROPS)
        for name, p in props.items():
            if name not in listed and name not in disabled_custom and f"{scope}:{name}" not in remembered:
                continue
            target = targets.get(name)
            t = listed.get(name, {})
            notes = [f"starts {target}"] if target else []
            if t.get("next"):
                notes.append(f"next run {dt.datetime.fromtimestamp(t['next'] / 1e6):%a %d %b %H:%M}")
            tp = tprops.get(target, {})
            enabled = p.get("UnitFileState") not in ("disabled", "masked") and p.get("ActiveState") == "active"
            item = Item("timer", scope, p.get("Description") or name, _when_from_timer(p),
                        _exec(tp.get("ExecStart", "")) or target or "", enabled,
                        path=p.get("FragmentPath") or None, notes=notes, unit=name, target=target)
            last = (t.get("last") or 0) / 1e6 or _ts(p.get("LastTriggerUSec"))
            svc = _service_run(tp) if tp else {"state": "unknown", "when": None, "detail": ""}
            if svc.get("when") and svc["when"] > (last or 0) + 1:  # its job was started by hand
                last = svc["when"]
            if svc["state"] == "running":
                item.run = svc
            elif last:
                item.run = {"state": "error" if svc["state"] == "error" else "ok", "when": last,
                            "detail": svc["detail"] if svc["state"] == "error" else "last run finished OK"}
            else:
                item.run = {"state": "never", "when": None, "detail": "hasn't been triggered yet"}
            items.append(item)
    return items


def services(home: str | os.PathLike) -> list[Item]:
    items = []
    remembered = _remembered()
    for user in (True, False):
        scope = "user" if user else "system"
        names = set(_unit_files(user, "service", "enabled"))
        # Keep services switched off here (or your own disabled ones) in the list.
        for name in _unit_files(user, "service", "disabled"):
            if f"{scope}:{name}" in remembered:
                names.add(name)
        props = _show(sorted(names), user, SERVICE_PROPS)
        extra = [n for n in _unit_files(user, "service", "disabled") if n not in props]
        for n, p in _show(extra, user, SERVICE_PROPS).items():
            if _custom_unit(p.get("FragmentPath", ""), str(home)):
                props[n] = p  # your own unit that's switched off
        for name, p in sorted(props.items()):
            wanted = p.get("WantedBy", "")
            when = "at login" if user else "at boot"
            if user and "graphical-session" in wanted:
                when = "with the desktop session"
            item = Item("service", scope, p.get("Description") or name, when,
                        _exec(p.get("ExecStart", "")) or name, p.get("UnitFileState") == "enabled",
                        path=p.get("FragmentPath") or None, notes=[name], unit=name)
            item.run = _service_run(p)
            items.append(item)
        # Stopped daemons that systemd already forgot: get the stop time from the journal.
        unknown = [i for i in items if i.scope == scope and i.run["state"] == "stopped" and not i.run["when"]]
        for unit, when in _last_stop_times([i.unit for i in unknown], user).items():
            for i in unknown:
                if i.unit == unit:
                    i.run["when"] = when
                    i.run["detail"] = "stopped"
        for i in unknown:
            if not i.run["when"] and i.run["detail"] == "not running":
                i.run["detail"] = "not running; hasn't started since boot"
    return items


# ---- package or custom? ------------------------------------------------------

def _package_owned(paths: list[str]) -> set[str]:
    """Which of these files belong to an installed .deb package (dpkg -S)."""
    owned = set()
    for i in range(0, len(paths), 200):
        for line in _run(["dpkg", "-S", *paths[i:i + 200]]).splitlines():
            if ": " in line and not line.startswith(("diversion", "dpkg-query")):
                owned.update(p.strip() for p in line.split(": ", 1)[1].split(","))
    return owned


def _mark_origin(items: list[Item], home: str) -> None:
    """custom = added by you or an installer script; not by apt or snap."""
    etc = sorted({i.path for i in items if i.path and i.path.startswith("/etc/")})
    owned = _package_owned(etc) if etc else set()
    for i in items:
        if not i.path or i.kind == "autostart" and i.scope == "user":
            continue  # autostart origin was decided while scanning (overrides etc.)
        base = os.path.basename(i.path)
        if base.startswith("snap.") or "/snap/" in i.path:
            i.custom = False
            i.notes.append("managed by snap")
        elif i.path.startswith("/etc/"):
            i.custom = i.path not in owned
            if i.custom:
                i.notes.append("not from any installed package")
        elif i.path.startswith(str(Path(home) / ".config")) or i.path.startswith("/usr/local/"):
            i.custom = True
        else:  # /usr/lib, /usr/share ...
            i.custom = False


def scan(home: str | os.PathLike | None = None) -> list[Item]:
    """Everything. Never raises: a missing tool just gives no items."""
    home = str(home or Path.home())
    items = []
    for finder in (lambda: autostart(home), cron, lambda: timers(home), lambda: services(home)):
        try:
            items += finder()
        except Exception as e:  # a surprising file must not break the whole list
            items.append(Item("service", "user", "Could not read some startup items", "", repr(e),
                              False, notes=["scanner error"]))
    _mark_origin(items, home)
    return items


# ---- controls -----------------------------------------------------------------

class ControlError(Exception):
    pass


def _do(argv: list[str], what: str, stdin: str | None = None, timeout: float = 120) -> None:
    """Run a command; raise ControlError with its message on failure.

    timeout is long because a system-wide change waits for you to type your
    password in GNOME's polkit dialog.
    """
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, input=stdin)
    except FileNotFoundError:
        raise ControlError(f"{argv[0]} not found") from None
    except subprocess.TimeoutExpired:
        raise ControlError(f"{what}: timed out") from None
    if r.returncode != 0:
        msg = (r.stderr or r.stdout).strip().splitlines()
        text = msg[-1] if msg else f"exit code {r.returncode}"
        if "authentication" in text.lower() or "access denied" in text.lower() or "interactive" in text.lower():
            text = "permission denied (the password prompt was cancelled or isn't available)"
        raise ControlError(f"{what}: {text}")


def _set_desktop_key(path: Path, key: str, value: str | None) -> None:
    """Set (or remove, value=None) a key in [Desktop Entry], keeping everything else."""
    lines = path.read_text(encoding="utf-8").splitlines()
    out, in_entry, done = [], False, False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            if in_entry and not done and value is not None:
                out.append(f"{key}={value}")
                done = True
            in_entry = stripped == "[Desktop Entry]"
        elif in_entry and re.match(rf"{re.escape(key)}\s*=", stripped):
            if value is not None and not done:
                out.append(f"{key}={value}")
            done = True
            continue
        out.append(line)
    if in_entry and not done and value is not None:
        out.append(f"{key}={value}")
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _autostart_toggle(item: Item, on: bool) -> None:
    path = Path(item.path)
    user_dir = Path.home() / ".config/autostart"
    if path.parent == user_dir:
        if path.is_symlink():  # a link into /usr/share: replace it with an editable copy
            text = path.read_text(encoding="utf-8")
            path.unlink()
            path.write_text(text, encoding="utf-8")
        e = _read_desktop(path)
        if on and "true" in (e.get(OVERRIDE_KEY, "").lower(), e.get(OLD_OVERRIDE_KEY, "").lower()):
            path.unlink()  # our own "switched off" override: removing it restores the package's entry
            return
        _set_desktop_key(path, "X-GNOME-Autostart-enabled", "true" if on else "false")
        if on and e.get("Hidden", "").lower() == "true":
            _set_desktop_key(path, "Hidden", None)
        return
    # A package's entry in /etc/xdg/autostart: never edit it; override it instead.
    if not on:
        user_dir.mkdir(parents=True, exist_ok=True)
        copy = user_dir / path.name
        copy.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        _set_desktop_key(copy, "X-GNOME-Autostart-enabled", "false")
        _set_desktop_key(copy, OVERRIDE_KEY, "true")


def _crontab_toggle(item: Item, on: bool) -> None:
    current = _run(["crontab", "-l"])
    lines = current.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == item.cron_line:
            if on:
                for mark in (OFF_MARK, OLD_OFF_MARK):
                    line = line.replace(mark.strip(), "", 1) if line.lstrip().startswith(mark.strip()) else line
                lines[i] = line.lstrip()
            elif not line.strip().startswith((OFF_MARK.strip(), OLD_OFF_MARK.strip())):
                lines[i] = OFF_MARK + line
            break
    else:
        raise ControlError("that line is no longer in your crontab (edited elsewhere?); refresh")
    _do(["crontab", "-"], "updating your crontab", stdin="\n".join(lines) + "\n")


def control(item: Item, action: str) -> str:
    """action: "on", "off", "run" or "stop". Returns a short success message."""
    user = item.scope == "user"
    if action in ("on", "off"):
        on = action == "on"
        if not item.can_toggle:
            raise ControlError("this item can't be switched on/off from here")
        if item.kind == "autostart":
            _autostart_toggle(item, on)
        elif item.kind == "cron":
            _crontab_toggle(item, on)
        elif item.kind == "timer":
            _do([*_systemctl(user), "enable" if on else "disable", "--now", item.unit],
                f"{'enabling' if on else 'disabling'} {item.unit}")
            _remember(f"{item.scope}:{item.unit}", not on)
        elif item.kind == "service":
            _do([*_systemctl(user), "enable" if on else "disable", item.unit],
                f"{'enabling' if on else 'disabling'} {item.unit}")
            _remember(f"{item.scope}:{item.unit}", not on)
        return f"{item.name}: {'will start automatically' if on else 'switched off'}"

    if action == "stop":
        _do([*_systemctl(user), "stop", item.unit], f"stopping {item.unit}")
        return f"{item.name}: stopped"

    if action == "run":
        if not item.can_run:
            raise ControlError("this item can't be run from here")
        if item.kind in ("service", "timer"):
            unit = item.target if item.kind == "timer" else item.unit
            _do([*_systemctl(user), "start", unit], f"starting {unit}")
            return f"{item.name}: started"
        # autostart and your own cron lines run in your session, as their own unit,
        # so they keep running after this window closes.
        app_id = Path(item.path).name.removesuffix(".desktop") if item.kind == "autostart" else "cron"
        safe = _run(["systemd-escape", app_id]).strip() or "app"
        unit = f"bootdeck-ext-{safe}-{uuid.uuid4().hex[:6]}.service"
        argv = (["gio", "launch", item.path] if item.kind == "autostart"
                else ["/bin/sh", "-c", item.command])
        _do(["systemd-run", "--user", "--collect", "--quiet", f"--unit={unit}",
             "--property=ExitType=cgroup", f"--working-directory={Path.home()}", "--", *argv],
            f"starting {item.name}", timeout=30)
        time.sleep(1.5)
        failed = _run(["systemctl", "--user", "is-failed", unit]).strip() == "failed"
        log = _run(["journalctl", "--user", "-u", unit, "-n", "5", "-o", "cat", "--no-pager"])
        if failed or "Failed with result" in log:
            raise ControlError(f"{item.name} failed to start (journalctl --user -u {unit})")
        if item.kind == "cron":
            _record_manual_run(f"cron:{item.command}")
        return f"{item.name}: started"
    raise ControlError(f"unknown action {action}")
