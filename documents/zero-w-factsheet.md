# Zero W ファクトシート(1) — 省電力機能の棚卸し

Claude Code による実機調査（2026-11-28）。対象は本番機
Raspberry Pi Zero W Rev 1.1（BCM2835、ARMv6）、Raspberry Pi OS Lite
trixie armhf 2026-10-06、カーネル 6.18.50+rpt-rpi-v6。セットアップは
setup/zero-w/README.md の通り。測定時は Wi-Fi 接続中、受信機は未接続。

調べ方は tools/power-probe.sh（読むだけで何も変えない）。ここに書く値は
すべて**実測**。消費電流はまだ測っていない（電流計なし）。

## 問い

宇宙機のように「寝て、割り込みで起きる」省電力が Zero W にあるか。

## 結果

| 機能 | 結果 |
|---|---|
| CPU のアイドル状態（cpuidle） | **WFI だけ**。それより深い状態はない |
| DVFS（cpufreq） | **あり**。ドライバは cpufreq-dt、段は 700／800／900／1000 MHz、既定のガバナは ondemand（ほかに conservative／userspace／powersave／performance）。コア電圧は 1.35 V、コア（VPU）は 400 MHz |
| システムのスリープ | **なし**。`/sys/power/state` が空で、suspend-to-RAM はもちろん s2idle（freeze）もない |
| 電源ドメイン | 使っていないものは既に落ちている：HDMI、V3D、H.264、ISP、カメラ、DSI など。USB だけが on |
| ハードウェア watchdog | **あり**。BCM2835 Watchdog timer、`/dev/watchdog0`、タイムアウト 60 秒 |
| 電力の自己計測 | **なし**。PMIC のテレメトリがない。`vcgencmd` で見えるのは電圧の設定値、温度、スロットリングの有無だけ |
| 無線 | Bluetooth はソフトブロック済み（`bluetooth.service` 自体は動いている）。Wi-Fi は使用中 |
| 割り込み | 約 51 回/秒（アイドル、Wi-Fi 接続中、5 秒平均） |

起動から約 3 分（計 196 秒分）の `time_in_state` は 1000 MHz が 91%。起動直後の負荷が
大きいためで、アイドル時の分布は別に取る。

## 設計への含意

- **「寝て、起きる」はできない。** 待機電力を下げる手段は、
  (a) クロックと電圧（DVFS）、(b) 使わない機器を止める（Wi-Fi、
  Bluetooth、常駐サービス）、(c) 起きる回数を減らす（blocking I/O、
  まとめ書き、割り込みとタイマーの削減）の 3 つに限られる
- watchdog はある。設計の「状態とフィードバック」に、セーフモード
  （固まったら再起動して冪等な設定からやり直す）として組み込める
- 電力は外から測るしかない。baseline-survey.md 2 節の USB 電流計が要る

## 次に測ること

1. アイドル時の `time_in_state` と割り込み数（ondemand のまま／
   powersave 固定）
2. Wi-Fi・Bluetooth を止めたときの割り込み数の変化
3. 電流計が入ったら、上の各段の電流（Δ mA）
