#!/bin/sh
# Write cloud-init user-data / meta-data for a headless Zero W onto the
# boot partition of a freshly written Raspberry Pi OS Lite (trixie) card.
# Wi-Fi is separate: set-wifi.sh (so the passphrase never passes through
# this script).
#
#   ZM_PASSWORD=... sh setup/zero-w/prepare-boot.sh /Volumes/bootfs [PUBKEY_FILE]
#
# The login password is taken from $ZM_PASSWORD (or prompted) and stored
# only as a SHA-512 crypt hash. Nothing secret is kept in this repository.
set -eu

BOOT="${1:?usage: prepare-boot.sh BOOT_VOLUME [PUBKEY_FILE]}"
PUBKEY_FILE="${2:-$HOME/.ssh/id_ed25519.pub}"
HOST=zerometry
ZUSER=zerometry
OPENSSL="${OPENSSL:-$(command -v /opt/homebrew/opt/openssl@3/bin/openssl || command -v openssl)}"

[ -f "$BOOT/config.txt" ] || { echo "not a Raspberry Pi boot partition: $BOOT" >&2; exit 1; }
[ -f "$PUBKEY_FILE" ] || { echo "no public key: $PUBKEY_FILE" >&2; exit 1; }

if [ -z "${ZM_PASSWORD:-}" ]; then
  printf 'login password for %s: ' "$ZUSER"; stty -echo; IFS= read -r ZM_PASSWORD; stty echo; printf '\n'
fi
HASH=$(printf '%s' "$ZM_PASSWORD" | "$OPENSSL" passwd -6 -stdin)
PUBKEY=$(cat "$PUBKEY_FILE")

cat > "$BOOT/meta-data" <<EOF
dsmode: local
instance-id: $HOST-$(date -u +%Y%m%dT%H%M%SZ)
local-hostname: $HOST
EOF

# Wi-Fi regulatory domain also on the kernel command line, as Raspberry Pi
# Imager does (network-config carries it too). Idempotent.
grep -q 'cfg80211.ieee80211_regdom=' "$BOOT/cmdline.txt" ||
  sed -i '' -e '1s/$/ cfg80211.ieee80211_regdom=JP/' "$BOOT/cmdline.txt"

# USB (see README.md for the measurements behind each step):
# - rpi-usb-gadget creates the NetworkManager profiles for usb0
#   (shared 10.12.194.1/28, DHCP to the host) and the ICS watcher.
# - Its g_ether module is replaced by our configfs CDC-NCM gadget, because
#   ECM stalled host->device traffic with a macOS host.
# - dr_mode=peripheral is changed to dr_mode=otg, so the role follows what
#   is plugged in at power-on (PC -> gadget, OTG adapter -> host).
# - dnsmasq hands out an address only, no router/DNS.
HERE=$(cd "$(dirname "$0")" && pwd)
indent() { sed 's/^/      /' "$1"; }

cat > "$BOOT/user-data" <<EOF
#cloud-config
hostname: $HOST
manage_etc_hosts: true
timezone: Etc/UTC
locale: C.UTF-8

users:
  - name: $ZUSER
    gecos: zerometry
    groups: users,adm,dialout,audio,netdev,video,plugdev,input,gpio,spi,i2c,render,sudo
    shell: /bin/bash
    sudo: "ALL=(ALL) NOPASSWD:ALL"
    lock_passwd: false
    passwd: "$HASH"
    ssh_authorized_keys:
      - "$PUBKEY"

enable_ssh: true
ssh_pwauth: true

write_files:
  - path: /usr/local/sbin/zerometry-usb-gadget
    permissions: "0755"
    content: |
$(indent "$HERE/zerometry-usb-gadget")
  - path: /etc/systemd/system/zerometry-usb-gadget.service
    permissions: "0644"
    content: |
$(indent "$HERE/zerometry-usb-gadget.service")
  - path: /etc/NetworkManager/dnsmasq-shared.d/95-zerometry-no-route.conf
    permissions: "0644"
    content: |
$(indent "$HERE/95-zerometry-no-route.conf")

runcmd:
  - [systemctl, enable, --now, ssh]
  - [rpi-usb-gadget, "on", --force]
  - [rm, -f, /etc/modules-load.d/usb-gadget.conf]
  - [sed, -i, "s/^dtoverlay=dwc2,dr_mode=peripheral\$/dtoverlay=dwc2,dr_mode=otg/", /boot/firmware/config.txt]
  - [systemctl, daemon-reload]
  - [systemctl, enable, zerometry-usb-gadget.service]

power_state:
  mode: reboot
  message: "zerometry: first-boot setup done, rebooting to apply USB gadget"
  condition: true
EOF

# Legacy switch, still honoured by raspberrypi-sys-mods; harmless if not.
: > "$BOOT/ssh"

echo "wrote $BOOT/user-data, meta-data, ssh (host=$HOST user=$ZUSER key=$(basename "$PUBKEY_FILE"))"
