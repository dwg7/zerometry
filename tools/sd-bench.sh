#!/bin/sh
# SD write amplification: compare ways of appending the log, on the Zero W.
# Each case is one logger-bench.sh run (replay of tests/fixtures/first-fix,
# real arrival timing, synthetic positions). Root is needed (ext4 remount).
#
#   sudo systemd-run --unit=sd-bench sh tools/sd-bench.sh /var/tmp/sd-bench
#
# Cases (flush interval, sync call, preallocation, ext4 commit interval):
#   base      60 s  fsync      -       default (5 s)
#   fdatasync 60 s  fdatasync  -       default
#   prealloc  60 s  fdatasync  1 MiB   default
#   commit600 60 s  fdatasync  1 MiB   commit=600
#   flush300  300 s fdatasync  1 MiB   default
# The root filesystem's commit interval is restored at the end (also on error).
set -u
OUT=${1:-/var/tmp/sd-bench}
HERE=$(cd "$(dirname "$0")" && pwd)
DURATION=${DURATION:-590}
mkdir -p "$OUT"
restore() { mount -o remount,commit=5 / 2>/dev/null; }
trap restore EXIT INT TERM

case_run() {  # name flush logger-args [commit]
  name=$1; fl=$2; args=$3; commit=${4:-5}
  mount -o remount,commit="$commit" /
  DURATION=$DURATION FLUSHES=$fl LOGGER_ARGS="$args" sh "$HERE/logger-bench.sh" "$OUT/$name"
}

case_run base      60  "--sync fsync"
case_run fdatasync 60  "--sync fdatasync"
case_run prealloc  60  "--sync fdatasync --prealloc 1048576"
case_run commit600 60  "--sync fdatasync --prealloc 1048576" 600
case_run flush300  300 "--sync fdatasync --prealloc 1048576"
