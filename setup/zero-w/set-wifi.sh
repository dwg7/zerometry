#!/bin/sh
# Write cloud-init network-config (Wi-Fi) onto the boot partition.
# The passphrase is read with echo off and never printed or logged.
#
#   sh setup/zero-w/set-wifi.sh /Volumes/bootfs SSID
#
# Zero W is 2.4 GHz only. Country (regulatory domain) is JP.
# Keep the SSID out of public places too: it can be geolocated.
set -eu

BOOT="${1:?usage: set-wifi.sh BOOT_VOLUME SSID}"
SSID="${2:?usage: set-wifi.sh BOOT_VOLUME SSID}"
[ -f "$BOOT/config.txt" ] || { echo "not a Raspberry Pi boot partition: $BOOT" >&2; exit 1; }

printf 'Wi-Fi passphrase for "%s": ' "$SSID"
stty -echo
trap 'stty echo' EXIT INT TERM
IFS= read -r PSK
stty echo
printf '\n'
[ -n "$PSK" ] || { echo "empty passphrase" >&2; exit 1; }

# YAML single-quoted scalars: a quote is escaped by doubling it.
q() { printf "'%s'" "$(printf '%s' "$1" | sed "s/'/''/g")"; }

umask 077
cat > "$BOOT/network-config" <<EOF
network:
  version: 2
  wifis:
    wlan0:
      dhcp4: true
      optional: true
      regulatory-domain: "JP"
      access-points:
        $(q "$SSID"):
          password: $(q "$PSK")
EOF
unset PSK
echo "wrote $BOOT/network-config"
