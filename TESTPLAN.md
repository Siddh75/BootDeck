# Test plan: hotspot at boot and app at login

This takes about 10 minutes, including one reboot. Use `wlo1` below, or
your own Wi-Fi device from `nmcli device`.

## 0. Before installing (no system changes)

```bash
cd bootdeck
python3 -m unittest discover -s tests          # expect: OK
nmcli -f WIFI-PROPERTIES.AP device show wlo1   # expect: yes
```

## 1. Install and configure

```bash
./install.sh
bootdeck status          # expect: system daemon: active, user daemon: active
```

Open **BootDeck** from Activities, or edit `~/.config/bootdeck/automations.yaml`:

* **Hotspot on boot:** set your own `ssid` and `password` (8 or more characters), then enable it.
* **Open app at login:** set `command` to the app you want, then enable it.

```bash
bootdeck validate        # expect: 2 valid, 0 error(s)
```

## 2. Dry runs (still no changes)

```bash
bootdeck run "Hotspot on boot" --dry-run
```

Expect:

* `wlo1 supports AP mode`
* `would run: nmcli connection add ... psk '***'` (the password is hidden)
* `finished OK`

If you're on Wi-Fi, also expect the warning that the hotspot will
disconnect it.

```bash
bootdeck run "Open app at login" --dry-run
```

Expect: `would run: systemd-run --user ... -- <your app>`.

## 3. Real run of the login automation (no reboot)

```bash
bootdeck run "Open app at login"
```

Your app opens. Close it again.

## 4. Reboot

Reboot. **Before you log in**, check the hotspot from a phone: the SSID is
visible and you can connect with your password. If you have Ethernet
plugged in, the phone gets internet through it.

## 5. After logging in

The app opens by itself within a few seconds of the desktop appearing.
Then check the logs:

```bash
journalctl -u bootdeck-system@$USER -b
```

Expect:

* `[Hotspot on boot] triggered (trigger=boot)`
* `hotspot '...' is up on wlo1`
* `finished OK`

```bash
journalctl --user -u bootdeck -b
```

Expect:

* `[Open app at login] triggered (trigger=login)`
* `started <app> as unit bootdeck-...`
* `finished OK`

```bash
nmcli -t -f NAME,DEVICE connection show --active | grep bootdeck-hotspot
```

Expect: `bootdeck-hotspot:wlo1`.

## 6. Reliability checks (optional)

| Do this | Expect |
|---|---|
| `sudo systemctl restart bootdeck-system@$USER` | Log says "already ran this boot". The hotspot isn't restarted. |
| Close the GUI | `bootdeck status` still shows both daemons active. |
| Put `password: short` in the YAML | Within 3 seconds the journal shows `'password' must be 8-63 characters ... (this automation is skipped)`. The login automation keeps working. |
| Add an action `{type: launch, command: /no/such/app}` and run it | That action logs `program not found`. The following actions still run, and the daemon stays up. |
| Log out and log back in | The app opens again (once per login). |

## 7. Undo

```bash
./uninstall.sh
nmcli connection delete bootdeck-hotspot
```

The first command removes bootdeck and keeps your config. The second removes
the hotspot; until you run it, NetworkManager still autoconnects it at boot.
