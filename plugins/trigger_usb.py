"""Trigger: when a USB device is plugged in (or removed).

    trigger: {type: usb, vendor: "046d", product: "c52b"}   # a Logitech receiver
    trigger: {type: usb, name: "sandisk"}                    # any device whose name contains this
    trigger: {type: usb}                                      # any USB device

Find ids with `lsusb` ("ID 046d:c52b" = vendor 046d, product c52b). Quote
them in YAML, or numbers like 0781 may be misread.

Reads /sys/bus/usb/devices every `interval` seconds and compares: no root,
no udev rules needed. Devices present at daemon start don't fire.
"""

from pathlib import Path

from bootdeck.plugin import Field, Trigger

SYSFS = Path("/sys/bus/usb/devices")


def _read(dev: Path, name: str) -> str:
    try:
        return (dev / name).read_text().strip()
    except OSError:
        return ""


def scan() -> dict[str, dict]:
    """Current USB devices: sysfs name -> info. Interfaces (1-1:1.0) are skipped."""
    devices = {}
    for dev in SYSFS.iterdir() if SYSFS.is_dir() else []:
        vendor = _read(dev, "idVendor")
        if not vendor or ":" in dev.name:
            continue
        info = {"vendor": vendor, "product": _read(dev, "idProduct"),
                "manufacturer": _read(dev, "manufacturer"), "name": _read(dev, "product"),
                "serial": _read(dev, "serial"), "port": dev.name}
        devices[f"{dev.name}/{vendor}:{info['product']}/{info['serial']}"] = info
    return devices


def _hex_id(value) -> str:
    return str(value).lower().removeprefix("0x").zfill(4)


class UsbTrigger(Trigger):
    TYPE = "usb"
    DESCRIPTION = "When a USB device matching vendor/product/name is plugged in or removed."
    SCOPES = frozenset({"system", "user"})
    DEFAULT_SCOPE = "user"
    FIELDS = {
        "event": Field(str, default="add", choices=("add", "remove"), help="plugged in or removed"),
        "vendor": Field((str, int), help='4-digit hex vendor id from lsusb, e.g. "046d"'),
        "product": Field((str, int), help='4-digit hex product id from lsusb'),
        "name": Field(str, help="text the manufacturer or product name contains (any case)"),
        "serial": Field(str, help="exact serial number"),
        "interval": Field((int, float), default=2, help="seconds between checks"),
    }
    EXAMPLE = {"event": "add", "vendor": "046d"}

    def matches(self, info: dict) -> bool:
        c = self.config
        if c["vendor"] is not None and info["vendor"] != _hex_id(c["vendor"]):
            return False
        if c["product"] is not None and info["product"] != _hex_id(c["product"]):
            return False
        if c["serial"] is not None and info["serial"] != c["serial"]:
            return False
        if c["name"]:
            text = f"{info['manufacturer']} {info['name']}".lower()
            if c["name"].lower() not in text:
                return False
        return True

    def run(self, fire, stop):
        known = scan()
        while not stop.wait(self.config["interval"]):
            now = scan()
            if self.config["event"] == "add":
                changed = [now[k] for k in now.keys() - known.keys()]
            else:
                changed = [known[k] for k in known.keys() - now.keys()]
            for info in changed:
                if self.matches(info):
                    fire({"trigger": "usb", "event": self.config["event"], **info})
            known = now


def register(registry):
    registry.add_trigger(UsbTrigger)
