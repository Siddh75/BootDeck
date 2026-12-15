"""Load, validate and save ~/.config/bootdeck/automations.yaml.

Validation never stops at the first problem: every bad automation is reported
(with its line number) and skipped, and the good ones still run.
"""

from __future__ import annotations

import os
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .plugin import Registry, SCOPES

# Keys allowed at the top level of one automation.
AUTOMATION_KEYS = {"name", "enabled", "description", "trigger", "actions", "on_error"}
# Keys every trigger / action accepts besides the plugin's own FIELDS.
TRIGGER_COMMON = {"type", "scope"}
ACTION_COMMON = {"type"}

HEADER = """\
# BootDeck automations. Edit by hand or with `bootdeck-gui`.
# Check it with:  bootdeck validate      List plugins:  bootdeck plugins
# Note: the GUI rewrites this file, so comments other than this header are lost.
"""


class ConfigError(Exception):
    """The file as a whole can't be used (missing, unreadable, bad YAML)."""


@dataclass
class Automation:
    name: str
    enabled: bool
    trigger: dict
    actions: list[dict]
    on_error: str          # "continue" or "stop"
    scope: str             # which daemon runs it
    line: int | None = None


@dataclass
class LoadResult:
    automations: list[Automation] = field(default_factory=list)  # valid ones only
    errors: list[str] = field(default_factory=list)
    raw: list = field(default_factory=list)  # the parsed YAML, untouched (for the GUI)


def default_path(home: str | os.PathLike | None = None) -> Path:
    return Path(home or Path.home()) / ".config/bootdeck/automations.yaml"


def read_text(path: Path, owner_uid: int | None = None) -> str:
    """Read the file. With owner_uid (system daemon), refuse files other users could edit."""
    try:
        if owner_uid is not None:
            st = os.lstat(path)
            if stat.S_ISLNK(st.st_mode):
                raise ConfigError(f"{path}: is a symlink; the system daemon only reads a regular file")
            if st.st_uid not in (owner_uid, 0):
                raise ConfigError(f"{path}: must be owned by you (uid {owner_uid}), not uid {st.st_uid}")
            if st.st_mode & stat.S_IWOTH:
                raise ConfigError(f"{path}: is writable by every user; run: chmod 600 {path}")
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(f"{path}: not found (create it, or run install.sh)") from None
    except OSError as e:
        raise ConfigError(f"{path}: {e.strerror}") from None


def parse(text: str, source: str = "automations.yaml") -> tuple[list, list[int | None]]:
    """YAML text -> (list of automations, line number of each)."""
    try:
        data = yaml.safe_load(text)
        root = yaml.compose(text)
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f"{source}:{mark.line + 1}:{mark.column + 1}" if mark else source
        problem = getattr(e, "problem", None) or str(e)
        raise ConfigError(f"{where}: YAML syntax error: {problem}") from None
    if data is None:
        return [], []
    if not isinstance(data, list):
        raise ConfigError(f"{source}: the top level must be a list of automations "
                          "(each starting with '- name: ...'), not a "
                          f"{type(data).__name__}")
    lines = [n.start_mark.line + 1 for n in root.value] if isinstance(root, yaml.SequenceNode) else []
    lines += [None] * (len(data) - len(lines))
    return data, lines


def _check_plugin(kind: str, spec, table: dict, common: set, where: str) -> tuple[list[str], type | None]:
    """Validate one trigger/action mapping. Returns (errors, plugin class)."""
    if not isinstance(spec, dict):
        return [f"{where}: must be a mapping like {{type: ...}}, got {spec!r}"], None
    ptype = spec.get("type")
    if not ptype:
        return [f"{where}: missing 'type'"], None
    cls = table.get(ptype)
    if cls is None:
        known = ", ".join(sorted(table)) or "none loaded"
        return [f"{where}: unknown {kind} type '{ptype}' (available: {known})"], None

    errors = []
    where = f"{where} ({ptype})"
    for key in spec:
        if key not in cls.FIELDS and key not in common:
            allowed = ", ".join(sorted(set(cls.FIELDS) | common))
            errors.append(f"{where}: unknown option '{key}' (allowed: {allowed})")
    for key, f in cls.FIELDS.items():
        if key in spec and spec[key] is not None:
            msg = f.check(key, spec[key])
            if msg:
                errors.append(f"{where}: {msg}")
        elif f.required:
            errors.append(f"{where}: missing required option '{key}'"
                          + (f" ({f.help})" if f.help else ""))
    if not errors:
        try:
            errors += [f"{where}: {m}" for m in cls.check(spec)]
        except Exception as e:  # a buggy plugin check must not break loading
            errors.append(f"{where}: plugin check crashed: {e!r}")
    return errors, cls


def validate(data: list, registry: Registry, lines: list | None = None,
             source: str = "automations.yaml") -> LoadResult:
    result = LoadResult(raw=data)
    lines = lines or [None] * len(data)
    seen_names = set()

    for i, item in enumerate(data):
        line = lines[i] if i < len(lines) else None
        label = f"{source}:{line}" if line else source
        if not isinstance(item, dict):
            result.errors.append(f"{label}: automation #{i + 1} must be a mapping with "
                                 f"name/trigger/actions, got {item!r}")
            continue
        name = item.get("name")
        where = f"{label}: automation #{i + 1}" + (f" '{name}'" if name else "")
        errors = []

        if not isinstance(name, str) or not name.strip():
            errors.append(f"{where}: needs a 'name' (text)")
        elif name in seen_names:
            errors.append(f"{where}: duplicate name; every automation needs a unique name")
        else:
            seen_names.add(name)
        for key in item:
            if key not in AUTOMATION_KEYS:
                errors.append(f"{where}: unknown key '{key}' "
                              f"(allowed: {', '.join(sorted(AUTOMATION_KEYS))})")
        enabled = item.get("enabled", True)
        if not isinstance(enabled, bool):
            errors.append(f"{where}: 'enabled' must be true or false")
        on_error = item.get("on_error", "continue")
        if on_error not in ("continue", "stop"):
            errors.append(f"{where}: 'on_error' must be 'continue' or 'stop'")

        # Trigger and the scope it implies.
        trig = item.get("trigger")
        scope = None
        if trig is None:
            errors.append(f"{where}: missing 'trigger'")
        else:
            terrs, tcls = _check_plugin("trigger", trig, registry.triggers, TRIGGER_COMMON,
                                        f"{where}: trigger")
            errors += terrs
            if tcls:
                scope = trig.get("scope", tcls.DEFAULT_SCOPE)
                if scope not in SCOPES:
                    errors.append(f"{where}: trigger 'scope' must be one of {', '.join(SCOPES)}")
                    scope = None
                elif scope not in tcls.SCOPES:
                    errors.append(f"{where}: trigger '{tcls.TYPE}' can't run in the {scope} "
                                  f"daemon (it supports: {', '.join(sorted(tcls.SCOPES))})")

        # Actions, which must all be able to run in that scope.
        actions = item.get("actions")
        if not isinstance(actions, list) or not actions:
            errors.append(f"{where}: 'actions' must be a non-empty list")
            actions = []
        for j, act in enumerate(actions):
            aerrs, acls = _check_plugin("action", act, registry.actions, ACTION_COMMON,
                                        f"{where}: actions[{j}]")
            errors += aerrs
            if acls and scope and scope not in acls.SCOPES:
                why = (" (system-scope automations run at boot, before there is a desktop "
                       "session to show windows or notifications in)" if scope == "system" else "")
                errors.append(f"{where}: actions[{j}] ({acls.TYPE}) can't run in the {scope} "
                              f"daemon{why}")

        if errors:
            result.errors += errors
            continue
        result.automations.append(Automation(
            name=name, enabled=enabled, trigger=trig, actions=actions,
            on_error=on_error, scope=scope, line=line))
    return result


def load(path: Path, registry: Registry, owner_uid: int | None = None) -> LoadResult:
    """Read + parse + validate. Raises ConfigError only for whole-file problems."""
    text = read_text(path, owner_uid)
    data, lines = parse(text, path.name)
    return validate(data, registry, lines, path.name)


def save(path: Path, data: list) -> None:
    """Write atomically (temp file + rename) with mode 600: it may hold a Wi-Fi password."""
    path.parent.mkdir(parents=True, exist_ok=True)
    body = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=False)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".automations-", suffix=".yaml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(HEADER + "\n" + body)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
