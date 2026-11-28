#!/bin/sh
# SD write amplification: compare ways of appending the log, on the Zero W.
# Each case is one logger-bench.sh run (replay of tests/fixtures/first-fix,
# real arrival timing, synthetic positions). Root is needed (ext4 remount).
#
#   sudo systemd-run --unit=sd-bench sh tools/sd-bench.sh /var/tmp/sd-bench
#
# Cases (flush interval, sync call, preallocation, ext4 commit interval, state file):
#   base       60 s  fsync      -        5 s (default)  synced every flush
#   fdatasync  60 s  fdatasync  -        5 s            every flush
#   commit600  60 s  fdatasync  -        600 s          every flush
#   statesync  60 s  fsync      -        5 s            synced at most every 600 s
#   prealloc   60 s  fdatasync  384 KiB  5 s            every 600 s (zero-filled, overwritten in place)
#   prealloc300 300 s fdatasync 384 KiB  5 s            every 600 s
# CASES selects which to run (default: all). The root filesystem's commit
# interval is restored at the end (also on error).
set -u
OUT=${1:-/var/tmp/sd-bench}
HERE=$(cd "$(dirname "$0")" && pwd)
DURATION=${DURATION:-590}
CASES=${CASES:-"base fdatasync commit600 statesync prealloc prealloc300"}
mkdir -p "$OUT"
restore() { mount -o remount,commit=5 / 2>/dev/null; }
trap restore EXIT INT TERM

case_run() {  # name flush logger-args [commit]
  name=$1; fl=$2; args=$3; commit=${4:-5}
  mount -o remount,commit="$commit" /
  DURATION=$DURATION FLUSHES=$fl LOGGER_ARGS="$args" sh "$HERE/logger-bench.sh" "$OUT/$name"
}

# zlogger の既定は prealloc300 の組み合わせ。比べるため、各ケースは条件をすべて明示する。
OLD="--prealloc 0 --state-sync 0"
PRE="--sync fdatasync --prealloc 393216 --state-sync 600"
for c in $CASES; do
  case $c in
    base)        case_run base        60  "--sync fsync $OLD" ;;
    fdatasync)   case_run fdatasync   60  "--sync fdatasync $OLD" ;;
    commit600)   case_run commit600   60  "--sync fdatasync $OLD" 600 ;;
    statesync)   case_run statesync   60  "--sync fsync --prealloc 0 --state-sync 600" ;;
    prealloc)    case_run prealloc    60  "$PRE" ;;
    prealloc300) case_run prealloc300 300 "$PRE" ;;
  esac
done
