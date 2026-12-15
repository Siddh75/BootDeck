#!/usr/bin/env bash
# Remove bootdeck. Your config (~/.config/bootdeck) is kept unless you pass --purge.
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
systemctl --user disable --now bootdeck.service 2>/dev/null || true
rm -f "$HOME/.config/systemd/user/bootdeck.service"
systemctl --user daemon-reload || true

sudo systemctl disable --now "bootdeck-system@$ME.service" 2>/dev/null || true
sudo rm -f /etc/systemd/system/bootdeck-system@.service
sudo systemctl daemon-reload

echo "==> Removing files"
sudo rm -rf /opt/bootdeck /run/bootdeck
sudo rm -f /usr/local/bin/bootdeck /usr/local/bin/bootdeck-gui
# /etc/bootdeck/plugins may hold your own plugins: only remove it if empty.
sudo rmdir /etc/bootdeck/plugins /etc/bootdeck 2>/dev/null || true
rm -f "$HOME/.local/share/applications/bootdeck.desktop"
rm -rf "${XDG_RUNTIME_DIR:-/nonexistent}/bootdeck"

if ((PURGE)); then
    echo "==> Removing your config ~/.config/bootdeck"
    rm -rf "$HOME/.config/bootdeck"
else
    echo "Kept your config in ~/.config/bootdeck (use --purge to remove it)."
fi

if nmcli -t -f NAME connection show 2>/dev/null | grep -qx 'bootdeck-hotspot'; then
    echo
    echo "The hotspot connection 'bootdeck-hotspot' still exists and autoconnects at boot."
    echo "To remove it:   nmcli connection delete bootdeck-hotspot"
fi
echo "Done."
