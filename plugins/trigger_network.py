"""Trigger: when the network (or one interface / connection) goes up or down.

    trigger: {type: network, event: up}                      # any connectivity
    trigger: {type: network, event: down, interface: wlo1}
    trigger: {type: network, event: up, connection: "Home WiFi"}

Asks NetworkManager via nmcli every `interval` seconds and fires on a change.
The state when the daemon starts is the baseline; it doesn't fire for it.
"""

from autoboot.plugin import ActionError, Field, Trigger


def _split_terse(line: str) -> list[str]:
    """Split one `nmcli -t` line on ':' honouring its '\\:' escapes."""
    out, cur, esc = [], [], False
    for ch in line:
        if esc:
            cur.append(ch)
            esc = False
        elif ch == "\\":
            esc = True
        elif ch == ":":
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return out


class NetworkTrigger(Trigger):
    TYPE = "network"
    DESCRIPTION = "When connectivity, an interface or a NetworkManager connection goes up/down."
    SCOPES = frozenset({"system", "user"})
    DEFAULT_SCOPE = "user"
    FIELDS = {
        "event": Field(str, default="up", choices=("up", "down", "change"), help="which transition fires"),
        "interface": Field(str, help="device name, e.g. wlo1 (see `nmcli device`)"),
        "connection": Field(str, help="NetworkManager connection name (see `nmcli connection`)"),
        "interval": Field((int, float), default=5, help="seconds between checks"),
    }
    EXAMPLE = {"event": "up"}

    @classmethod
    def check(cls, config):
        if config.get("interface") and config.get("connection"):
            return ["use 'interface' or 'connection', not both"]
        return []

    def _is_up(self) -> bool:
        run = lambda argv: self.ctx.run(argv, readonly=True, timeout=15).stdout.splitlines()
        if self.config["interface"]:
            for line in run(["nmcli", "-t", "-f", "DEVICE,STATE", "device"]):
                dev, state = (_split_terse(line) + [""])[:2]
                if dev == self.config["interface"]:
                    return state.startswith("connected")
            return False
        if self.config["connection"]:
            names = [_split_terse(l)[0] for l in run(["nmcli", "-t", "-f", "NAME", "connection", "show", "--active"])]
            return self.config["connection"] in names
        state = run(["nmcli", "-t", "-f", "STATE", "general"])
        return bool(state) and state[0].startswith("connected")

    def run(self, fire, stop):
        what = self.config["interface"] or self.config["connection"] or "network"
        previous = None
        while True:
            try:
                up = self._is_up()
            except ActionError as e:
                self.log.warning("could not read network state: %s", e)
                up = previous
            if previous is not None and up is not None and up != previous:
                state = "up" if up else "down"
                if self.config["event"] in (state, "change"):
                    fire({"trigger": "network", "state": state, "target": what})
            previous = up
            if stop.wait(self.config["interval"]):
                return


def register(registry):
    registry.add_trigger(NetworkTrigger)
