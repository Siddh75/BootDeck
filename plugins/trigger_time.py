"""Trigger: on a schedule. Use one of `at`, `cron` or `every`.

    trigger: {type: time, at: "08:30"}            # every day at 08:30
    trigger: {type: time, cron: "*/15 9-17 * * mon-fri"}
    trigger: {type: time, every: 600}             # every 10 minutes

`cron` is the usual 5 fields: minute hour day-of-month month day-of-week,
with *, lists (1,5), ranges (1-5), steps (*/10, 0-30/5) and names (mon, jan).
Like cron, if both day fields are restricted, a day matching either counts.
Registered as both `time` and `cron`.
"""

from __future__ import annotations

import datetime as dt
import re

from bootdeck.plugin import Field, Trigger

_NAMES = {
    3: {n: i for i, n in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)},
    4: {n: i for i, n in enumerate("sun mon tue wed thu fri sat".split())},
}
_RANGES = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]  # dow 7 = Sunday too


def parse_cron(expr: str) -> list[set[int]]:
    """'m h dom mon dow' -> five sets of allowed values. Raises ValueError."""
    parts = expr.split()
    if len(parts) != 5:
        raise ValueError(f"cron needs 5 fields (minute hour day month weekday), got {len(parts)}")
    fields = []
    for idx, (part, (lo, hi)) in enumerate(zip(parts, _RANGES)):
        names = _NAMES.get(idx, {})
        values = set()
        for item in part.lower().split(","):
            m = re.fullmatch(r"(\*|[a-z0-9]+(?:-[a-z0-9]+)?)(?:/(\d+))?", item)
            if not m:
                raise ValueError(f"bad cron field {item!r}")
            rng, step = m.group(1), int(m.group(2) or 1)
            if step < 1:
                raise ValueError(f"bad step in {item!r}")

            def num(s):
                v = names.get(s, s)
                if not str(v).isdigit():
                    raise ValueError(f"bad value {s!r} in {item!r}")
                v = int(v)
                if not lo <= v <= hi:
                    raise ValueError(f"{v} out of range {lo}-{hi} in {item!r}")
                return v

            if rng == "*":
                start, end = lo, hi
            elif "-" in rng:
                start, end = map(num, rng.split("-"))
            else:
                start = end = num(rng)
                if m.group(2):  # "5/10" means from 5 to the max, every 10
                    end = hi
            values.update(range(start, end + 1, step))
        if idx == 4 and 7 in values:
            values.discard(7)
            values.add(0)
        fields.append(values)
    fields.append(parts)  # keep the raw text to know which day fields are restricted
    return fields


def cron_matches(fields, when: dt.datetime) -> bool:
    minute, hour, dom, month, dow, raw = fields
    if when.minute not in minute or when.hour not in hour or when.month not in month:
        return False
    dom_ok = when.day in dom
    dow_ok = (when.isoweekday() % 7) in dow  # Python: Mon=1..Sun=7 -> cron: Sun=0
    if raw[2] != "*" and raw[4] != "*":
        return dom_ok or dow_ok
    return dom_ok and dow_ok


class TimeTrigger(Trigger):
    TYPE = "time"
    DESCRIPTION = "On a schedule: daily `at` HH:MM, a `cron` expression, or `every` N seconds."
    SCOPES = frozenset({"system", "user"})
    DEFAULT_SCOPE = "user"
    FIELDS = {
        "at": Field(str, help='daily time "HH:MM" (24h; keep the quotes in YAML)'),
        "cron": Field(str, help='cron expression, e.g. "0 9 * * mon-fri"'),
        "every": Field((int, float), help="interval in seconds (first run after one interval)"),
    }
    EXAMPLE = {"at": "08:30"}

    @classmethod
    def check(cls, config):
        given = [k for k in ("at", "cron", "every") if config.get(k) is not None]
        if len(given) != 1:
            return ["give exactly one of 'at', 'cron' or 'every'"]
        try:
            cls._fields_for(config)
        except ValueError as e:
            return [str(e)]
        if config.get("every") is not None and config["every"] < 1:
            return ["'every' must be at least 1 second"]
        return []

    @staticmethod
    def _fields_for(config):
        if config.get("at") is not None:
            m = re.fullmatch(r"(\d{1,2}):(\d{2})", config["at"].strip())
            if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
                raise ValueError(f"'at' must be HH:MM, got {config['at']!r}")
            return parse_cron(f"{int(m.group(2))} {int(m.group(1))} * * *")
        if config.get("cron") is not None:
            return parse_cron(config["cron"])
        return None

    def run(self, fire, stop):
        every = self.config["every"]
        if every:
            while not stop.wait(every):
                fire({"trigger": "time"})
            return
        fields = self._fields_for(self.config)
        while True:
            now = dt.datetime.now()
            nxt = (now + dt.timedelta(minutes=1)).replace(second=0, microsecond=0)
            # Wait until the next minute starts (re-checks each minute, so
            # suspend/resume and clock changes are handled naturally).
            if stop.wait((nxt - now).total_seconds()):
                return
            if cron_matches(fields, nxt):
                fire({"trigger": "time", "time": nxt.strftime("%H:%M")})


def register(registry):
    registry.add_trigger(TimeTrigger)
    registry.add_trigger(TimeTrigger, "cron")
