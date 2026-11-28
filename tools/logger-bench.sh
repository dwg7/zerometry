#!/bin/sh
# Logger load benchmark on the Zero W with a simulated receiver.
# SOURCE=replay:<fixture base> (default: tests/fixtures/first-fix, real arrival
# timing, synthetic positions) or SOURCE=fake (fake_receiver.py, fully synthetic).
# For each flush interval: run fake receiver + zlogger for DURATION seconds and
# record the logger's own CPU, system-wide awakeness (idle-sample.sh) and
# SD-card writes (/sys/block/mmcblk0/stat). A "receiver only" run gives the
# cost of the fake receiver itself, to subtract.
#
#   sudo systemd-run --unit=logger-bench sh logger-bench.sh /var/tmp/logger-bench
#
# Run detached and do not log in during the run (it adds to the numbers).
set -u
OUT=${1:-/var/tmp/logger-bench}
DURATION=${DURATION:-600}
# The receiver-only baseline can be shorter for long runs (compare rates).
BASE_DURATION=${BASE_DURATION:-$DURATION}
FLUSHES=${FLUSHES:-"1 60"}
SOURCE=${SOURCE:-replay:$(dirname "$0")/../tests/fixtures/first-fix}
# Extra zlogger options for every run, e.g. LOGGER_ARGS="--sync fdatasync".
# zlogger's defaults changed after PR #12 (now fdatasync, 384 KiB prealloc,
# state sync every 600 s); to repeat the PR #12 runs use
# LOGGER_ARGS="--sync fsync --prealloc 0 --state-sync 0".
LOGGER_ARGS=${LOGGER_ARGS:-}
HERE=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$OUT"
TSV="$OUT/summary.tsv"

disk() { awk '{print $5, $7, $8}' /sys/block/mmcblk0/stat; }  # write ios, sectors, ms

run() {  # label flush(or "none")
  label=$1; fl=$2
  case $SOURCE in
    replay:*) python3 "$HERE/replay_ubx.py" "${SOURCE#replay:}" --hold 3600 > "$OUT/$label.pty" & ;;
    *) python3 "$HERE/fake_receiver.py" --preconfigured --resolved 120 --fix 60 > "$OUT/$label.pty" & ;;
  esac
  fr=$!
  sleep 2
  dev=$(head -1 "$OUT/$label.pty")
  set -- $(disk); w1=$1; s1=$2; m1=$3
  if [ "$fl" != none ]; then
    case $SOURCE in replay:*) nocfg=--no-config ;; *) nocfg= ;; esac
    # shellcheck disable=SC2086
    python3 "$HERE/zlogger.py" "$dev" "$OUT/data-$label" --flush "$fl" $nocfg $LOGGER_ARGS \
      --stats "$OUT/$label.json" 2>/dev/null &
    lg=$!
  fi
  d=$DURATION; [ "$fl" = none ] && d=$BASE_DURATION
  sample=$(sh "$HERE/idle-sample.sh" "$label" "$d")
  [ "$fl" != none ] && { kill -TERM "$lg"; wait "$lg"; }
  sleep 1
  set -- $(disk); w2=$1; s2=$2; m2=$3
  kill "$fr" 2>/dev/null; wait "$fr" 2>/dev/null
  printf '%s\t%s\t%s\t%s\n' "$sample" "$((w2 - w1))" "$((s2 - s1))" "$((m2 - m1))" >> "$TSV"
}

printf '# %s %s duration=%ss base=%ss source=%s args=%s gov=%s\n' "$(date -u +%FT%TZ)" "$(uname -r)" "$DURATION" "$BASE_DURATION" "$SOURCE" "$LOGGER_ARGS" \
  "$(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor)" >> "$TSV"
printf 'label\tsecs\tirq/s\tctxt/s\tbusy%%\tf700%%\tf800%%\tf900%%\tf1000%%\ttop_irqs\twrite_ios\tsectors\twrite_ms\n' >> "$TSV"
sleep 30
run receiver-only none
for f in $FLUSHES; do run "flush$f" "$f"; done
