#!/usr/bin/env bash
# Install bootdeck for the current user.
#
#   ./install.sh            run as your normal user; it asks for sudo for the system parts
#
# What it does:
#   /opt/bootdeck/                      code + built-in plugins (root-owned)
#   /etc/bootdeck/plugins/              extra plugins the root daemon may load
#   /usr/local/bin/bootdeck{,-gui}      commands
#   /etc/systemd/system/bootdeck-system@.service   -> enabled as bootdeck-system@$USER
#   ~/.config/systemd/user/bootdeck.service        -> enabled for your session
#   ~/.config/bootdeck/automations.yaml            created from the example if missing
#   ~/.local/share/applications/bootdeck.desktop   app launcher for the GUI
# Re-running it upgrades in place and keeps your config.
set -euo pipefail

PREFIX=/opt/bootdeck
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONF_DIR="$HOME/.config/bootdeck"

say()  { printf '\033[1m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[33mwarning:\033[0m %s\n' "$*" >&2; }

if [[ $EUID -eq 0 ]]; then
    echo "Run this as your normal user (not with sudo); it calls sudo itself where needed." >&2
    exit 1
fi
ME="$(id -un)"

# ---- dependencies ------------------------------------------------------------
missing=()
/usr/bin/python3 -c 'import yaml' 2>/dev/null || missing+=(python3-yaml)
/usr/bin/python3 -c 'import gi; gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")' \
    2>/dev/null || missing+=(python3-gi gir1.2-gtk-4.0 gir1.2-adw-1)
command -v nmcli >/dev/null || missing+=(network-manager)
command -v notify-send >/dev/null || missing+=(libnotify-bin)
if ((${#missing[@]})); then
    say "Missing packages: ${missing[*]}"
    read -rp "Install them with apt now? [Y/n] " ans
    if [[ ${ans:-y} =~ ^[Yy] ]]; then
        sudo apt-get update && sudo apt-get install -y "${missing[@]}"
    else
        echo "Install them and run this script again." >&2
        exit 1
    fi
fi

# ---- migrate from "autoboot" (this app's old name) -----------------------------
# Moves config, history and "already ran" markers over, renames the hotspot
# connection, and removes the old services and files. Safe to run repeatedly.
OLD_RT="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/autoboot"
NEW_RT="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/bootdeck"
if [[ -e /opt/autoboot || -d "$HOME/.config/autoboot" || -e "$HOME/.config/systemd/user/autoboot.service" \
      || -e /etc/systemd/system/autoboot-system@.service ]]; then
    say "Migrating from autoboot (the old name) to BootDeck"

    # Your files.
    if [[ -d "$HOME/.config/autoboot" && ! -e "$CONF_DIR" ]]; then
        mv "$HOME/.config/autoboot" "$CONF_DIR"
        # Fix the command names in the file's header comment.
        sed -i '1,6{/^#/{s/autoboot/bootdeck/g; s/Autoboot/BootDeck/g}}' "$CONF_DIR/automations.yaml" 2>/dev/null || true
        echo "    config     ~/.config/autoboot -> ~/.config/bootdeck"
    fi
    if [[ -d "$HOME/.local/state/autoboot" && ! -e "$HOME/.local/state/bootdeck" ]]; then
        mv "$HOME/.local/state/autoboot" "$HOME/.local/state/bootdeck"
        echo "    history    ~/.local/state/autoboot -> ~/.local/state/bootdeck"
    fi
    # "Login jobs already ran this session" markers, so nothing is launched twice.
    if [[ -d "$OLD_RT" ]]; then
        mkdir -p -m 700 "$NEW_RT" && cp -a "$OLD_RT"/. "$NEW_RT"/ 2>/dev/null || true
    fi

    # Old user service.
    if [[ -e "$HOME/.config/systemd/user/autoboot.service" ]]; then
        systemctl --user disable --now autoboot.service 2>/dev/null || true
        rm -f "$HOME/.config/systemd/user/autoboot.service"
        systemctl --user daemon-reload
        echo "    removed    user service autoboot.service"
    fi
    rm -rf "$OLD_RT"
    rm -f "$HOME/.local/share/applications/autoboot.desktop"

    # Old system service and files (sudo).
    sudo bash -s "$ME" <<'ROOT'
set -u
ME="$1"
systemctl disable --now "autoboot-system@$ME.service" 2>/dev/null || true
if [[ -d "/run/autoboot/$ME" ]]; then          # "boot jobs already ran" markers
    install -d -m 755 /run/bootdeck
    [[ -e "/run/bootdeck/$ME" ]] || cp -a "/run/autoboot/$ME" "/run/bootdeck/$ME"
fi
if [[ -d "/var/lib/autoboot/$ME" && ! -e "/var/lib/bootdeck/$ME" ]]; then
    install -d -m 755 /var/lib/bootdeck
    mv "/var/lib/autoboot/$ME" "/var/lib/bootdeck/$ME"
fi
if [[ -d /etc/autoboot/plugins ]]; then
    install -d -m 755 /etc/bootdeck/plugins
    cp -an /etc/autoboot/plugins/. /etc/bootdeck/plugins/ 2>/dev/null || true
fi
rm -f /etc/systemd/system/autoboot-system@.service /usr/local/bin/autoboot /usr/local/bin/autoboot-gui
rm -rf /opt/autoboot /run/autoboot /etc/autoboot
rmdir /var/lib/autoboot 2>/dev/null || true
systemctl daemon-reload
ROOT
    echo "    removed    system service autoboot-system@$ME and /opt/autoboot"

    # The hotspot's NetworkManager connection: rename it in place (it stays up).
    if nmcli -t -f NAME connection show 2>/dev/null | grep -qx autoboot-hotspot \
       && ! nmcli -t -f NAME connection show | grep -qx bootdeck-hotspot \
       && ! grep -q 'con_name: *autoboot-hotspot' "$CONF_DIR/automations.yaml" 2>/dev/null; then
        sudo nmcli connection modify autoboot-hotspot connection.id bootdeck-hotspot
        echo "    renamed    NetworkManager connection autoboot-hotspot -> bootdeck-hotspot"
    fi
fi

# ---- code --------------------------------------------------------------------
say "Installing code to $PREFIX (sudo)"
sudo install -d -o root -g root -m 755 "$PREFIX" /etc/bootdeck /etc/bootdeck/plugins
sudo rm -rf "$PREFIX/bootdeck" "$PREFIX/plugins" "$PREFIX/bin"
sudo cp -r "$SRC/bootdeck" "$SRC/plugins" "$SRC/bin" "$PREFIX/"
sudo cp "$SRC/README.md" "$SRC/TESTPLAN.md" "$PREFIX/" 2>/dev/null || true
sudo find "$PREFIX" -name __pycache__ -prune -exec rm -rf {} +
sudo chown -R root:root "$PREFIX"
sudo chmod -R u=rwX,go=rX "$PREFIX"
sudo chmod 755 "$PREFIX/bin/bootdeck" "$PREFIX/bin/bootdeck-gui"
sudo ln -sf "$PREFIX/bin/bootdeck" /usr/local/bin/bootdeck
sudo ln -sf "$PREFIX/bin/bootdeck-gui" /usr/local/bin/bootdeck-gui

# ---- config ------------------------------------------------------------------
mkdir -p "$CONF_DIR/plugins"
if [[ ! -f "$CONF_DIR/automations.yaml" ]]; then
    say "Creating $CONF_DIR/automations.yaml from the example (both automations disabled)"
    install -m 600 "$SRC/examples/automations.yaml" "$CONF_DIR/automations.yaml"
else
    chmod 600 "$CONF_DIR/automations.yaml"
    say "Keeping your existing $CONF_DIR/automations.yaml"
fi
/usr/local/bin/bootdeck validate || warn "your config has errors (see above); fix them, the daemons will reload"

# ---- services ----------------------------------------------------------------
say "Installing and starting the system service bootdeck-system@$ME (sudo)"
sudo install -m 644 "$SRC/systemd/bootdeck-system@.service" /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable "bootdeck-system@$ME.service"
# restart (not start) so an upgrade picks up new code. Boot jobs that already
# ran this boot won't repeat; ones that haven't (e.g. first install) run now.
sudo systemctl restart "bootdeck-system@$ME.service"

say "Installing and starting the user service bootdeck"
install -D -m 644 "$SRC/systemd/bootdeck.service" "$HOME/.config/systemd/user/bootdeck.service"
systemctl --user daemon-reload
systemctl --user enable bootdeck.service
if systemctl --user is-active --quiet graphical-session.target; then
    # Keep the "login jobs already ran this session" markers across the restart
    # (older versions cleared them on stop), so an upgrade doesn't relaunch your apps.
    rt="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/bootdeck"
    saved="$(mktemp -d)"
    cp -a "$rt"/login-* "$saved"/ 2>/dev/null || true
    systemctl --user stop bootdeck.service || true
    mkdir -p "$rt" && cp -a "$saved"/login-* "$rt"/ 2>/dev/null || true
    rm -rf "$saved"
    systemctl --user start bootdeck.service
else
    warn "no graphical session detected; the user service starts at your next desktop login"
fi

# ---- GUI launcher ------------------------------------------------------------
install -D -m 644 "$SRC/data/bootdeck.desktop" "$HOME/.local/share/applications/bootdeck.desktop"
command -v update-desktop-database >/dev/null && update-desktop-database -q "$HOME/.local/share/applications" || true

say "Done."
cat <<EOF

  Edit automations:   bootdeck-gui   (or "BootDeck" in Activities)
                      or edit $CONF_DIR/automations.yaml, then: bootdeck validate
  Service status:     bootdeck status
  Logs:               journalctl -u bootdeck-system@$ME -b       (boot jobs)
                      journalctl --user -u bootdeck -b         (login jobs)
  Test plan:          $PREFIX/TESTPLAN.md
EOF
