"""Trigger: once per boot, in the system daemon (before anyone logs in)."""

from autoboot.plugin import Field, Trigger


class BootTrigger(Trigger):
    TYPE = "boot"
    DESCRIPTION = "Once per boot, as root, before login."
    SCOPES = frozenset({"system"})
    DEFAULT_SCOPE = "system"
    FIELDS = {"delay": Field((int, float), default=0, help="seconds to wait after the daemon starts")}
    EXAMPLE = {"delay": 0}

    def __init__(self, config, ctx):
        super().__init__(config, ctx)
        # Only the daemon's first config load counts as "boot". Editing the
        # file later (a reload) must not re-run boot jobs.
        self.at_startup = ctx.startup

    def run(self, fire, stop):
        if not self.at_startup:
            return
        if stop.wait(self.config["delay"]):
            return
        # The marker lives in /run (tmpfs), so it survives daemon restarts
        # but not a reboot: exactly "once per boot".
        if self.ctx.mark_once("boot", self.automation_name):
            fire({"trigger": "boot"})
        else:
            self.log.info("[%s] already ran this boot; not repeating after a daemon restart",
                          self.automation_name)


def register(registry):
    registry.add_trigger(BootTrigger)
