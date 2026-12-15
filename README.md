<div align="center">

# BootDeck

**"When X happens, do Y" automations for the Ubuntu GNOME desktop.**

Start a Wi-Fi hotspot before anyone logs in, open your apps at login, run a backup
when a USB drive is plugged in, and see everything else that starts on your machine,
all from one YAML file and a small GTK app.

![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB)
![GTK 4 + libadwaita](https://img.shields.io/badge/GTK-4%20%2B%20libadwaita-4A86CF)
![Ubuntu 24.04](https://img.shields.io/badge/Ubuntu-24.04-E95420)
![systemd](https://img.shields.io/badge/runs%20on-systemd-555)
![version 0.1.1](https://img.shields.io/badge/version-0.1.1-2EA44F)

<img src="docs/screenshots/automations.png" alt="BootDeck's automation list, showing each automation's trigger, actions and whether it ran" width="820">

</div>

## Contents

- [Features](#features)
- [Quick start](#quick-start)
- [Recipes](#recipes)
- [The app](#the-app)
- [How it works](#how-it-works)
- [Reference](#the-yaml-file): [YAML file](#the-yaml-file) · [Commands](#commands) · [Startup items elsewhere](#startup-items-outside-bootdeck) · [Writing a plugin](#writing-a-plugin) · [Logs](#logs)
- [Troubleshooting](#troubleshooting)
- [Upgrading from Autoboot](#upgrading-from-autoboot)
- [Project layout and tests](#project-layout)

## Features

| | |
|---|---|
| **Triggers** | boot (before login), login, a time or cron schedule, network up or down, USB plugged in or removed |
| **Actions** | Wi-Fi hotspot via NetworkManager, launch an app, desktop notification, shell command |
| **Keeps running without the window** | Two systemd services do the work: one as root at boot, one in your session at login. Closing the GUI stops nothing. |
| **Shows what happened** | Every automation shows **Ran 08:02**, **Failed 12:41** or **Running…**, and hovering shows the error. |
| **Sees the rest of your system** | A second tab lists what GNOME autostart, cron and systemd start, whether each one ran, and lets you switch it on or off. |
| **Safe by default** | A bad entry is skipped with a clear error naming the line; one failing action never takes the daemon down; root keeps only what it needs. |
| **Extensible** | Each trigger and action is one small Python file. Drop in your own. |

It uses only packages that ship with Ubuntu Desktop: `python3-yaml`, `python3-gi`,
`gir1.2-gtk-4.0`, `gir1.2-adw-1`, `network-manager` and `libnotify-bin`. It was built
and tested on Ubuntu 24.04 (Python 3.12, GTK 4.14, libadwaita 1.5, systemd 255).

## Quick start

```bash
cd ~/Projects/bootdeck
./install.sh
```

Run it as your normal user; it calls `sudo` for the system parts. It offers to
`apt install` anything missing, copies the code to `/opt/bootdeck`, puts
`bootdeck` and `bootdeck-gui` in `/usr/local/bin`, and starts both services.

On a first install it creates `~/.config/bootdeck/automations.yaml` with **two
example automations, both switched off**, so installing changes nothing on your
machine. Then:

1. Open **BootDeck** from Activities (or run `bootdeck-gui`).
2. Click ✎ on an example, set your hotspot name and password or pick an app, and save.
3. Flip its switch on. The daemons pick up the change within 3 seconds.
4. Press ▶ to try it now instead of waiting for the next boot or login.

Prefer a text editor? Edit `~/.config/bootdeck/automations.yaml`, then run
`bootdeck validate`.

To upgrade, run `./install.sh` again; your config and history are kept.
To remove BootDeck, run `./uninstall.sh` (add `--purge` to delete your config too).

## Recipes

Copy any of these into `~/.config/bootdeck/automations.yaml`.

**Wi-Fi hotspot at boot, before anyone logs in**

```yaml
- name: Hotspot on boot
  trigger: {type: boot}
  actions:
    - {type: nmcli_hotspot, ssid: MyHotspot, password: change-me-123}
```

It shares your other connection (usually Ethernet). Check first that your Wi-Fi
card can host one: see [Hotspot and AP mode](#hotspot-and-ap-mode).

**Open apps when you log in**

```yaml
- name: Open my apps at login
  trigger: {type: login, delay: 10}        # give the panel and network a moment
  actions:
    - {type: launch, desktop: io.github.input_leap.InputLeap}
    - {type: launch, command: "firefox --new-window https://calendar.google.com"}
```

`desktop:` takes an app id. Type after `desktop:` in the app's editor to search
your installed apps, or run `bootdeck apps <words>`.

**Back up when a particular USB drive is plugged in**

```yaml
- name: Back up to the USB drive
  trigger: {type: usb, event: add, vendor: "0781"}     # ids from `lsusb`
  on_error: stop
  actions:
    - {type: notify, title: Backup started, body: "{manufacturer} {name}"}
    - {type: shell, command: 'rsync -a ~/Documents/ "/media/$USER/BACKUP/"', timeout: 3600}
    - {type: notify, title: Backup finished}
```

**Weekday reminder**

```yaml
- name: Stand-up reminder
  trigger: {type: time, cron: "45 9 * * mon-fri"}
  actions:
    - {type: notify, title: Stand-up in 15 minutes}
```

**Warn when the network goes down**

```yaml
- name: Alert when the network drops
  trigger: {type: network, event: down}
  actions:
    - {type: notify, title: "Network down", icon: network-offline, urgency: critical}
```

**Run a script at boot, before login**

```yaml
- name: Log when the PC came up
  trigger: {type: boot, delay: 20}
  actions:
    - {type: shell, command: 'echo "booted $(date)" >> ~/boot-times.log'}
```

Boot automations run in the root daemon, but `shell` actions there drop to your
user. Only the hotspot action keeps root (see [How it works](#how-it-works)).

## The app

**Automations tab.** Lists every automation as *trigger → actions*, with the
daemon that runs it and a badge saying whether it ran. Each row has ▶ (run now),
✎ (edit), 🗑 (delete) and an on/off switch. **+** in the header adds a new one.
The badges refresh every 2 seconds, and hovering over one shows the trigger, how
long the run took and the first error.

**Editor.** Name, on/off, the trigger type, and its options and actions as YAML.
**Add action** inserts a template for any action type. After `desktop:`, a
dropdown searches your installed apps by name, keyword, description or command:
↑/↓ to move, Enter or Tab to insert, Esc to close.

<p align="center"><img src="docs/screenshots/editor.png" alt="The automation editor, with the app search dropdown open under a launch action" width="560"></p>

**Elsewhere on this system tab.** Everything else that starts automatically:
GNOME autostart apps, cron jobs, systemd timers and services. Each shows whether
it ran or is running since boot, and has its own controls. The **All / User /
System** buttons filter the list. See
[Startup items outside BootDeck](#startup-items-outside-bootdeck) for details.

<p align="center"><img src="docs/screenshots/elsewhere.png" alt="The Elsewhere tab, listing autostart apps, cron jobs, timers and services with their run state" width="760"></p>

The menu (☰) also has **Show logs**, which displays both daemons' journals.

## How it works

```
~/.config/bootdeck/automations.yaml   one file, read by both daemons
        │
        ├── bootdeck-system@<you>.service  root, starts at boot, before login
        │     runs automations whose scope is "system" (boot, ...)
        │
        └── bootdeck.service (systemd --user)  starts and stops with your GNOME session
              runs automations whose scope is "user" (login, launch, notify, ...)

bootdeck-gui   edits the file. Each daemon reloads it within 3 seconds, so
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
  (`/opt/bootdeck/plugins`, `/etc/bootdeck/plugins`), never from `~/.config`.
* It refuses a config file that is a symlink, belongs to another user, or is
  world-writable.

### Run history

Each automation row has a badge showing whether it has run:
**Ran 12:41** (green), **Failed 12:41** (red), **Running…**,
**Not run this boot** (it last ran before the current boot), or **Never run**.
Hover over the badge for the trigger, how long it took, and the first error.
The badges refresh every 2 seconds.

The daemons record this history in two files, both of which survive reboots:

* `/var/lib/bootdeck/<you>/status.json` is written by the system daemon.
  It's owned by root and readable by your group only.
* `~/.local/state/bootdeck/status.json` is written by the user daemon and by
  `bootdeck run`.

`--dry-run` runs aren't recorded.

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

`bootdeck plugins` lists every type with its options. `bootdeck validate`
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
| `nmcli_hotspot` | system, user | `ssid`, `password` (8 to 63 characters), `ifname`, `con_name` (default `bootdeck-hotspot`), `band: bg/a`, `channel`, `autoconnect` (default true), `priority` (default 10), `require_ap` |
| `launch` | user | `command: "prog --flag"` or `desktop: org.gnome.TextEditor`, plus `cwd` |
| `notify` | user | `title`, `body`, `icon`, `urgency`, `timeout`. Inside `title` and `body`, `{automation}`, `{trigger}` and event values such as `{name}` (usb) or `{state}` (network) are filled in. |
| `shell` | system, user | `command`, `timeout` (default 300), `cwd`, `env`, `ignore_exit_code`. Trigger details are passed as `$BOOTDECK_*` environment variables. |

To pick an app in the GUI editor, type after `desktop:` in the actions
box. A dropdown under the cursor lists matching installed apps; search
covers the name, keywords, description and command. Use ↑/↓ to move, Enter
or Tab (or a click) to insert the app id, and Esc to close the list. It works
in both `desktop: fire` and `{type: launch, desktop: fire}` styles.
**Add action → launch** adds an empty `desktop:` line and opens the list
straight away. From a terminal, `bootdeck apps text editor` gives the same
ids. An id that isn't installed is reported as a clear error when the
automation runs.

`launch` starts the app with `systemd-run --user` as its own unit, the same
way GNOME starts apps. The app keeps running if the daemon restarts, and its
output goes to `journalctl --user -u bootdeck-<app>-<id>`.

Event values are never pasted into `shell` command text. A USB stick can set
its own name, so pasting that name into a command would let a malicious
device run code. Use `$BOOTDECK_NAME` and the other variables instead.

## Commands

```
bootdeck validate                    check the config
bootdeck list                        list automations, their state and scope
bootdeck plugins                     list trigger and action types with their options
bootdeck apps [words] [--all]        search installed applications for a launch action's `desktop:` id
bootdeck run "Name" [--dry-run]      run one automation's actions now, ignoring its trigger
bootdeck status                      show whether the two services are active
bootdeck -v daemon --scope user --dry-run   run a daemon in the foreground and only log what it would do
```

`--config FILE` points any command at another file. `--dry-run` still runs
read-only checks (for example "does the adapter support AP mode?") but only
logs the commands that would change anything.

## Startup items outside BootDeck

The GUI's **Elsewhere on this system** tab lists apps and commands that other
tools start automatically. For each one it shows whether it ran, and gives
you controls for it.

| Kind | Sources | Has it run? | Switch (on/off) | ▶ Run now |
|---|---|---|---|---|
| Apps that start at login | `~/.config/autostart`, `/etc/xdg/autostart` | running now, from GNOME's `app-gnome-*` scopes | sets `X-GNOME-Autostart-enabled` (same as GNOME Tweaks); for a package's entry, adds an override in `~/.config/autostart` | launches the `.desktop` file |
| Scheduled commands | `crontab -l`, `/etc/crontab`, `/etc/cron.d/*` | last run this boot, from cron's journal lines (cron doesn't log exit codes) | your crontab only: comments the line out with `#bootdeck-off#`. System cron files are read-only here. | runs the command |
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

From a terminal: `bootdeck external` (add `--all` to include packaged items)
shows the same list with each item's run state.

## Writing a plugin

A plugin is one `.py` file. Its location depends on who should load it:

* `~/.config/bootdeck/plugins/` is loaded by your user daemon, the GUI and the CLI.
* `/etc/bootdeck/plugins/` (root-owned, `sudo cp`) is also loaded by the
  system daemon. That daemon ignores files that aren't owned by root or that
  other users can write to.

Restart the service to load a new plugin. Plugins are loaded at startup;
config edits are picked up without a restart. For example:
`systemctl --user restart bootdeck`, or
`sudo systemctl restart bootdeck-system@$USER`.

```python
# ~/.config/bootdeck/plugins/action_say.py
from bootdeck.plugin import Action, ActionError, Field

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

## Logs

```bash
journalctl -u bootdeck-system@$USER -b      # boot jobs (system daemon)
journalctl --user -u bootdeck -b            # login jobs (user daemon)
journalctl --user -u bootdeck -p warning    # only warnings and errors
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

**It doesn't start at boot.** Check `journalctl -u bootdeck-system@$USER -b`.
For the driver's own reason, check `journalctl -u NetworkManager -b | grep -i -e ap -e hostapd -e wlo1`.
Common causes:

* Wi-Fi is blocked. Run `rfkill list`, then `rfkill unblock wifi`.
* The regulatory domain isn't set, which blocks AP mode on some channels.
  `iw reg get`, then `sudo iw reg set IN` (use your country code).
* 5 GHz (`band: a`) isn't allowed for AP use in your country, or by your card.
  Go back to `band: bg`.
* A phone can't connect. The action uses WPA2-only (RSN/CCMP), which almost
  every device supports. Delete the connection and let bootdeck recreate it:
  `nmcli connection delete bootdeck-hotspot`.

**Test it without rebooting:** `bootdeck run "Hotspot on boot" --dry-run`
shows what would happen. Without `--dry-run` it really starts the hotspot.
When you run it as yourself (not root), NetworkManager may ask for your
password through polkit.

**Turn it off:** `nmcli connection down bootdeck-hotspot`. To stop it
returning at boot, disable the automation *and* run
`nmcli connection modify bootdeck-hotspot connection.autoconnect no` (or
delete the connection). NetworkManager owns the connection once it exists.

**Your password is stored in plain text** in `automations.yaml` (mode 600)
and in NetworkManager's `/etc/NetworkManager/system-connections/` (root
only). While nmcli is running, it also appears briefly in its command line.

### Other problems

* **Login app doesn't start.** Check
  `systemctl --user status bootdeck` and `journalctl --user -u bootdeck -b`.
  The user service starts with `graphical-session.target`, which GNOME on
  Ubuntu reaches at every login. If the app needs the panel or network to be
  ready, add `delay: 5` to the trigger. Look at the app's own output with
  `journalctl --user -u 'bootdeck-<app>-*'`.
* **The log says the app started, but it isn't running.** Since v0.1.1 the
  launch unit stays alive as long as any of its processes run (the systemd
  setting `ExitType=cgroup`). Before that, apps started through `desktop:`
  were killed as soon as `gtk-launch` exited. The action also checks again
  after 2 seconds (`check_after`). An app that crashes at startup, for
  example with "cannot open display", is logged as an error together with
  its last output lines.
* **Do login jobs run again when the service restarts?** No. Restarting
  `bootdeck.service` (by hand, by `install.sh`, or after a crash) while you
  stay logged in doesn't relaunch your apps. The "already ran" markers are
  only cleared when your desktop session ends. To force a re-run, use
  `bootdeck run "<name>"`.
* **I edited the file and nothing happened.** Run `bootdeck validate`. An
  automation with an error is skipped, and the reason is in the journal.
* **The GUI lost my comments.** It rewrites the file with PyYAML, which
  drops comments. Keep your notes in `description:` instead.
* **Want to start an app at login without the daemon?** GNOME's own
  mechanism is a `.desktop` file in `~/.config/autostart/` (the
  "Startup Applications" tool does this). BootDeck's `login` trigger exists so
  login jobs can also run shell steps, delays and notifications, and are
  managed in the same place as everything else.

## Upgrading from Autoboot

BootDeck used to be called **Autoboot**. Running `./install.sh` from this
folder migrates an existing Autoboot install automatically, and it's safe to run
more than once:

| Autoboot | BootDeck |
|---|---|
| `~/.config/autoboot/` | `~/.config/bootdeck/` (moved) |
| `~/.local/state/autoboot/` | `~/.local/state/bootdeck/` (moved) |
| `autoboot-system@<you>`, `autoboot.service` | `bootdeck-system@<you>`, `bootdeck.service` (old ones removed) |
| `/opt/autoboot`, `autoboot`, `autoboot-gui` | `/opt/bootdeck`, `bootdeck`, `bootdeck-gui` (old ones removed) |
| hotspot connection `autoboot-hotspot` | `bootdeck-hotspot` (renamed in place; it stays up) |
| `$AUTOBOOT_*` variables in shell actions | `$BOOTDECK_*`: update any scripts that read them |

The "already ran" markers carry over too, so the upgrade doesn't fire your boot
or login automations a second time. Startup items that Autoboot switched off
(autostart overrides and `#autoboot-off#` crontab lines) are still recognised.

## Project layout

```
bootdeck/            core package
  plugin.py          plugin interface: Trigger, Action, Field, Registry, loader
  config.py          YAML load / validate / atomic save
  context.py         Context handed to plugins: run(), privilege drop, once-markers
  engine.py          daemon: trigger threads, action pool, hot reload
  cli.py             `bootdeck` command
  gui.py             GTK4 / libadwaita editor
  logsetup.py        journal-friendly logging
plugins/             one file per trigger / action
bin/                 bootdeck, bootdeck-gui entry points
systemd/             bootdeck-system@.service, bootdeck.service
data/                bootdeck.desktop
docs/screenshots/    images used in this README
examples/            starter automations.yaml
tests/               python3 -m unittest discover -s tests
install.sh uninstall.sh README.md TESTPLAN.md
```

Run the tests with:

```bash
python3 -m unittest discover -s tests
```

[TESTPLAN.md](TESTPLAN.md) covers the manual checks that need a real reboot,
login or USB device.
