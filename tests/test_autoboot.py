"""Unit tests. Run from the project folder:  python3 -m unittest discover -s tests -v"""

import datetime as dt
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from autoboot import config  # noqa: E402
from autoboot.context import Context  # noqa: E402
from autoboot.engine import Engine  # noqa: E402
from autoboot.plugin import load_plugins  # noqa: E402

REGISTRY = load_plugins([ROOT / "plugins"])
sys.path.insert(0, str(ROOT / "plugins"))
import trigger_time  # noqa: E402


def check(text):
    data, lines = config.parse(text, "t.yaml")
    return config.validate(data, REGISTRY, lines, "t.yaml")


class ValidationTests(unittest.TestCase):
    def test_example_config_is_valid(self):
        result = check((ROOT / "examples/automations.yaml").read_text())
        self.assertEqual(result.errors, [])
        scopes = {a.name: a.scope for a in result.automations}
        self.assertEqual(scopes, {"Hotspot on boot": "system", "Open app at login": "user"})

    def test_task_example_is_valid(self):
        result = check("""
- name: Hotspot on boot
  trigger: {type: boot}
  actions:
    - {type: nmcli_hotspot, ssid: MyHotspot, password: yourpass123}
- name: Open app at login
  trigger: {type: login}
  actions:
    - {type: launch, command: /path/to/app}
""")
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.automations), 2)

    def test_errors_are_specific_and_good_ones_survive(self):
        result = check("""
- name: ok
  trigger: {type: login}
  actions: [{type: notify, title: hi}]
- name: bad
  trigger: {type: boot}
  actions:
    - {type: nmcli_hotspot, ssid: x, password: short, colour: red}
    - {type: notify, title: hi}
    - {type: nope}
""")
        self.assertEqual([a.name for a in result.automations], ["ok"])
        text = "\n".join(result.errors)
        self.assertIn("t.yaml:5: automation #2 'bad'", text)
        self.assertIn("unknown option 'colour'", text)
        self.assertIn("unknown action type 'nope'", text)
        self.assertIn("can't run in the system daemon", text)  # notify at boot

    def test_password_rules(self):
        r = check("- {name: a, trigger: {type: boot}, actions: [{type: nmcli_hotspot, ssid: s, password: '1234567'}]}")
        self.assertIn("8-63", r.errors[0])

    def test_yaml_syntax_error_has_line(self):
        with self.assertRaises(config.ConfigError) as cm:
            check("- name: a\n  trigger: {type: boot\n")
        self.assertIn("t.yaml:", str(cm.exception))

    def test_unquoted_time_is_explained(self):
        r = check("- {name: a, trigger: {type: time, at: 8:30}, actions: [{type: notify, title: x}]}")
        self.assertIn("'at' must be str", r.errors[0])

    def test_duplicate_names(self):
        r = check("- {name: a, trigger: {type: login}, actions: [{type: notify, title: x}]}\n" * 2)
        self.assertIn("duplicate name", r.errors[0])

    def test_scope_override(self):
        r = check("- {name: a, trigger: {type: login, scope: system}, actions: [{type: shell, command: 'true'}]}")
        self.assertIn("can't run in the system daemon", r.errors[0])
        r = check("- {name: a, trigger: {type: time, every: 60, scope: system}, actions: [{type: shell, command: 'true'}]}")
        self.assertEqual(r.errors, [])
        self.assertEqual(r.automations[0].scope, "system")


class HotspotTests(unittest.TestCase):
    def _props(self, **extra):
        cls = REGISTRY.actions["nmcli_hotspot"]
        action = cls({"ssid": "s", "password": "12345678", **extra}, Context("user"))
        return action._desired("wlo1")

    def test_channel_only_when_set(self):
        # nmcli rejects channel "0", so it must be left out unless configured.
        self.assertNotIn("802-11-wireless.channel", self._props())
        self.assertEqual(self._props(channel=6)["802-11-wireless.channel"], "6")


class CronTests(unittest.TestCase):
    def test_parse_and_match(self):
        f = trigger_time.parse_cron("*/15 9-17 * * mon-fri")
        self.assertTrue(trigger_time.cron_matches(f, dt.datetime(2026, 12, 15, 9, 30)))   # Tuesday
        self.assertFalse(trigger_time.cron_matches(f, dt.datetime(2026, 12, 15, 9, 31)))
        self.assertFalse(trigger_time.cron_matches(f, dt.datetime(2026, 12, 19, 9, 30)))  # Saturday

    def test_sunday_is_0_and_7(self):
        for expr in ("0 0 * * 0", "0 0 * * 7", "0 0 * * sun"):
            self.assertTrue(trigger_time.cron_matches(trigger_time.parse_cron(expr),
                                                      dt.datetime(2026, 12, 20, 0, 0)))

    def test_dom_or_dow(self):
        f = trigger_time.parse_cron("0 0 1 * mon")  # the 1st OR any Monday, like cron
        self.assertTrue(trigger_time.cron_matches(f, dt.datetime(2026, 12, 14)))  # Monday
        self.assertTrue(trigger_time.cron_matches(f, dt.datetime(2026, 12, 1)))
        self.assertFalse(trigger_time.cron_matches(f, dt.datetime(2026, 12, 15)))

    def test_bad(self):
        for expr in ("* * *", "61 * * * *", "* * * * funday", "*/0 * * * *"):
            with self.assertRaises(ValueError):
                trigger_time.parse_cron(expr)


class EngineTests(unittest.TestCase):
    def test_daemon_runs_reloads_and_survives_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["XDG_RUNTIME_DIR"] = tmp
            os.environ["XDG_STATE_HOME"] = tmp  # keep test runs out of your real history
            out = Path(tmp) / "out.log"
            cfg = Path(tmp) / "automations.yaml"
            cfg.write_text(f"""
- name: tick
  trigger: {{type: time, every: 1}}
  on_error: continue
  actions:
    - {{type: shell, command: "exit 3"}}
    - {{type: shell, command: 'echo "$AUTOBOOT_AUTOMATION" >> {out}'}}
- name: once
  trigger: {{type: login}}
  actions:
    - {{type: shell, command: 'echo login >> {out}'}}
""")
            engine = Engine(Context("user"), REGISTRY, cfg, poll_seconds=0.2)
            engine.load()  # what serve() does, minus signal handling
            engine.ctx.startup = False
            time.sleep(2.6)
            lines = out.read_text().splitlines()
            self.assertIn("login", lines)
            self.assertGreaterEqual(lines.count("tick"), 2)  # kept going after "exit 3"

            # A reload must not fire login again.
            engine.load()
            time.sleep(0.5)
            engine.stop_all()
            self.assertEqual(out.read_text().splitlines().count("login"), 1)


if __name__ == "__main__":
    unittest.main()


class ServiceStatusTests(unittest.TestCase):
    """How systemd's properties map to the badge state on the Elsewhere tab."""

    def run_of(self, **p):
        from autoboot.external import _service_run
        base = {"ActiveState": "inactive", "SubState": "dead", "Result": "success",
                "ExecMainStatus": "0", "ExecMainCode": "0", "Type": "simple"}
        return _service_run({**base, **p})["state"]

    def test_running_daemon(self):
        self.assertEqual(self.run_of(ActiveState="active", SubState="running"), "running")

    def test_stopped_daemon_even_after_systemd_forgot_it(self):
        self.assertEqual(self.run_of(), "stopped")                               # unloaded: no timestamps
        self.assertEqual(self.run_of(ExecMainExitTimestamp="@1797000000",
                                     ExecMainCode="2"), "stopped")              # killed by `systemctl stop`

    def test_daemon_that_finished_on_its_own(self):
        self.assertEqual(self.run_of(ExecMainExitTimestamp="@1797000000", ExecMainCode="1"), "ok")

    def test_oneshot(self):
        self.assertEqual(self.run_of(Type="oneshot"), "never")
        self.assertEqual(self.run_of(Type="oneshot", ActiveState="active", SubState="exited",
                                     ActiveEnterTimestamp="@1797000000"), "ok")

    def test_failed_and_skipped(self):
        self.assertEqual(self.run_of(ActiveState="failed", Result="exit-code", ExecMainStatus="1"), "error")
        self.assertEqual(self.run_of(Type="notify", Result="exec-condition"), "never")
