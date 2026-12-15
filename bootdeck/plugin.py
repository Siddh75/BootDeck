"""The plugin interface: everything a trigger or action file needs.

A plugin is one Python file in a plugins folder. It defines one or more
Trigger / Action subclasses and a module-level ``register(registry)``
function that hands them to the registry:

    from bootdeck.plugin import Action, Field

    class Beep(Action):
        TYPE = "beep"
        DESCRIPTION = "Ring the terminal bell."
        FIELDS = {"times": Field(int, default=1, help="How many beeps")}

        def run(self, event):
            for _ in range(self.config["times"]):
                print("\\a", end="", flush=True)

    def register(registry):
        registry.add_action(Beep)

Nothing in the core needs to change: the daemon, the validator, the CLI and
the GUI all discover the new type from the registry.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("bootdeck.plugins")

#: The two places automations run.
#: "system" = root service started at boot, before anyone logs in.
#: "user"   = per-user service started with the graphical session.
SCOPES = ("system", "user")


class ActionError(Exception):
    """Raise from Action.run() (or Trigger.run()) for an expected failure.

    The engine logs the message as an error, without a traceback, and moves on.
    Any other exception is logged with a traceback; the daemon keeps running
    either way.
    """


@dataclass
class Field:
    """Describes one option a plugin accepts in the YAML.

    type     -- a Python type or tuple of types the value must be (int, str, ...)
    required -- the option must be present
    default  -- value used when the option is absent
    help     -- one line shown by `bootdeck plugins` and in the GUI
    choices  -- if set, the value must be one of these
    """

    type: Any = str
    required: bool = False
    default: Any = None
    help: str = ""
    choices: tuple | None = None

    def type_name(self) -> str:
        types = self.type if isinstance(self.type, tuple) else (self.type,)
        return " or ".join(t.__name__ for t in types)

    def check(self, key: str, value: Any) -> str | None:
        """Return an error message for a bad value, or None if it is fine."""
        types = self.type if isinstance(self.type, tuple) else (self.type,)
        # bool is a subclass of int in Python; don't let `true` pass as a number.
        if isinstance(value, bool) and bool not in types:
            return f"'{key}' must be {self.type_name()}, not true/false"
        # Accept a whole number where a float is wanted.
        if float in types and isinstance(value, int) and not isinstance(value, bool):
            pass
        elif not isinstance(value, types):
            return (f"'{key}' must be {self.type_name()}, "
                    f"got {type(value).__name__} ({value!r})")
        if self.choices is not None and value not in self.choices:
            options = ", ".join(map(str, self.choices))
            return f"'{key}' must be one of: {options} (got {value!r})"
        return None


class _Plugin:
    """Shared base for triggers and actions. Subclass Trigger or Action."""

    KIND = "plugin"
    #: The name used as `type:` in the YAML.
    TYPE = ""
    #: One sentence, shown in `bootdeck plugins` and the GUI.
    DESCRIPTION = ""
    #: Option name -> Field. Keys not listed here are rejected as typos.
    FIELDS: dict[str, Field] = {}
    #: Which daemons may run this plugin ("system", "user").
    SCOPES: frozenset = frozenset(SCOPES)
    #: A sample config for the GUI's "insert template" (without `type`).
    EXAMPLE: dict = {}

    def __init__(self, config: dict, ctx):
        self.ctx = ctx  # bootdeck.context.Context: scope, user, run(), ...
        self.log = logging.getLogger(f"bootdeck.{self.KIND}.{self.TYPE}")
        # Options with defaults filled in; validation has already happened.
        self.config = {key: config.get(key, f.default) for key, f in self.FIELDS.items()}

    @classmethod
    def check(cls, config: dict) -> list[str]:
        """Extra validation beyond the FIELDS type checks.

        Override to check things like value ranges or mutually exclusive
        options. Return a list of human-readable error messages.
        """
        return []


class Trigger(_Plugin):
    """Decides *when* an automation runs.

    The daemon calls run() in its own thread. run() should block, calling
    ``fire(event)`` each time the condition happens, and return soon after
    ``stop`` (a threading.Event) is set. Use ``stop.wait(seconds)`` instead of
    time.sleep() so shutdown and config reloads are quick.
    """

    KIND = "trigger"
    #: Scope used when the automation doesn't say `scope:` in its trigger.
    DEFAULT_SCOPE = "user"

    def run(self, fire: Callable[[dict], None], stop) -> None:
        raise NotImplementedError


class Action(_Plugin):
    """Decides *what* happens. run(event) does the work once.

    ``event`` is a dict from the trigger (always has "automation" and
    "trigger"). Raise ActionError with a clear message when something goes
    wrong. Run external commands with ``self.ctx.run([...])``: it logs,
    honours --dry-run, applies a timeout and, in the system daemon, drops
    root privileges unless you pass ``privileged=True``.
    """

    KIND = "action"
    #: True if this action needs root in the system daemon (e.g. changing
    #: system network settings). Only plugins installed in root-owned folders
    #: are loaded by the system daemon, so this can't be abused from ~/.config.
    PRIVILEGED = False

    def run(self, event: dict) -> None:
        raise NotImplementedError


class Registry:
    """Holds every trigger and action type the loaded plugins registered."""

    def __init__(self):
        self.triggers: dict[str, type[Trigger]] = {}
        self.actions: dict[str, type[Action]] = {}
        self.sources: dict[str, str] = {}  # "trigger:boot" -> file it came from
        self._current_file = "<builtin>"

    def add_trigger(self, cls: type[Trigger], name: str | None = None) -> None:
        self._add(self.triggers, "trigger", cls, name)

    def add_action(self, cls: type[Action], name: str | None = None) -> None:
        self._add(self.actions, "action", cls, name)

    def _add(self, table, kind, cls, name):
        name = name or cls.TYPE
        if not name:
            raise ValueError(f"{cls.__name__} has no TYPE")
        key = f"{kind}:{name}"
        if name in table:
            log.warning("%s type '%s' from %s replaces the one from %s",
                        kind, name, self._current_file, self.sources[key])
        table[name] = cls
        self.sources[key] = self._current_file


def _is_trusted(path: Path) -> bool:
    """True if a file (and its folder) is owned by root and not writable by others.

    The system daemon runs as root, so it must never import code that a normal
    user could have edited.
    """
    for p in (path, path.parent):
        st = p.stat()
        if st.st_uid != 0 or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            return False
    return True


def load_plugins(dirs: list[Path], trusted_only: bool = False) -> Registry:
    """Import every *.py in ``dirs`` (in order) and call its register().

    A broken plugin is logged and skipped; it never stops the others loading.
    Files starting with "_" are ignored, so you can park a plugin by renaming it.
    """
    registry = Registry()
    for folder in dirs:
        folder = Path(folder)
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.py")):
            if path.name.startswith("_"):
                continue
            if trusted_only and not _is_trusted(path):
                log.warning("skipping plugin %s: the system daemon only loads plugins "
                            "owned by root and not writable by other users", path)
                continue
            registry._current_file = str(path)
            try:
                module_name = f"bootdeck_plugin_{path.stem}"
                spec = importlib.util.spec_from_file_location(module_name, path)
                module = importlib.util.module_from_spec(spec)
                sys.modules[module_name] = module
                spec.loader.exec_module(module)
                if not hasattr(module, "register"):
                    log.warning("plugin %s has no register(registry) function; skipped", path)
                    continue
                module.register(registry)
            except Exception:
                log.exception("failed to load plugin %s; skipped", path)
    registry._current_file = "<builtin>"
    return registry


def plugin_dirs(scope: str, home: str | os.PathLike) -> list[Path]:
    """Where plugins are looked up, lowest priority first."""
    builtin = Path(__file__).resolve().parent.parent / "plugins"
    dirs = [builtin, Path("/etc/bootdeck/plugins")]
    if scope == "user":
        dirs.append(Path(home) / ".config/bootdeck/plugins")
    return dirs
