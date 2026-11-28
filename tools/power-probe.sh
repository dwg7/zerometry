#!/bin/sh
# 省電力まわりの「何が備わっているか」を読むだけのプローブ。何も変更しない。
# Zero W 上で実行する:  sh power-probe.sh > probe.txt
# 出力は位置情報を含まないので、そのまま共有してよい。
set -u

h() { printf '\n## %s\n' "$1"; }
show() { for f in "$@"; do [ -e "$f" ] && printf '%s: %s\n' "$f" "$(tr '\n' ' ' < "$f" 2>/dev/null)"; done; }

h "machine"
tr -d '\0' < /proc/device-tree/model; echo
uname -r
grep -E '^(model name|Hardware|Revision)' /proc/cpuinfo | sort -u
head -1 /etc/os-release

h "cpuidle (WFI and deeper states)"
show /sys/devices/system/cpu/cpuidle/current_driver /sys/devices/system/cpu/cpuidle/current_governor
for s in /sys/devices/system/cpu/cpu0/cpuidle/state*; do
  [ -d "$s" ] && printf '%s: name=%s latency=%sus usage=%s\n' "${s##*/}" "$(cat "$s/name")" "$(cat "$s/latency")" "$(cat "$s/usage")"
done
[ -d /sys/devices/system/cpu/cpu0/cpuidle ] || echo "no cpuidle states (default WFI idle only)"

h "cpufreq (DVFS)"
c=/sys/devices/system/cpu/cpu0/cpufreq
show $c/scaling_driver $c/scaling_governor $c/scaling_available_governors \
     $c/scaling_available_frequencies $c/scaling_cur_freq $c/cpuinfo_min_freq $c/cpuinfo_max_freq
[ -r $c/stats/time_in_state ] && { echo "time_in_state:"; cat $c/stats/time_in_state; }

h "firmware view (vcgencmd)"
if command -v vcgencmd >/dev/null; then
  for x in "measure_clock arm" "measure_clock core" "measure_volts core" "measure_temp" "get_throttled"; do
    printf '%s: %s\n' "$x" "$(vcgencmd $x 2>&1)"
  done
  vcgencmd get_config int 2>/dev/null | grep -E '^(arm_freq|core_freq|over_voltage|force_turbo|arm_boost|hdmi)' || true
fi

h "system sleep states"
show /sys/power/state /sys/power/mem_sleep /sys/power/disk

h "power domains (genpd)"
if [ -r /sys/kernel/debug/pm_genpd/pm_genpd_summary ]; then
  cat /sys/kernel/debug/pm_genpd/pm_genpd_summary
else
  echo "(needs root and debugfs: sudo sh power-probe.sh)"
fi

h "kernel config (tickless, PM)"
if [ -r /proc/config.gz ]; then
  zcat /proc/config.gz | grep -E '^CONFIG_(NO_HZ|HZ=|CPU_IDLE|CPU_FREQ_DEFAULT|SUSPEND|PM_SLEEP|HIBERNATION|ARM_RASPBERRYPI_CPUFREQ|BCM2835_POWER|BCM2835_WDT)'
else
  m=/lib/modules/$(uname -r); ls "$m" >/dev/null 2>&1 && echo "/proc/config.gz absent (try: sudo modprobe configs)"
fi

h "watchdog"
ls -l /dev/watchdog* 2>/dev/null || echo "no /dev/watchdog"
show /sys/class/watchdog/watchdog0/identity /sys/class/watchdog/watchdog0/timeout

h "radios and peripherals"
command -v rfkill >/dev/null && rfkill list
ls /sys/class/leds/ 2>/dev/null
show /sys/class/leds/ACT/trigger

h "USB controller (dwc2)"
grep -h dtoverlay=dwc2 /boot/firmware/config.txt 2>/dev/null
for f in /sys/devices/platform/soc/*.usb/of_node/dr_mode; do [ -r "$f" ] && printf '%s: %s\n' "$f" "$(tr -d '\0' < "$f")"; done
ip -br link 2>/dev/null | grep -E 'usb|wlan'

h "wakeups / load (5 s sample)"
cat /proc/loadavg
i1=$(awk '{s=0; for(i=2;i<=NF;i++) if($i ~ /^[0-9]+$/) s+=$i; t+=s} END{print t}' /proc/interrupts)
sleep 5
i2=$(awk '{s=0; for(i=2;i<=NF;i++) if($i ~ /^[0-9]+$/) s+=$i; t+=s} END{print t}' /proc/interrupts)
echo "interrupts/s: $(( (i2 - i1) / 5 ))"
systemctl list-units --type=service --state=running --no-legend 2>/dev/null | awk '{print $1}'
