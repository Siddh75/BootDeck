"""Action: create (or update) and enable a system-wide NetworkManager Wi-Fi hotspot.

    - type: nmcli_hotspot
      ssid: MyHotspot
      password: yourpass123        # 8-63 characters (WPA2)
      # ifname: wlo1               # optional; first Wi-Fi device if omitted
      # band: bg                   # bg = 2.4 GHz (most compatible), a = 5 GHz
      # con_name: bootdeck-hotspot

What it does, all with plain nmcli:
 1. waits for NetworkManager to finish starting (nm-online -s)
 2. picks the Wi-Fi device and checks it supports AP mode (warns if not)
 3. creates connection `con_name` (mode ap, ipv4 shared, WPA2-PSK,
    autoconnect on) or updates it if the settings differ
 4. turns Wi-Fi on and brings the connection up, unless it is already up

Because the connection is a normal system connection with autoconnect,
NetworkManager itself also brings it up on later boots; this action makes
sure it exists, matches your config, and is actually active.
"""

from __future__ import annotations

import re
import shutil
import time
from pathlib import Path

from bootdeck.plugin import Action, ActionError, Field


def _split(line: str) -> list[str]:
    """Split an `nmcli -t` line on unescaped ':'."""
    return [p.replace("\\:", ":").replace("\\\\", "\\") for p in re.split(r"(?<!\\):", line)]


class HotspotAction(Action):
    TYPE = "nmcli_hotspot"
    DESCRIPTION = "Create/enable a system-wide NetworkManager Wi-Fi hotspot with autoconnect."
    SCOPES = frozenset({"system", "user"})
    PRIVILEGED = True  # changes system network settings
    FIELDS = {
        "ssid": Field(str, required=True, help="network name (1-32 bytes)"),
        "password": Field(str, required=True, help="WPA2 password, 8-63 characters"),
        "ifname": Field(str, help="Wi-Fi device (see `nmcli device`); default: the first one"),
        "con_name": Field(str, default="bootdeck-hotspot", help="NetworkManager connection name"),
        "band": Field(str, default="bg", choices=("bg", "a"), help="bg = 2.4 GHz, a = 5 GHz"),
        "channel": Field(int, help="Wi-Fi channel (optional; must suit the band)"),
        "autoconnect": Field(bool, default=True, help="let NetworkManager start it at boot too"),
        "priority": Field(int, default=10,
                          help="autoconnect priority; higher than your normal Wi-Fi (0) so the hotspot wins"),
        "require_ap": Field(bool, default=False,
                            help="fail instead of just warning when the adapter reports no AP mode"),
    }
    EXAMPLE = {"ssid": "MyHotspot", "password": "change-me-123"}

    @classmethod
    def check(cls, config):
        errors = []
        if not 1 <= len(config["ssid"].encode()) <= 32:
            errors.append("'ssid' must be 1-32 bytes long")
        if not 8 <= len(config["password"]) <= 63:
            errors.append("'password' must be 8-63 characters (a WPA2 requirement)")
        return errors

    # -- helpers ---------------------------------------------------------------

    def _nmcli(self, *args, readonly=False, check=True, timeout=60):
        return self.ctx.run(["nmcli", *args], privileged=True, readonly=readonly, check=check,
                            timeout=timeout, redact=(self.config["password"],))

    def _lines(self, *args):
        return [_split(l) for l in self._nmcli("-t", *args, readonly=True).stdout.splitlines() if l]

    def _wifi_device(self) -> str:
        wifi = [d for d, t, *_ in self._lines("-f", "DEVICE,TYPE", "device") if t == "wifi"]
        want = self.config["ifname"]
        if want:
            if want not in wifi:
                raise ActionError(f"'{want}' is not a Wi-Fi device NetworkManager manages "
                                  f"(Wi-Fi devices: {', '.join(wifi) or 'none'})")
            return want
        if not wifi:
            raise ActionError("no Wi-Fi device found (check `nmcli device`; is the adapter "
                              "blocked? try `rfkill list`)")
        return wifi[0]

    def _ap_support(self, ifname: str) -> bool | None:
        """True/False if we can tell whether the adapter can be an access point."""
        out = self._lines("-f", "WIFI-PROPERTIES.AP", "device", "show", ifname)
        for key, *value in out:
            if key.endswith(".AP") and value:
                return value[0].strip().lower() == "yes"
        # Fall back to `iw` (apt install iw) if nmcli didn't say.
        phy = Path(f"/sys/class/net/{ifname}/phy80211/name")
        if shutil.which("iw") and phy.exists():
            info = self.ctx.run(["iw", "phy", phy.read_text().strip(), "info"],
                                readonly=True, check=False).stdout
            m = re.search(r"Supported interface modes:\n((?:\s+\* .*\n)+)", info)
            if m:
                return bool(re.search(r"\*\s+AP\s*$", m.group(1), re.M))
        return None

    def _desired(self, ifname: str) -> dict[str, str]:
        """Connection properties we want, by their canonical nmcli names."""
        c = self.config
        props = {
            "connection.interface-name": ifname,
            "connection.autoconnect": "yes" if c["autoconnect"] else "no",
            "connection.autoconnect-priority": str(c["priority"]),
            "802-11-wireless.ssid": c["ssid"],
            "802-11-wireless.mode": "ap",
            "802-11-wireless.band": c["band"],
            "ipv4.method": "shared",  # NM runs DHCP+NAT for clients
            "802-11-wireless-security.key-mgmt": "wpa-psk",
            "802-11-wireless-security.proto": "rsn",      # WPA2 only: widest client support
            "802-11-wireless-security.pairwise": "ccmp",
            "802-11-wireless-security.group": "ccmp",
            "802-11-wireless-security.psk": c["password"],
        }
        # Only pin a channel if asked: nmcli rejects "0", and leaving it
        # unset lets NetworkManager pick one that suits the band.
        if c["channel"]:
            props["802-11-wireless.channel"] = str(c["channel"])
        return props

    def _current(self, name: str, keys) -> dict[str, str]:
        # -s shows the stored password (root, or the user who owns the session).
        out = self._nmcli("-s", "-t", "-f", ",".join(keys), "connection", "show", name,
                          readonly=True, check=False).stdout
        current = {}
        for line in out.splitlines():
            key, _, value = line.partition(":")
            current[key] = value
        return current

    # -- the action ------------------------------------------------------------

    def run(self, event):
        c = self.config
        if not shutil.which("nmcli"):
            raise ActionError("nmcli not found; install NetworkManager (apt install network-manager)")

        if shutil.which("nm-online"):
            # At boot NetworkManager may still be starting; wait up to 60s.
            r = self.ctx.run(["nm-online", "-s", "-q", "-t", "60"], readonly=True, check=False, timeout=70)
            if r.returncode != 0:
                self.log.warning("NetworkManager did not report 'startup complete' within 60s; trying anyway")

        ifname = self._wifi_device()
        ap = self._ap_support(ifname)
        if ap is False:
            msg = (f"{ifname} reports no AP (access point) mode support; the hotspot will "
                   "probably fail. See README 'Hotspot troubleshooting'.")
            if c["require_ap"]:
                raise ActionError(msg)
            self.log.warning(msg)
        elif ap is None:
            self.log.warning("could not tell whether %s supports AP mode (install `iw` for a "
                             "second opinion); trying anyway", ifname)
        else:
            self.log.info("%s supports AP mode", ifname)

        # A single-radio card can't be a client and a hotspot at the same time.
        for dev, state, conn in self._lines("-f", "DEVICE,STATE,CONNECTION", "device"):
            if dev == ifname and state.startswith("connected") and conn != c["con_name"]:
                self.log.warning("%s is connected to '%s'; starting the hotspot will disconnect "
                                 "it (most adapters can't do both)", ifname, conn)

        desired = self._desired(ifname)
        names = [row[0] for row in self._lines("-f", "NAME", "connection", "show")]
        changed = True
        if c["con_name"] in names:
            current = self._current(c["con_name"], desired)
            diff = [k for k, v in desired.items() if current.get(k) != v]
            if diff:
                self.log.info("updating connection '%s' (%s)", c["con_name"],
                              ", ".join(k.split(".")[-1] for k in diff))
                self._nmcli("connection", "modify", c["con_name"],
                            *[x for k in diff for x in (k, desired[k])])
            else:
                changed = False
        else:
            self.log.info("creating connection '%s' on %s", c["con_name"], ifname)
            self._nmcli("connection", "add", "type", "wifi", "con-name", c["con_name"],
                        "ifname", ifname, "ssid", c["ssid"],
                        *[x for k, v in desired.items()
                          if k not in ("connection.interface-name", "802-11-wireless.ssid")
                          for x in (k, v)])

        self._nmcli("radio", "wifi", "on")

        active = [row[0] for row in self._lines("-f", "NAME", "connection", "show", "--active")]
        if c["con_name"] in active and not changed:
            self.log.info("hotspot '%s' is already active on %s", c["ssid"], ifname)
            return

        last = None
        for attempt in range(1, 4):
            try:
                self._nmcli("connection", "up", c["con_name"], "ifname", ifname, timeout=90)
                self.log.info("hotspot '%s' is up on %s (connection '%s')", c["ssid"], ifname, c["con_name"])
                return
            except ActionError as e:
                last = e
                self.log.warning("bringing the hotspot up failed (attempt %d/3): %s", attempt, e)
                time.sleep(5 * attempt)
        raise ActionError(f"could not activate the hotspot: {last}. Check "
                          "`journalctl -u NetworkManager -b` for the driver's reason.")


def register(registry):
    registry.add_action(HotspotAction)
