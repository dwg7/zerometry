#!/bin/sh
# Zero W の記録を、リポジトリの外の非公開の場所へ回収して確かめ、日報を作る。
#
#   sh tools/offload.sh [--stop] [HOST]
#
#   HOST     既定は zerometry@zerometry.local
#   --stop   ロガーを止めて RAM の分も書き出させてから写し、また起こす。
#            付けなければ止めずに写す（直近の最大 5 分は含まれない）
#
# 保存先は ${ZM_ARCHIVE:-$HOME/zerometry-archive}/YYYY-MM-DD-HHMM。
# Zero W の上のファイルは、何も消さない。
# 位置を含むので、保存先をリポジトリの中にしてはいけない。
set -eu
STOP=0
[ "${1:-}" = --stop ] && { STOP=1; shift; }
HOST=${1:-zerometry@zerometry.local}
BASE=${ZM_ARCHIVE:-$HOME/zerometry-archive}
DEST=$BASE/$(date +%Y-%m-%d-%H%M)
HERE=$(cd "$(dirname "$0")" && pwd)

umask 077
mkdir -p "$DEST"
if git -C "$DEST" rev-parse >/dev/null 2>&1; then
    echo "保存先が git のリポジトリの中です: $DEST" >&2
    rmdir "$DEST"
    exit 1
fi
run() { ssh -o ConnectTimeout=20 "$HOST" "$@"; }

# 止めたロガーは必ず起こす。起こせなければ、大きく知らせて失敗で終わる
# （Restart=always は、手で止めたサービスを起こさない）
restart_logger() {
    status=$?
    trap - EXIT
    for try in 1 2 3; do
        if run 'sudo -n systemctl start zerometry-logger && systemctl is-active --quiet zerometry-logger'; then
            echo "ロガーを起こしました"
            exit "$status"
        fi
        [ "$try" = 3 ] || sleep 5
    done
    echo "!!! ロガーを起こせませんでした。記録が止まったままかもしれません。" >&2
    echo "!!! 出かける前に起こしてください: ssh $HOST sudo systemctl start zerometry-logger" >&2
    exit 1
}

if [ "$STOP" = 1 ]; then
    # 停止の途中で切れても起こせるように、罠は停止の前に置く
    trap restart_logger EXIT
    trap 'exit 130' HUP INT TERM
    run 'sudo -n systemctl stop zerometry-logger'
fi

run 'cd /var/lib && find zerometry -type f | sort | xargs sha256sum' >"$DEST/sha256.device"
# 動いているロガーが書き足すと tar は 1 で終わることがある。中身は下で照合する
run 'tar -C /var/lib -cf - zerometry || [ $? -eq 1 ]' | tar -C "$DEST" -xpf -

bad=$(cd "$DEST" && shasum -a 256 -c sha256.device 2>/dev/null | grep -v ': OK$' | sed 's/: FAILED.*$//' || true)
total=$(wc -l <"$DEST/sha256.device" | tr -d ' ')
if [ -n "$bad" ]; then
    # 止めていないときに食い違ってよいのは、いちばん新しい起動の、最後の区切り・状態・印だけ。
    # 受信機なしで起動した回は区切りがないので、起動番号は全ファイルから取る
    newest=$(awk '{print $2}' "$DEST/sha256.device" | grep -E 'b[0-9]+-s[0-9]+\.ubx$' | sort | tail -1)
    boot=$(awk '{print $2}' "$DEST/sha256.device" | sed -nE 's/^(.*b[0-9]+)-.*$/\1/p' | sort | tail -1)
    unexpected=$(echo "$bad" | grep -vxF -e "$newest" -e "$boot-state.jsonl" -e "$boot-marks.jsonl" || true)
    if [ "$STOP" = 1 ] || [ -n "$unexpected" ]; then
        echo "照合できないファイルがあります:" >&2
        echo "$bad" >&2
        exit 1
    fi
    echo "照合: $total 件のうち、書き込み中の分を除いて一致"
else
    echo "照合: $total 件すべて一致"
fi
python3 -I "$HERE/daily_report.py" "$DEST" --out "$DEST/report.md"
echo "保存先: $DEST"
