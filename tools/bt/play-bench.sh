#!/bin/sh
# 連続再生の負荷を測る。Zero W の上で、ログインを切って実行する。
#
#   sh play-bench.sh OUTDIR [IDLE_S] [PLAY_S]     既定は 600 秒と 1800 秒
#
# 前半は Bluetooth 接続のまま無音（再生なし）、後半は小さな雑音を流し続ける。
# 前提：pair.sh で接続済み。イヤフォンはケースから出したままにする。
set -u
OUT=$1
IDLE=${2:-600}
PLAY=${3:-1800}
HERE=$(cd "$(dirname "$0")" && pwd)
SAMPLE=$HERE/../idle-sample.sh            # リポジトリの中の配置（tools/bt/ の隣）
[ -f "$SAMPLE" ] || SAMPLE=$HERE/../tools/idle-sample.sh   # Zero W の ~/zm/bt/ の配置
addr=$(cat "$HOME/zm/bt/address")
mkdir -p "$OUT"
cd "$OUT"

# 10 秒の小さな雑音（振幅 ±40、16 bit ステレオ 44.1 kHz の生の標本）
python3 - <<'PY'
import os, struct
n = 44100 * 10 * 2
r = os.urandom(n)
open("noise.raw", "wb").write(struct.pack("<%dh" % n, *[b % 81 - 40 for b in r]))
PY

cpu() { # 名前 秒（utime+stime）
    for c in bluealsa bluetoothd aplay python3; do
        for p in $(pgrep -x "$c"); do
            awk -v c="$c" -v p="$p" -v hz="$(getconf CLK_TCK)" '{printf "%s\t%s\t%.2f\n", c, p, ($14 + $15) / hz}' "/proc/$p/stat" 2>/dev/null
        done
    done
}
mark() { date -u +"%FT%T $1" >>times.txt; }
state() { bluetoothctl info "$addr" | grep -c "Connected: yes"; }

: >times.txt
sleep 30
mark "idle-start connected=$(state)"
cpu >cpu-idle0.tsv
sh "$SAMPLE" bt-idle "$IDLE" >idle.tsv
cpu >cpu-idle1.tsv
mark "idle-end connected=$(state)"

mark "play-start"
(while cat noise.raw; do :; done 2>/dev/null |
    aplay -t raw -f cd -d "$PLAY" -D "bluealsa:DEV=$addr,PROFILE=a2dp" - 2>&1 |
    grep -a -i -E "underrun|xrun|error:" | head -200 >aplay-problems.txt) &
job=$!
sleep 30
mark "sample-start connected=$(state)"
cpu >cpu-play0.tsv
sh "$SAMPLE" bt-play $((PLAY - 90)) >play.tsv
cpu >cpu-play1.tsv
mark "sample-end connected=$(state)"
vcgencmd get_throttled >after.txt
vcgencmd measure_temp >>after.txt
wait "$job"
mark "play-end connected=$(state)"
rm -f noise.raw
mark done
