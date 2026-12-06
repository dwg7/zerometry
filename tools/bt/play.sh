#!/bin/sh
# ペアリングしたイヤフォンで音声ファイル（WAV）を鳴らす。Zero W の上で実行する。
#
#   sh play.sh [FILE.wav]           既定は ~/zm/bt/beep.wav
set -eu
addr=$(cat "$HOME/zm/bt/address")
f=${1:-$HOME/zm/bt/beep.wav}
bluetoothctl info "$addr" | grep -q "Connected: yes" || bluetoothctl --timeout 15 connect "$addr" >/dev/null 2>&1 || true
exec timeout 30 aplay -q -D "bluealsa:DEV=$addr,PROFILE=a2dp" "$f"
