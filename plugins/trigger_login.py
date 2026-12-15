"""Trigger: once when you log in to the desktop (user daemon)."""

from autoboot.plugin import Field, Trigger


class LoginTrigger(Trigger):
    TYPE = "login"
    DESCRIPTION = "Once per desktop login, in your session."
    SCOPES = frozenset({"user"})
    DEFAULT_SCOPE = "user"
    FIELDS = {"delay": Field((int, float), default=0,
                             help="seconds to wait after login (e.g. let the panel and network settle)")}
    EXAMPLE = {"delay": 5}

    def __init__(self, config, ctx):
        super().__init__(config, ctx)
        self.at_startup = ctx.startup

    def run(self, fire, stop):
        # The user service starts with the graphical session, so "daemon
        # startup" is "login". The marker (in $XDG_RUNTIME_DIR) stops a crash
        # restart from launching your apps twice; a clean stop clears it.
        if not self.at_startup:
            return
        if stop.wait(self.config["delay"]):
            return
        if self.ctx.mark_once("login", self.automation_name):
            fire({"trigger": "login"})
        else:
            self.log.info("[%s] already ran this session", self.automation_name)


def register(registry):
    registry.add_trigger(LoginTrigger)
