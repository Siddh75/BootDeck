"""Action: show a desktop notification.

    - {type: notify, title: "USB plugged in", body: "{manufacturer} {name}"}

`{key}` in title/body is replaced with values from the trigger's event, e.g.
{automation}, {trigger}; usb adds {vendor} {product} {name} {manufacturer};
network adds {state} {target}. Unknown keys are left as they are.
"""

import shutil
import string

from autoboot.plugin import Action, ActionError, Field


class _Keep(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def fill(template: str, event: dict) -> str:
    try:
        return string.Formatter().vformat(template, (), _Keep(event))
    except (ValueError, IndexError, AttributeError):  # stray braces: show as written
        return template


class NotifyAction(Action):
    TYPE = "notify"
    DESCRIPTION = "Show a desktop notification (title/body can use {event} values)."
    SCOPES = frozenset({"user"})
    FIELDS = {
        "title": Field(str, required=True, help="headline"),
        "body": Field(str, default="", help="text under the title"),
        "icon": Field(str, default="", help="icon name, e.g. network-wireless or dialog-information"),
        "urgency": Field(str, default="normal", choices=("low", "normal", "critical")),
        "timeout": Field(int, help="milliseconds to show it (default: desktop decides)"),
    }
    EXAMPLE = {"title": "Autoboot", "body": "{automation} ran"}

    def run(self, event):
        c = self.config
        title, body = fill(c["title"], event), fill(c["body"], event)
        if shutil.which("notify-send"):
            argv = ["notify-send", "--app-name=Autoboot", f"--urgency={c['urgency']}"]
            if c["icon"]:
                argv.append(f"--icon={c['icon']}")
            if c["timeout"] is not None:
                argv.append(f"--expire-time={c['timeout']}")
            self.ctx.run(argv + ["--", title, body], timeout=15)
        elif shutil.which("gdbus"):
            # Same thing over D-Bus, for systems without libnotify-bin.
            q = lambda s: '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
            self.ctx.run(["gdbus", "call", "--session", "--dest", "org.freedesktop.Notifications",
                          "--object-path", "/org/freedesktop/Notifications",
                          "--method", "org.freedesktop.Notifications.Notify",
                          "Autoboot", "0", c["icon"] or "", title, body, "[]", "{}",
                          str(c["timeout"] if c["timeout"] is not None else -1)], timeout=15)
        else:
            raise ActionError("neither notify-send nor gdbus found (apt install libnotify-bin)")


def register(registry):
    registry.add_action(NotifyAction)
