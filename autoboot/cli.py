"""Command line: `autoboot daemon|validate|list|plugins|run|status`."""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import os
import pwd
import subprocess
import sys
from pathlib import Path

from . import __version__, config, logsetup
from .context import Context
from .engine import Engine, describe_trigger, run_actions
from .plugin import load_plugins, plugin_dirs

log = logging.getLogger("autoboot")


def _target_user(args) -> str:
    """The desktop user whose config we use. Under sudo, default to the sudo caller."""
    return args.user or os.environ.get("SUDO_USER") or pwd.getpwuid(os.getuid()).pw_name


def _setup(args, scope: str):
    user = _target_user(args)
    home = pwd.getpwnam(user).pw_dir
    path = Path(args.config) if args.config else config.default_path(home)
    # The root daemon only imports plugins from root-owned folders.
    trusted = scope == "system" and os.geteuid() == 0
    registry = load_plugins(plugin_dirs(scope, home), trusted_only=trusted)
    return user, path, registry


def cmd_daemon(args) -> int:
    user, path, registry = _setup(args, args.scope)
    if args.scope == "system" and os.geteuid() != 0:
        log.warning("system scope without root: privileged actions (hotspot) will rely on polkit")
    ctx = Context(args.scope, user, dry_run=args.dry_run)
    return Engine(ctx, registry, path).serve()


def cmd_validate(args) -> int:
    _, path, registry = _setup(args, "user")
    try:
        result = config.load(path, registry)
    except config.ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    for a in result.automations:
        state = "on " if a.enabled else "off"
        print(f"  ok  [{state}] {a.name}  ({a.scope} daemon; {describe_trigger(a.trigger)}"
              f" -> {', '.join(x['type'] for x in a.actions)})")
    for err in result.errors:
        print(f"error: {err}", file=sys.stderr)
    print(f"{path}: {len(result.automations)} valid, {len(result.errors)} error(s)")
    return 1 if result.errors else 0


def cmd_list(args) -> int:
    _, path, registry = _setup(args, "user")
    try:
        result = config.load(path, registry)
    except config.ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    for a in result.automations:
        print(f"{'on ' if a.enabled else 'off'}  {a.scope:6}  {a.name}")
    if result.errors:
        print(f"({len(result.errors)} invalid automation(s); run `autoboot validate`)", file=sys.stderr)
    return 0


def cmd_plugins(args) -> int:
    _, _, registry = _setup(args, "user")
    for title, table in (("Triggers", registry.triggers), ("Actions", registry.actions)):
        print(f"{title}:")
        for name, cls in sorted(table.items()):
            scopes = "/".join(sorted(cls.SCOPES))
            extra = f", default scope {cls.DEFAULT_SCOPE}" if hasattr(cls, "DEFAULT_SCOPE") else ""
            print(f"  {name}  [{scopes}{extra}]  {cls.DESCRIPTION}")
            for key, f in cls.FIELDS.items():
                req = "required" if f.required else f"default {f.default!r}"
                choices = f"; one of {', '.join(map(str, f.choices))}" if f.choices else ""
                print(f"      {key} ({f.type_name()}, {req}{choices}) {f.help}")
        print()
    return 0


def cmd_run(args) -> int:
    """Run one automation's actions right now, ignoring its trigger. Good for testing."""
    _, path, registry = _setup(args, "user")
    try:
        result = config.load(path, registry)
    except config.ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    match = [a for a in result.automations if a.name == args.name]
    if not match:
        bad = [e for e in result.errors if f"'{args.name}'" in e]
        for err in bad:
            print(f"error: {err}", file=sys.stderr)
        if not bad:
            print(f"error: no automation named {args.name!r}", file=sys.stderr)
        return 1
    a = match[0]
    if a.scope == "system" and os.geteuid() != 0:
        print("note: this is a system (boot-time) automation; running it as you, "
              "so NetworkManager may ask polkit for permission", file=sys.stderr)
    ctx = Context(a.scope, _target_user(args), dry_run=args.dry_run)
    ok = run_actions(a, {"trigger": "manual"}, registry, ctx)
    return 0 if ok else 1


def cmd_apps(args) -> int:
    """Search installed applications, for use as `launch: {desktop: <id>}`."""
    try:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio
    except (ImportError, ValueError):
        print("error: needs python3-gi (apt install python3-gi)", file=sys.stderr)
        return 1
    words = [w.lower() for w in args.words]
    found = []
    for app in Gio.AppInfo.get_all():
        if not app.get_id() or not (args.all or app.should_show()):
            continue
        keywords = app.get_keywords() if isinstance(app, Gio.DesktopAppInfo) else []
        text = " ".join([app.get_display_name() or "", app.get_id(), app.get_description() or "",
                         app.get_executable() or "", *keywords]).lower()
        if all(w in text for w in words):
            found.append((app.get_display_name() or "", app.get_id().removesuffix(".desktop")))
    width = max((len(n) for n, _ in found), default=0)
    for name, app_id in sorted(found, key=lambda x: x[0].lower()):
        print(f"{name:<{width}}  {app_id}")
    if found:
        print(f"\n{len(found)} app(s). Use the id on the right:  - {{type: launch, desktop: <id>}}",
              file=sys.stderr)
    else:
        print("no matching applications" + ("" if args.all else " (try --all for hidden ones)"),
              file=sys.stderr)
    return 0 if found else 1


def cmd_external(args) -> int:
    """List startup items configured outside Autoboot (autostart, cron, systemd)."""
    from . import external
    items = external.scan()
    if not args.all:
        items = [i for i in items if i.custom]
    for kind, title in external.KINDS.items():
        group = [i for i in items if i.kind == kind]
        if not group:
            continue
        print(f"{title}:")
        for i in group:
            flag = "on " if i.enabled else "off"
            src = "" if i.custom else "  [package]"
            ran = i.run
            when = f" {dt.datetime.fromtimestamp(ran['when']):%d %b %H:%M}" if ran.get("when") else ""
            print(f"  {flag} {i.scope:6} {i.name}  ({i.when}){src}   [{ran['state']}{when}]")
            print(f"             {i.command}")
            if i.notes:
                print(f"             {'; '.join(i.notes)}")
        print()
    if not args.all:
        print("Showing only items added by you or installer scripts; --all adds ones from packages.")
    return 0


def cmd_status(args) -> int:
    user = _target_user(args)
    for label, cmd in (("system", ["systemctl", "is-active", f"autoboot-system@{user}.service"]),
                       ("user  ", ["systemctl", "--user", "is-active", "autoboot.service"])):
        state = subprocess.run(cmd, capture_output=True, text=True).stdout.strip() or "unknown"
        print(f"{label} daemon: {state}")
    print("logs:   journalctl -u autoboot-system@%s -b    journalctl --user -u autoboot -b" % user)
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="autoboot", description="Run simple 'when X, do Y' automations.")
    p.add_argument("--version", action="version", version=f"autoboot {__version__}")
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging (shows every command)")
    p.add_argument("--config", help="config file (default ~USER/.config/autoboot/automations.yaml)")
    p.add_argument("--user", help="whose config to use (default: you, or $SUDO_USER under sudo)")
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("daemon", help="run automations (what the systemd services start)")
    d.add_argument("--scope", choices=("system", "user"), default="user")
    d.add_argument("--dry-run", action="store_true", help="log commands that change things instead of running them")
    d.set_defaults(func=cmd_daemon)

    sub.add_parser("validate", help="check the config and explain any errors").set_defaults(func=cmd_validate)
    sub.add_parser("list", help="list automations").set_defaults(func=cmd_list)
    sub.add_parser("plugins", help="list trigger and action types and their options").set_defaults(func=cmd_plugins)
    sub.add_parser("status", help="show whether the services are running").set_defaults(func=cmd_status)

    ex = sub.add_parser("external", help="list apps and commands set to run outside Autoboot")
    ex.add_argument("--all", action="store_true", help="include items installed by packages")
    ex.set_defaults(func=cmd_external)

    ap = sub.add_parser("apps", help="search installed applications (ids for the launch action)")
    ap.add_argument("words", nargs="*", help="search words (all must match); none lists everything")
    ap.add_argument("--all", action="store_true", help="include hidden (NoDisplay) apps")
    ap.set_defaults(func=cmd_apps)

    r = sub.add_parser("run", help="run one automation's actions now (ignores its trigger)")
    r.add_argument("name")
    r.add_argument("--dry-run", action="store_true")
    r.set_defaults(func=cmd_run)

    args = p.parse_args(argv)
    logsetup.setup(args.verbose)
    return args.func(args)
