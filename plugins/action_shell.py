"""Action: run a shell command (via /bin/sh -c, so pipes, && and $VARS work).

    - {type: shell, command: "echo booted >> ~/boot.log"}
    - type: shell
      command: rsync -a ~/Documents /media/backup/
      timeout: 3600

Runs as you, also in the system (boot) daemon. Trigger details arrive as
environment variables, e.g. $BOOTDECK_AUTOMATION, $BOOTDECK_TRIGGER and for
usb $BOOTDECK_VENDOR, $BOOTDECK_NAME. They are deliberately *not* pasted into
the command text: a USB device chooses its own name, and pasting it into a
shell command would let a malicious stick run code.
"""

import os
import re

from bootdeck.plugin import Action, Field


class ShellAction(Action):
    TYPE = "shell"
    DESCRIPTION = "Run a shell command as you (trigger details in $BOOTDECK_* variables)."
    SCOPES = frozenset({"system", "user"})
    FIELDS = {
        "command": Field(str, required=True, help="shell command line"),
        "timeout": Field((int, float), default=300, help="seconds before it is killed"),
        "cwd": Field(str, help="working directory (default: your home)"),
        "env": Field(dict, default=None, help="extra environment variables"),
        "ignore_exit_code": Field(bool, default=False, help="don't treat a non-zero exit as a failure"),
    }
    EXAMPLE = {"command": "echo \"$BOOTDECK_AUTOMATION ran\" >> ~/bootdeck-test.log"}

    def run(self, event):
        c = self.config
        env = {str(k): str(v) for k, v in (c["env"] or {}).items()}
        for key, value in event.items():
            env["BOOTDECK_" + re.sub(r"\W", "_", str(key)).upper()] = str(value)
        cwd = os.path.expanduser(c["cwd"]) if c["cwd"] else None
        if cwd is None and self.ctx.scope == "user":
            cwd = os.path.expanduser("~")
        proc = self.ctx.run(["/bin/sh", "-c", c["command"]], timeout=c["timeout"], env=env,
                            cwd=cwd, check=not c["ignore_exit_code"])
        for stream, text in (("out", proc.stdout), ("err", proc.stderr)):
            for line in text.strip().splitlines()[:50]:
                self.log.info("[%s] %s", stream, line)


def register(registry):
    registry.add_action(ShellAction)
