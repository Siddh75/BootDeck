#!/usr/bin/env bash
# Install autoboot for the current user.
#
#   ./install.sh            run as your normal user; it asks for sudo for the system parts
#
# What it does:
#   /opt/autoboot/                      code + built-in plugins (root-owned)
#   /etc/autoboot/plugins/              extra plugins the root daemon may load
#   /usr/local/bin/autoboot{,-gui}      commands
#   /etc/systemd/system/autoboot-system@.service   -> enabled as autoboot-system@$USER
#   ~/.config/systemd/user/autoboot.service        -> enabled for your session
#   ~/.config/autoboot/automations.yaml            created from the example if missing
#   ~/.local/share/applications/autoboot.desktop   app launcher for the GUI
# Re-running it upgrades in place and keeps your config.
set -euo pipefail

PREFIX=/opt/autoboot
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONF_DIR="$HOME/.config/autoboot"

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

# ---- code --------------------------------------------------------------------
say "Installing code to $PREFIX (sudo)"
sudo install -d -o root -g root -m 755 "$PREFIX" /etc/autoboot /etc/autoboot/plugins
sudo rm -rf "$PREFIX/autoboot" "$PREFIX/plugins" "$PREFIX/bin"
sudo cp -r "$SRC/autoboot" "$SRC/plugins" "$SRC/bin" "$PREFIX/"
sudo cp "$SRC/README.md" "$SRC/TESTPLAN.md" "$PREFIX/" 2>/dev/null || true
sudo find "$PREFIX" -name __pycache__ -prune -exec rm -rf {} +
sudo chown -R root:root "$PREFIX"
sudo chmod -R u=rwX,go=rX "$PREFIX"
sudo chmod 755 "$PREFIX/bin/autoboot" "$PREFIX/bin/autoboot-gui"
sudo ln -sf "$PREFIX/bin/autoboot" /usr/local/bin/autoboot
sudo ln -sf "$PREFIX/bin/autoboot-gui" /usr/local/bin/autoboot-gui

# ---- config ------------------------------------------------------------------
mkdir -p "$CONF_DIR/plugins"
if [[ ! -f "$CONF_DIR/automations.yaml" ]]; then
    say "Creating $CONF_DIR/automations.yaml from the example (both automations disabled)"
    install -m 600 "$SRC/examples/automations.yaml" "$CONF_DIR/automations.yaml"
else
    chmod 600 "$CONF_DIR/automations.yaml"
    say "Keeping your existing $CONF_DIR/automations.yaml"
fi
/usr/local/bin/autoboot validate || warn "your config has errors (see above); fix them, the daemons will reload"

# ---- services ----------------------------------------------------------------
say "Installing and starting the system service autoboot-system@$ME (sudo)"
sudo install -m 644 "$SRC/systemd/autoboot-system@.service" /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable "autoboot-system@$ME.service"
# restart (not start) so an upgrade picks up new code. Boot jobs that already
# ran this boot won't repeat; ones that haven't (e.g. first install) run now.
sudo systemctl restart "autoboot-system@$ME.service"

say "Installing and starting the user service autoboot"
install -D -m 644 "$SRC/systemd/autoboot.service" "$HOME/.config/systemd/user/autoboot.service"
systemctl --user daemon-reload
systemctl --user enable autoboot.service
if systemctl --user is-active --quiet graphical-session.target; then
    # Keep the "login jobs already ran this session" markers across the restart
    # (older versions cleared them on stop), so an upgrade doesn't relaunch your apps.
    rt="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/autoboot"
    saved="$(mktemp -d)"
    cp -a "$rt"/login-* "$saved"/ 2>/dev/null || true
    systemctl --user stop autoboot.service || true
    mkdir -p "$rt" && cp -a "$saved"/login-* "$rt"/ 2>/dev/null || true
    rm -rf "$saved"
    systemctl --user start autoboot.service
else
    warn "no graphical session detected; the user service starts at your next desktop login"
fi

# ---- GUI launcher ------------------------------------------------------------
install -D -m 644 "$SRC/data/autoboot.desktop" "$HOME/.local/share/applications/autoboot.desktop"
command -v update-desktop-database >/dev/null && update-desktop-database -q "$HOME/.local/share/applications" || true

say "Done."
cat <<EOF

  Edit automations:   autoboot-gui   (or "Autoboot" in Activities)
                      or edit $CONF_DIR/automations.yaml, then: autoboot validate
  Service status:     autoboot status
  Logs:               journalctl -u autoboot-system@$ME -b       (boot jobs)
                      journalctl --user -u autoboot -b         (login jobs)
  Test plan:          $PREFIX/TESTPLAN.md
EOF
