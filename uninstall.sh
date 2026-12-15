#!/usr/bin/env bash
# Remove autoboot. Your config (~/.config/autoboot) is kept unless you pass --purge.
# The hotspot connection is NetworkManager's, not ours, so it is kept too; the
# script tells you how to remove it.
set -euo pipefail

PURGE=0
[[ ${1:-} == --purge ]] && PURGE=1
if [[ $EUID -eq 0 ]]; then
    echo "Run this as your normal user (not with sudo)." >&2
    exit 1
fi
ME="$(id -un)"

echo "==> Stopping and removing services"
systemctl --user disable --now autoboot.service 2>/dev/null || true
rm -f "$HOME/.config/systemd/user/autoboot.service"
systemctl --user daemon-reload || true

sudo systemctl disable --now "autoboot-system@$ME.service" 2>/dev/null || true
sudo rm -f /etc/systemd/system/autoboot-system@.service
sudo systemctl daemon-reload

echo "==> Removing files"
sudo rm -rf /opt/autoboot /run/autoboot
sudo rm -f /usr/local/bin/autoboot /usr/local/bin/autoboot-gui
# /etc/autoboot/plugins may hold your own plugins: only remove it if empty.
sudo rmdir /etc/autoboot/plugins /etc/autoboot 2>/dev/null || true
rm -f "$HOME/.local/share/applications/autoboot.desktop"
rm -rf "${XDG_RUNTIME_DIR:-/nonexistent}/autoboot"

if ((PURGE)); then
    echo "==> Removing your config ~/.config/autoboot"
    rm -rf "$HOME/.config/autoboot"
else
    echo "Kept your config in ~/.config/autoboot (use --purge to remove it)."
fi

if nmcli -t -f NAME connection show 2>/dev/null | grep -qx 'autoboot-hotspot'; then
    echo
    echo "The hotspot connection 'autoboot-hotspot' still exists and autoconnects at boot."
    echo "To remove it:   nmcli connection delete autoboot-hotspot"
fi
echo "Done."
