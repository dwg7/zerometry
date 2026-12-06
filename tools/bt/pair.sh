#!/bin/sh
# 名前が一致する Bluetooth イヤフォンを探して、ペアリング・信頼・接続する。
# Zero W の上で実行する。イヤフォンはペアリング待ちにしておく。
#
#   sh pair.sh [NAME] [SECONDS]      NAME の既定は M159、探す時間は 30 秒
#
# 周りの他の機器の名前やアドレスは表示しない。アドレスは機器の識別子なので、
# 公開するものに入れない（保存先は ~/zm/bt/address）。
set -eu
NAME=${1:-M159}
SECS=${2:-30}
DIR=$HOME/zm/bt
mkdir -p "$DIR"

find_addr() { bluetoothctl devices | awk -v n="$NAME" '$1 == "Device" { a = $2; $1 = ""; $2 = ""; sub(/^ +/, ""); if ($0 == n) { print a; exit } }'; }

bluetoothctl power on >/dev/null
bluetoothctl --timeout "$SECS" scan bredr >/dev/null 2>&1 || true
addr=$(find_addr)
if [ -z "$addr" ]; then
    echo "「$NAME」が見つかりません。ペアリング待ちか、他の機器につながっていないかを確かめてください" >&2
    exit 1
fi
echo "「$NAME」を見つけました"
bluetoothctl pairable on >/dev/null
bluetoothctl --agent NoInputNoOutput --timeout 30 pair "$addr" 2>&1 | grep -E "successful|Failed|AlreadyExists" || true
bluetoothctl trust "$addr" >/dev/null
bluetoothctl --timeout 20 connect "$addr" 2>&1 | grep -E "successful|Failed" || true
bluetoothctl pairable off >/dev/null
sleep 3
bluetoothctl info "$addr" | grep -E "Paired|Bonded|Trusted|Connected|Battery|UUID" | sed 's/^\s*//'
bluetoothctl info "$addr" | grep -q "Connected: yes"
echo "$addr" >"$DIR/address"
