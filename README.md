# Autoboot

"When X happens, do Y" automations for an Ubuntu GNOME desktop, kept in one
YAML file. You don't have to write systemd units or cron entries yourself.

```yaml
- name: Hotspot on boot
  trigger: {type: boot}
  actions:
    - {type: nmcli_hotspot, ssid: MyHotspot, password: yourpass123}
- name: Open app at login
  trigger: {type: login}
  actions:
    - {type: launch, command: /path/to/app}
```

Built and tested on Ubuntu 24.04 (Python 3.12, GTK 4.14, libadwaita 1.5).
It only uses packages that ship with Ubuntu Desktop: `python3-yaml`,
`python3-gi`, `gir1.2-gtk-4.0`, `gir1.2-adw-1`, `network-manager` and
`libnotify-bin`.

## How it works

```
~/.config/autoboot/automations.yaml   one file, read by both daemons
        │
        ├── autoboot-system@<you>.service  root, starts at boot, before login
        │     runs automations whose scope is "system" (boot, ...)
        │
        └── autoboot.service (systemd --user)  starts and stops with your GNOME session
              runs automations whose scope is "user" (login, launch, notify, ...)

autoboot-gui   edits the file. Each daemon reloads it within 3 seconds, so
               closing the GUI never stops anything.
```

Each trigger type has a default **scope**, meaning which daemon runs it.
`boot` uses `system` and `login` uses `user`. `time`, `network` and `usb`
default to `user`, and you can add `scope: system` to the trigger to run them
in the root daemon. The validator rejects actions that can't work in a
scope. For example, `notify` or `launch` in a boot automation is an error,
because no desktop exists yet at boot.

**Privileges.** The system daemon runs as root, but it reads a file that
*you* can edit, so it is careful about what it does as root:

* Only actions marked `PRIVILEGED` keep root. Today that is only
  `nmcli_hotspot`, which passes your values to nmcli as arguments and never
  through a shell.
* Everything else, such as a `shell` action in a boot automation, runs as
  your user, with your groups and a clean environment.
* The root daemon only loads plugins from root-owned folders
  (`/opt/autoboot/plugins`, `/etc/autoboot/plugins`), never from `~/.config`.
* It refuses a config file that is a symlink, belongs to another user, or is
  world-writable.

## Install

```bash
cd autoboot
./install.sh
```

Run the script as your normal user. It calls `sudo` for the system parts.
If anything is missing, it offers to `apt install` it. It then copies the
code to `/opt/autoboot`, adds `autoboot` and `autoboot-gui` to
`/usr/local/bin`, and enables both services.

If you don't have a config yet, it creates `~/.config/autoboot/automations.yaml`
with **both examples disabled**. Installing doesn't change your network until
you choose to.

To turn the examples on, either:

1. open **Autoboot** from Activities (or run `autoboot-gui`), edit the SSID,
   password and command, and flip the switches; or
2. edit the YAML file, change `enabled: false` to `true`, and run
   `autoboot validate`.

To upgrade, run `./install.sh` again. Your config is kept.
To uninstall, run `./uninstall.sh`. Add `--purge` to also delete your config.

## The YAML file

```yaml
- name: Unique name               # required
  enabled: true                   # optional, default true
  description: free text          # optional
  on_error: continue              # or "stop": skip the remaining actions after a failure
  trigger:
    type: boot                    # see below
    scope: system                 # optional; overrides the trigger's default
  actions:                        # run in order
    - {type: notify, title: Hi}
```

`autoboot plugins` lists every type with its options. `autoboot validate`
checks the file. When something is wrong, it names the line, the automation
and the bad option:

```
error: automations.yaml:5: automation #2 'Hotspot': actions[0] (nmcli_hotspot): 'password' must be 8-63 characters (a WPA2 requirement)
```

A bad automation is skipped, and the others keep running. Unknown option
names count as errors, so typos don't fail silently.

### Triggers

| type | default scope | options |
|---|---|---|
| `boot` | system | `delay` (seconds). Fires once per boot. A daemon restart or config edit doesn't fire it again. |
| `login` | user | `delay`. Fires once per desktop login. |
| `time` (alias `cron`) | user | exactly one of `at: "08:30"`, `cron: "*/15 9-17 * * mon-fri"`, or `every: 600` (seconds) |
| `network` | user | `event: up/down/change`, plus optionally `interface: wlo1` or `connection: "Home WiFi"` |
| `usb` | user | `event: add/remove`, `vendor: "046d"`, `product: "c52b"`, `name: sandisk`, `serial` (ids from `lsusb`) |

Put quotes around times and USB ids. Unquoted, YAML can read `8:30` as the
number 510 and `0755` as an octal number.

### Actions

| type | scopes | options |
|---|---|---|
| `nmcli_hotspot` | system, user | `ssid`, `password` (8 to 63 characters), `ifname`, `con_name` (default `autoboot-hotspot`), `band: bg/a`, `channel`, `autoconnect` (default true), `priority` (default 10), `require_ap` |
| `launch` | user | `command: "prog --flag"` or `desktop: org.gnome.TextEditor`, plus `cwd` |
| `notify` | user | `title`, `body`, `icon`, `urgency`, `timeout`. Inside `title` and `body`, `{automation}`, `{trigger}` and event values such as `{name}` (usb) or `{state}` (network) are filled in. |
| `shell` | system, user | `command`, `timeout` (default 300), `cwd`, `env`, `ignore_exit_code`. Trigger details are passed as `$AUTOBOOT_*` environment variables. |

To pick an app in the GUI editor, type after `desktop:` in the actions
box. A dropdown under the cursor lists matching installed apps; search
covers the name, keywords, description and command. Use ↑/↓ to move, Enter
or Tab (or a click) to insert the app id, and Esc to close the list. It works
in both `desktop: fire` and `{type: launch, desktop: fire}` styles.
**Add action → launch** adds an empty `desktop:` line and opens the list
straight away. From a terminal, `autoboot apps text editor` gives the same
ids. An id that isn't installed is reported as a clear error when the
automation runs.

`launch` starts the app with `systemd-run --user` as its own unit, the same
way GNOME starts apps. The app keeps running if the daemon restarts, and its
output goes to `journalctl --user -u autoboot-<app>-<id>`.

Event values are never pasted into `shell` command text. A USB stick can set
its own name, so pasting that name into a command would let a malicious
device run code. Use `$AUTOBOOT_NAME` and the other variables instead.

## Commands

```
autoboot validate                    check the config
autoboot list                        list automations, their state and scope
autoboot plugins                     list trigger and action types with their options
autoboot apps [words] [--all]        search installed applications for a launch action's `desktop:` id
autoboot run "Name" [--dry-run]      run one automation's actions now, ignoring its trigger
autoboot status                      show whether the two services are active
autoboot -v daemon --scope user --dry-run   run a daemon in the foreground and only log what it would do
```

`--config FILE` points any command at another file. `--dry-run` still runs
read-only checks (for example "does the adapter support AP mode?") but only
logs the commands that would change anything.

## Writing a plugin

A plugin is one `.py` file. Its location depends on who should load it:

* `~/.config/autoboot/plugins/` is loaded by your user daemon, the GUI and the CLI.
* `/etc/autoboot/plugins/` (root-owned, `sudo cp`) is also loaded by the
  system daemon. That daemon ignores files that aren't owned by root or that
  other users can write to.

Restart the service to load a new plugin. Plugins are loaded at startup;
config edits are picked up without a restart. For example:
`systemctl --user restart autoboot`, or
`sudo systemctl restart autoboot-system@$USER`.

```python
# ~/.config/autoboot/plugins/action_say.py
from autoboot.plugin import Action, ActionError, Field

class Say(Action):
    TYPE = "say"                                  # the `type:` in YAML
    DESCRIPTION = "Speak a sentence out loud."
    SCOPES = frozenset({"user"})                  # which daemons may run it
    FIELDS = {                                    # validated before run() is called
        "text": Field(str, required=True, help="what to say"),
        "rate": Field(int, default=175),
    }
    EXAMPLE = {"text": "Good morning"}            # template in the GUI's "Add action" menu

    @classmethod
    def check(cls, config):                       # optional extra validation
        return [] if config["rate"] > 0 else ["'rate' must be positive"]

    def run(self, event):                         # self.config has the defaults filled in
        self.ctx.run(["espeak", "-s", str(self.config["rate"]), self.config["text"]])

def register(registry):
    registry.add_action(Say)
```

A trigger works the same way: subclass `Trigger`, set `DEFAULT_SCOPE`, and
implement `run(self, fire, stop)`. That method blocks, calls
`fire({"key": "value"})` each time the condition happens, and returns when
`stop` (a `threading.Event`) is set. Wait with `stop.wait(seconds)` rather
than `time.sleep()`. If it raises an exception, the daemon logs it and
restarts the trigger after 30 seconds. See `plugins/trigger_usb.py` for a
short example.

Useful things you can use inside a plugin:

* `self.ctx.run(argv, privileged=False, readonly=False, check=True, timeout=60, env=None, redact=())`
  runs a command and returns a `CompletedProcess` with text output. It logs
  the command, honours `--dry-run`, applies a timeout, raises `ActionError`
  on a non-zero exit, and drops root unless you pass `privileged=True`, which
  also requires `PRIVILEGED = True` on the class.
* `self.ctx.scope`, `self.ctx.user`, `self.ctx.home`, `self.ctx.dry_run`.
* `self.log` is a logger whose output goes to the journal.
* Raise `ActionError("clear message")` for expected failures. The daemon logs
  the message without a traceback and carries on.

## Run status in the GUI

Each automation row has a badge showing whether it has run:
**Ran 12:41** (green), **Failed 12:41** (red), **Running…**,
**Not run this boot** (it last ran before the current boot), or **Never run**.
Hover over the badge for the trigger, how long it took, and the first error.
The badges refresh every 2 seconds.

The daemons record this history in two files, both of which survive reboots:

* `/var/lib/autoboot/<you>/status.json` is written by the system daemon.
  It's owned by root and readable by your group only.
* `~/.local/state/autoboot/status.json` is written by the user daemon and by
  `autoboot run`.

`--dry-run` runs aren't recorded.

## Startup items outside Autoboot

The GUI's **Elsewhere on this system** tab lists apps and commands that other
tools start automatically. For each one it shows whether it ran, and gives
you controls for it.

| Kind | Sources | Has it run? | Switch (on/off) | ▶ Run now |
|---|---|---|---|---|
| Apps that start at login | `~/.config/autostart`, `/etc/xdg/autostart` | running now, from GNOME's `app-gnome-*` scopes | sets `X-GNOME-Autostart-enabled` (same as GNOME Tweaks); for a package's entry, adds an override in `~/.config/autostart` | launches the `.desktop` file |
| Scheduled commands | `crontab -l`, `/etc/crontab`, `/etc/cron.d/*` | last run this boot, from cron's journal lines (cron doesn't log exit codes) | your crontab only: comments the line out with `#autoboot-off#`. System cron files are read-only here. | runs the command |
| systemd timers | `systemctl [--user] list-timers` | last trigger, plus the result of its job | `enable --now` / `disable --now` | starts its job |
| systemd services | enabled system and user services | running since / finished / failed, from systemd | `enable` / `disable` (start at boot) | `start`; ■ stops a running service |

* **Badges:** green for **Running since…** or **Ran…**, red for **Failed…**,
  grey for **Stopped 21:04** (a service that runs continuously, such as Ollama, and
  isn't running now), **Not running** (an app), or **Not run this boot** (a
  job that runs once and finishes, and hasn't run yet). Hover over a badge for
  the exact time and details. Each section heading also says how many of its
  items ran since boot.
* **Asking first:** switching off anything that came from a package (Ubuntu,
  GNOME or an app) asks for confirmation. Parts of the GNOME session itself
  can't be switched off here.
* **Password:** system-wide services and timers go through polkit, so GNOME
  asks for your password.
* **Switched-off items stay listed**, so you can switch them back on.
* **Undoing:** your crontab and the original `/etc` files are never edited
  except as described above. Switching an item back on reverses the change.

Each section shows what you or an installer script added first, then an
expandable list of the items that came from installed packages. An item
counts as packaged if dpkg owns its file or snap manages it. The ⚠ icon marks
broken entries, such as an autostart link to an uninstalled app.

The **All / User / System** buttons at the top filter the list. **User**
shows items for your account, which start with your session. **System**
shows system-wide items, which start at boot for every user. Filtering
doesn't rescan, so it's instant.

From a terminal: `autoboot external` (add `--all` to include packaged items)
shows the same list with each item's run state.

## Logs

```bash
journalctl -u autoboot-system@$USER -b      # boot jobs (system daemon)
journalctl --user -u autoboot -b            # login jobs (user daemon)
journalctl --user -u autoboot -p warning    # only warnings and errors
```

The GUI's menu has a **Show logs** entry that displays both logs. The
daemons write with syslog priorities, so `-p err` filters correctly.

## Troubleshooting

### Hotspot and AP mode

**Check whether your adapter can be an access point:**

```bash
nmcli -f WIFI-PROPERTIES.AP device show wlo1     # want: yes
sudo apt install iw && iw list | sed -n '/Supported interface modes/,/^\s*[A-Z]/p'   # want "* AP"
```

If the answer is `no`, the driver can't host a hotspot. The action logs a
warning and tries anyway, because some drivers misreport. Set
`require_ap: true` to make it fail instead. Your options are a USB Wi-Fi
adapter with AP support (chipsets with in-kernel drivers, such as many
MediaTek mt76 ones, work well) or a newer driver or firmware.

**"Starting the hotspot will disconnect it".** Most laptop cards have one
radio. They can either join your Wi-Fi or host a hotspot, but not both. The
hotspot shares your *other* connection, usually Ethernet, through NAT
(`ipv4.method shared`). If Wi-Fi is your only uplink, clients get a hotspot
with no internet. A few cards can do both. Check `iw list` under "valid
interface combinations" for `#{ managed } <= 1, #{ AP } <= 1`.

**The hotspot comes up at boot, but my normal Wi-Fi doesn't anymore.** That
is expected: both compete for the same radio, and the hotspot has the higher
`priority` (10, versus the default of 0). Lower `priority`, or set
`autoconnect: false` so only the boot action starts it.

**It doesn't start at boot.** Check `journalctl -u autoboot-system@$USER -b`.
For the driver's own reason, check `journalctl -u NetworkManager -b | grep -i -e ap -e hostapd -e wlo1`.
Common causes:

* Wi-Fi is blocked. Run `rfkill list`, then `rfkill unblock wifi`.
* The regulatory domain isn't set, which blocks AP mode on some channels.
  `iw reg get`, then `sudo iw reg set IN` (use your country code).
* 5 GHz (`band: a`) isn't allowed for AP use in your country, or by your card.
  Go back to `band: bg`.
* A phone can't connect. The action uses WPA2-only (RSN/CCMP), which almost
  every device supports. Delete the connection and let autoboot recreate it:
  `nmcli connection delete autoboot-hotspot`.

**Test it without rebooting:** `autoboot run "Hotspot on boot" --dry-run`
shows what would happen. Without `--dry-run` it really starts the hotspot.
When you run it as yourself (not root), NetworkManager may ask for your
password through polkit.

**Turn it off:** `nmcli connection down autoboot-hotspot`. To stop it
returning at boot, disable the automation *and* run
`nmcli connection modify autoboot-hotspot connection.autoconnect no` (or
delete the connection). NetworkManager owns the connection once it exists.

**Your password is stored in plain text** in `automations.yaml` (mode 600)
and in NetworkManager's `/etc/NetworkManager/system-connections/` (root
only). While nmcli is running, it also appears briefly in its command line.

### Other problems

* **Login app doesn't start.** Check
  `systemctl --user status autoboot` and `journalctl --user -u autoboot -b`.
  The user service starts with `graphical-session.target`, which GNOME on
  Ubuntu reaches at every login. If the app needs the panel or network to be
  ready, add `delay: 5` to the trigger. Look at the app's own output with
  `journalctl --user -u 'autoboot-<app>-*'`.
* **The log says the app started, but it isn't running.** Since v0.1.1 the
  launch unit stays alive as long as any of its processes run (the systemd
  setting `ExitType=cgroup`). Before that, apps started through `desktop:`
  were killed as soon as `gtk-launch` exited. The action also checks again
  after 2 seconds (`check_after`). An app that crashes at startup, for
  example with "cannot open display", is logged as an error together with
  its last output lines.
* **Do login jobs run again when the service restarts?** No. Restarting
  `autoboot.service` (by hand, by `install.sh`, or after a crash) while you
  stay logged in doesn't relaunch your apps. The "already ran" markers are
  only cleared when your desktop session ends. To force a re-run, use
  `autoboot run "<name>"`.
* **I edited the file and nothing happened.** Run `autoboot validate`. An
  automation with an error is skipped, and the reason is in the journal.
* **The GUI lost my comments.** It rewrites the file with PyYAML, which
  drops comments. Keep your notes in `description:` instead.
* **Want to start an app at login without the daemon?** GNOME's own
  mechanism is a `.desktop` file in `~/.config/autostart/` (the
  "Startup Applications" tool does this). Autoboot's `login` trigger exists so
  login jobs can also run shell steps, delays and notifications, and are
  managed in the same place as everything else.

## Project layout

```
autoboot/            core package
  plugin.py          plugin interface: Trigger, Action, Field, Registry, loader
  config.py          YAML load / validate / atomic save
  context.py         Context handed to plugins: run(), privilege drop, once-markers
  engine.py          daemon: trigger threads, action pool, hot reload
  cli.py             `autoboot` command
  gui.py             GTK4 / libadwaita editor
  logsetup.py        journal-friendly logging
plugins/             one file per trigger / action
bin/                 autoboot, autoboot-gui entry points
systemd/             autoboot-system@.service, autoboot.service
data/                autoboot.desktop
examples/            starter automations.yaml
tests/               python3 -m unittest discover -s tests
install.sh uninstall.sh README.md TESTPLAN.md
```
