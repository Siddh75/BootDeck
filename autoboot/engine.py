"""The daemon: start a thread per trigger, run actions when they fire, hot-reload the config."""

from __future__ import annotations

import hashlib
import logging
import signal
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config
from .context import Context
from .plugin import ActionError, Registry

log = logging.getLogger("autoboot.engine")


class _Running:
    """One started automation: its trigger thread and stop flag."""

    def __init__(self, automation: config.Automation):
        self.automation = automation
        self.stop = threading.Event()
        self.busy = threading.Lock()  # stops the same automation overlapping itself
        self.thread: threading.Thread | None = None


class Engine:
    def __init__(self, ctx: Context, registry: Registry, path: Path, poll_seconds: float = 3.0):
        self.ctx = ctx
        self.registry = registry
        self.path = path
        self.poll_seconds = poll_seconds
        self.running: list[_Running] = []
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="action")
        self._shutdown = threading.Event()
        self._reload = threading.Event()
        self._digest = None

    # ---- loading -----------------------------------------------------------

    def _read_digest(self) -> str | None:
        try:
            return hashlib.sha256(self.path.read_bytes()).hexdigest()
        except OSError:
            return None

    def load(self) -> None:
        """(Re)load the config and restart triggers. Never raises."""
        self.stop_all()
        self._digest = self._read_digest()
        owner = self.ctx.uid if self.ctx.scope == "system" else None
        try:
            result = config.load(self.path, self.registry, owner_uid=owner)
        except config.ConfigError as e:
            log.error("%s; no automations running until it is fixed", e)
            return
        for err in result.errors:
            log.error("config: %s (this automation is skipped)", err)

        mine = [a for a in result.automations if a.scope == self.ctx.scope]
        active = [a for a in mine if a.enabled]
        log.info("loaded %s: %d automation(s) for the %s daemon, %d enabled%s",
                 self.path, len(mine), self.ctx.scope, len(active),
                 f", {len(result.errors)} error(s)" if result.errors else "")
        for a in active:
            self._start(a)

    def _start(self, a: config.Automation) -> None:
        tcls = self.registry.triggers[a.trigger["type"]]
        try:
            trigger = tcls(a.trigger, self.ctx)
            trigger.automation_name = a.name
        except Exception:
            log.exception("[%s] could not set up trigger '%s'", a.name, tcls.TYPE)
            return
        r = _Running(a)

        def fire(event: dict | None = None):
            self._fire(r, dict(event or {}))

        def loop():
            # If a trigger crashes, log it and restart it after a pause.
            while not r.stop.is_set():
                try:
                    trigger.run(fire, r.stop)
                    return  # returned normally: a one-shot trigger (boot, login) is done
                except ActionError as e:
                    log.error("[%s] trigger '%s' failed: %s; retrying in 30s", a.name, tcls.TYPE, e)
                except Exception:
                    log.exception("[%s] trigger '%s' crashed; retrying in 30s", a.name, tcls.TYPE)
                r.stop.wait(30)

        r.thread = threading.Thread(target=loop, name=f"trigger:{a.name}", daemon=True)
        r.thread.start()
        self.running.append(r)
        log.info("[%s] watching: %s", a.name, describe_trigger(a.trigger))

    def stop_all(self) -> None:
        for r in self.running:
            r.stop.set()
        for r in self.running:
            if r.thread:
                r.thread.join(timeout=5)
                if r.thread.is_alive():
                    log.warning("[%s] trigger did not stop within 5s", r.automation.name)
        self.running = []

    # ---- firing ------------------------------------------------------------

    def _fire(self, r: _Running, event: dict) -> None:
        a = r.automation
        event.setdefault("trigger", a.trigger["type"])
        event["automation"] = a.name
        if not r.busy.acquire(blocking=False):
            log.warning("[%s] fired again while still running; this run is skipped", a.name)
            return
        log.info("[%s] triggered (%s)", a.name, ", ".join(f"{k}={v}" for k, v in event.items()
                                                         if k not in ("automation",)))

        def job():
            try:
                run_actions(a, event, self.registry, self.ctx)
            finally:
                r.busy.release()
        self.pool.submit(job)

    # ---- main loop ---------------------------------------------------------

    def serve(self) -> int:
        signal.signal(signal.SIGTERM, lambda *_: self._shutdown.set())
        signal.signal(signal.SIGINT, lambda *_: self._shutdown.set())
        signal.signal(signal.SIGHUP, lambda *_: self._reload.set())

        log.info("autoboot %s daemon starting for user %s%s", self.ctx.scope, self.ctx.user,
                 " (dry run)" if self.ctx.dry_run else "")
        self.load()
        self.ctx.startup = False  # from now on, boot/login triggers won't fire again

        while not self._shutdown.wait(self.poll_seconds):
            if self._reload.is_set() or self._read_digest() != self._digest:
                self._reload.clear()
                log.info("config changed; reloading")
                self.load()

        log.info("stopping")
        self.stop_all()
        self.pool.shutdown(wait=True, cancel_futures=True)
        if self.ctx.scope == "user" and not _desktop_session_continues():
            # You are logging out (or shutting down): let login automations
            # fire again at the next login. A restart of the service while the
            # desktop keeps running (reinstall, crash) keeps the markers, so
            # your apps aren't launched a second time.
            self.ctx.clear_markers("login")
        return 0


def _desktop_session_continues() -> bool:
    """True if the GNOME session is still up, i.e. only this service is stopping.

    At logout, graphical-session.target is stopping at the same moment we are
    (our unit is PartOf it), so its state is "deactivating" or "inactive".
    """
    try:
        out = subprocess.run(["systemctl", "--user", "show", "-p", "ActiveState", "--value",
                              "graphical-session.target"], capture_output=True, text=True,
                             timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return False
    return out == "active"


def run_actions(a: config.Automation, event: dict, registry: Registry, ctx: Context) -> bool:
    """Run an automation's actions in order. Returns True if all succeeded."""
    started = time.monotonic()
    event.setdefault("automation", a.name)
    event.setdefault("trigger", a.trigger["type"])
    if not ctx.dry_run:
        ctx.status.started(a.name, trigger=event["trigger"], scope=a.scope,
                           manual=event["trigger"] == "manual")
    first_error = None
    ok = True
    for i, spec in enumerate(a.actions):
        acls = registry.actions[spec["type"]]
        label = f"[{a.name}] action {i + 1}/{len(a.actions)} '{acls.TYPE}'"
        try:
            acls(spec, ctx).run(event)
            log.info("%s done", label)
        except ActionError as e:
            ok = False
            first_error = first_error or f"{acls.TYPE}: {e}"
            log.error("%s failed: %s", label, e)
        except Exception as e:
            ok = False
            first_error = first_error or f"{acls.TYPE} crashed: {e!r}"
            log.exception("%s crashed", label)
        if not ok and a.on_error == "stop":
            log.warning("[%s] on_error is 'stop'; skipping the remaining actions", a.name)
            break
    log.info("[%s] finished %s in %.1fs", a.name, "OK" if ok else "with errors",
             time.monotonic() - started)
    if not ctx.dry_run:
        ctx.status.finished(a.name, ok, first_error)
    return ok


def describe_trigger(trigger: dict) -> str:
    """'time (at=08:30)' style summary for logs and the GUI."""
    opts = ", ".join(f"{k}={v}" for k, v in trigger.items() if k != "type")
    return f"{trigger.get('type')}" + (f" ({opts})" if opts else "")
