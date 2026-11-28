#!/bin/sh
# Idle "awakeness" benchmark: switch things off one by one, cumulatively,
# and sample each state with idle-sample.sh. Everything is restored at the end
# (also on error). Run detached so the SSH session does not add traffic:
#
#   sudo systemd-run --unit=idle-bench sh /path/idle-bench.sh /var/tmp/idle-bench.tsv
#
# Wi-Fi is off during the last step; reach the device over USB meanwhile.
set -u
OUT=${1:-/var/tmp/idle-bench.tsv}
SETTLE=${SETTLE:-30}
SECS=${SECS:-120}
HERE=$(cd "$(dirname "$0")" && pwd)
GOV=/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor
SERVICES="bluetooth.service cron.service avahi-daemon.service rpi-usb-gadget-ics.service"

restore() {
  rfkill unblock wlan
  for s in $SERVICES; do systemctl start "$s" 2>/dev/null; done
  echo ondemand > "$GOV"
}
trap restore EXIT INT TERM

step() { sleep "$SETTLE"; sh "$HERE/idle-sample.sh" "$1" "$SECS" >> "$OUT"; }

printf '# %s %s usb=%s\n' "$(date -u +%FT%TZ)" "$(uname -r)" "$(cat /sys/class/udc/*/state 2>/dev/null)" >> "$OUT"
printf 'label\tsecs\tirq/s\tctxt/s\tbusy%%\tf700%%\tf800%%\tf900%%\tf1000%%\ttop_irqs\n' >> "$OUT"

step 0-base
echo powersave > "$GOV";                          step 1-powersave
systemctl stop bluetooth.service;                 step 2-no-bt
systemctl stop cron.service avahi-daemon.service; step 3-no-cron-avahi
systemctl stop rpi-usb-gadget-ics.service;        step 4-no-ics-watch
rfkill block wlan;                                step 5-no-wifi
