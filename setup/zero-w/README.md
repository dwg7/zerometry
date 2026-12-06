# Zero W のセットアップ（ヘッドレス）

本番機 Raspberry Pi Zero W を、白紙の microSD カードから立ち上げる手順と、
その手順に至った実測の記録。ホスト（カードを書く側）は macOS で確認した。

- 画面とキーボードは使わない。最初から最後まで SSH で扱う
- 接続経路は 2 本：**Wi-Fi**（家の LAN）と **USB 直結**（USB ガジェット、
  CDC-NCM）
- 秘密（ログインパスワード、Wi-Fi のパスフレーズ）はこのリポジトリに
  置かない。スクリプトは実行時に受け取る

## OS の選定

**Raspberry Pi OS Lite（Debian 13 trixie）32 ビット armhf、2026-10-06 版**
（`2026-10-06-raspios-trixie-armhf-lite.img.xz`）。

- Zero W の SoC（BCM2835、ARM1176）は ARMv6。arm64 版は動かず、
  armhf 版だけが選べる
- 画面を使わないので Lite（デスクトップなし）。起動先は
  `multi-user.target`
- このイメージは初回設定に cloud-init（NoCloud。boot パーティションの
  `user-data` / `meta-data` / `network-config` を読む）を使い、
  ネットワークは NetworkManager が持つ。mDNS（avahi）と
  `rpi-usb-gadget` も最初から入っている（イメージの `.info` で確認）

## 決めたこと

| 項目 | 値 | 理由 |
|---|---|---|
| ホスト名 | `zerometry`（`zerometry.local`） | |
| ユーザー | `zerometry` | パスワードは SHA-512 のハッシュで書く |
| SSH | 公開鍵＋パスワード | 普段は鍵。パスワードは非常用 |
| 時刻帯 | UTC | 記録の鍵は iTOW＋週番号（design.md 4 節） |
| Wi-Fi の国 | JP | Zero W は 2.4 GHz のみ |
| USB の役割 | `dr_mode=otg` | 起動時に何が挿さっているかで役割が決まる |
| USB ガジェット | CDC-NCM（configfs） | ECM（g_ether）は macOS 相手に受信が止まった。後述 |
| USB の DHCP | アドレスだけ配る | ルータと DNS を配るとホストの通信を横取りする。後述 |

## ファイル

| ファイル | 役目 |
|---|---|
| `prepare-boot.sh` | boot パーティションに `user-data` / `meta-data` を書く。カーネルのコマンドラインに国コードを足す |
| `set-wifi.sh` | `network-config`（Wi-Fi）を書く。パスフレーズは伏せ字で入力する |
| `zerometry-usb-gadget` | configfs で NCM ガジェットを組み立てる（`start` / `stop`） |
| `zerometry-usb-gadget.service` | 上を起動時に動かす systemd ユニット |
| `95-zerometry-no-route.conf` | USB 側の dnsmasq に、ルータと DNS を配らせない |
| `99-zerometry-gnss.rules` | 受信機に `/dev/gnss-ublox7` を付ける udev ルール |
| `zerometry-logger.service` | ロガーの自動起動（手順はファイルの先頭） |
| `zerometry-marker.service` | イヤフォンの 2 回押しで「ここ」の印を残す（tools/zmark.py）。手順はファイルの先頭 |
| `zerometry-wifi-check`、`.service`、`.timer` | Wi-Fi が切れていたら 10 分ごとに接続を試みる（下） |

下の 3 つは `prepare-boot.sh` が cloud-init の `write_files` に埋め込むので、
カードへ個別にコピーする必要はない。

## 手順

### 1. イメージの取得と検証

```sh
B=https://downloads.raspberrypi.com/raspios_lite_armhf/images/raspios_lite_armhf-2026-10-06/2026-10-06-raspios-trixie-armhf-lite
curl -LO "$B.img.xz"
curl -LO "$B.img.xz.sha256"
shasum -a 256 -c 2026-10-06-raspios-trixie-armhf-lite.img.xz.sha256
```

### 2. カードへの書き込み

**ディスク番号は毎回確かめる。** 外付けディスクを消さないよう、サイズと
「Removable」で見分ける。

```sh
diskutil list physical
diskutil info diskN | grep -E 'Disk Size|Removable'
diskutil unmountDisk /dev/diskN
xz -dc 2026-10-06-raspios-trixie-armhf-lite.img.xz | sudo dd of=/dev/rdiskN bs=4m
diskutil mountDisk /dev/diskN        # bootfs が /Volumes/bootfs に出る
```

### 3. 初回設定（ユーザー、SSH、USB）

```sh
sh setup/zero-w/prepare-boot.sh /Volumes/bootfs [~/.ssh/id_ed25519.pub]
```

ログインパスワードを聞かれる（環境変数 `ZM_PASSWORD` でも渡せる）。
macOS 付属の LibreSSL は `passwd -6` を持たないので、Homebrew の OpenSSL 3
を使う（`OPENSSL=` で指定可）。

### 4. Wi-Fi

```sh
sh setup/zero-w/set-wifi.sh /Volumes/bootfs <SSID>
```

パスフレーズは伏せ字で入力する。画面にもログにも出ない。
SSID も、公開の場（この文書、issue、ログ）には書かない。公開されている
Wi-Fi の地図と照合すれば、居住地の推定に使えるため（AGENTS.md の
プライバシー規律）。

### 5. 初回起動

カードを Zero W に挿し、電源を入れる。初回は次が順に走り、最後に 1 回
自動で再起動する：パーティションの拡張 → SSH ホスト鍵の生成 →
cloud-init（ユーザー、Wi-Fi、USB ガジェット）→ 再起動。

実測（2026-11-28、モバイルバッテリー給電）：電源投入から Wi-Fi で
SSH が通るまで約 6 分、cloud-init の再起動を経て `cloud-init status` が
`done` になるまで約 11 分。

```sh
ssh zerometry@zerometry.local
cloud-init status --long
```

`extended_status: degraded done` と出るが、原因は
`cc_netplan_nm_patch` が見つからないという警告で、イメージを作った時点
（2026-10-06）のログにも同じものがある。この手順とは関係なく、害もない。

### 6. USB 直結

Zero W の**データ用 USB 端子**（中央寄り、「USB」）とホストを、
データ線のあるケーブルでつなぐ。**Zero W はホストの USB から給電する**
（下の「給電と USB の役割」）。

- Zero W が DHCP で `10.12.194.0/28` のアドレスを配る。Zero W 自身は
  `10.12.194.1`
- ホストには「zerometry USB NCM」というネットワークインタフェースが
  増える

```sh
ssh zerometry@10.12.194.1
```

## 実測の記録（2026-11-28）

機材：Raspberry Pi Zero W Rev 1.1、カーネル 6.18.50+rpt-rpi-v6、
ホストは macOS（Apple の DriverKit 製 USB イーサネットドライバ）、
micro-B ⇔ USB-C のケーブル。

### Wi-Fi 設定の流れ（trixie での世代）

Raspberry Pi OS の Wi-Fi 設定は、世代ごとに仕組みが違う：

| 世代 | 仕組み |
|---|---|
| Buster / Bullseye | `wpa_supplicant.conf` と dhcpcd |
| Bookworm | NetworkManager（Imager は `firstrun.sh` で設定） |
| **Trixie** | cloud-init → netplan → NetworkManager |

trixie では次の経路をたどった：

1. cloud-init が `network-config` を netplan の YAML に変える
2. NetworkManager が、それを
   `/etc/netplan/90-NM-<uuid>.yaml` に**書き直す**（元の
   `50-cloud-init.yaml` は残らない）
3. 起動のたびに netplan がそこから
   `/run/NetworkManager/system-connections/netplan-wlan0-<SSID>.nmconnection`
   を作る

書き直しの際、`network-config` に書いた **`regulatory-domain: JP` と
`optional: true` は落ちた**。国コードはカーネルのコマンドライン
（`cfg80211.ieee80211_regdom=JP`）にも書いてあるので、そちらで効いている
（`/sys/module/cfg80211/parameters/ieee80211_regdom` が `JP`）。
Raspberry Pi Imager がコマンドラインにも国コードを書くのは、この
ためだと思われる。dhcpcd は入っておらず、wpa_supplicant は
NetworkManager の下で動いている。

### 給電と USB の役割

| 給電 | ケーブル | 結果 |
|---|---|---|
| モバイルバッテリー（PWR IN） | データ端子 ⇔ ホスト | **ホストから見えない**（UDC は `not attached`） |
| ホストの USB だけ | データ端子 ⇔ ホスト | 列挙される。`dr_mode` が `peripheral` でも `otg` でも同じ |

バッテリーから給電していると、ホストにつないでも一度も列挙されなかった。
コントローラーはデバイスモードで VBUS も見えていた（GOTGCTL の B セッション
有効）のに、ホストからのバスリセットが来ていない。Zero W はデータ端子の
VBUS と基板の 5 V がつながっていると理解しており、その影響を疑っているが、
仕組みは確かめていない（仮説）。

運用上の結論：**USB 直結で使うときは、バッテリーを外してホストから給電
する。** Zero W を USB メモリのように扱う形になる——フィールドでは
受信機（センサー）側に挿して記録し、取り出しではホストに挿して降ろす。
`dr_mode=otg` なので、役割は電源を入れた時点で挿さっている相手で決まる。
ホスト給電では、抜けば Zero W の電源も落ちる。

### ECM が止まり、NCM で通った

`rpi-usb-gadget` が使う `g_ether`（CDC-ECM）では、リンクは上がったが
**ホスト → Zero W の方向だけが止まった**：

- Zero W → ホストは届く（Zero W の送信 265 に対しホストの受信 264）
- ホスト → Zero W は届かない（ホストの送信 130 に対し、Zero W の
  `usb0` の受信は 1 のまま）。ホストは DHCP でアドレスを得られず、
  169.254.x.x（自己割り当て）になった
- dwc2 の受信側エンドポイント（ep1out）は受信要求を積んだまま
  NAK を返し続けていた

同じケーブル、同じポート、同じカーネルで、configfs の **CDC-NCM** に
替えると、DHCP と SSH がすぐに通った。
SSH 越しの転送（暗号化込み）は 20 MiB で 3.8 秒（約 5 MiB/s）、ping の
往復は約 1.1 ms。ECM が止まる原因（カーネルの世代、macOS の ECM
ドライバとの相性）は突き止めていない。

### USB の DHCP がホストの通信を横取りする

`rpi-usb-gadget` の共有モード（NetworkManager の `ipv4.method shared`）は、
ホストへ DHCP でアドレスと一緒に**ルータ（10.12.194.1）と DNS** も配る。
macOS はこれをデフォルトルートの候補に加え、サービス順によっては
**ホスト自身のインターネット通信が Zero W 経由になる**。Zero W は
ホストの外向き通信を中継する役ではないので、`95-zerometry-no-route.conf`
でアドレスだけを配るようにした。設定後、ホストのデフォルトルートは
Wi-Fi 側だけに戻った。

なお、名前 `zerometry.local` は Wi-Fi 側で解決される（mDNS）。USB 直結で
確実に入るには `10.12.194.1` を直接使う。ルーティングは衝突しない
（Wi-Fi は家の LAN のサブネット、USB は 10.12.194.0/28 で、重ならない）。

## Wi-Fi の接続確認（10 分ごと）

2026-12-05、屋外から帰ったあと Wi-Fi に戻らなかった（原因は未確定、
documents/zero-w-factsheet.md）。起動の 5 分後から 10 分ごとに確かめ、
切れていれば `nmcli device connect` を試みる。

```sh
sudo install -m 0755 setup/zero-w/zerometry-wifi-check /usr/local/sbin/
sudo install -m 0644 setup/zero-w/zerometry-wifi-check.service setup/zero-w/zerometry-wifi-check.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now zerometry-wifi-check.timer
```

- 記録は `/var/lib/zerometry-wifi/wifi.log`（root だけが読める）。状態が
  変わったときだけ書く。切れたと気づいたときは NetworkManager の直近の
  記録も写す。**接続先の名前を含むので公開しない**
- Wi-Fi を切っておきたいときは `nmcli radio wifi off`（この確認も何も
  しない）。`device disconnect` は次の確認でつなぎ直される

## 未確認

- 新しいカードで `prepare-boot.sh` を通しで流したときの USB 部分
  （NCM ユニットの `write_files` と `runcmd`）。今回の機体には同じ手順を
  手で当てて確認した
- OTG アダプタで受信機をつないだときのホスト役（`dr_mode=otg`）
- バッテリー給電でガジェットが列挙されない仕組み

## 参考

- `rpi-usb-gadget` 1.0.6：NetworkManager のプロファイル
  「USB Gadget (shared)」「USB Gadget (client)」と ICS の見張り役
  （`rpi-usb-gadget-ics.service`）を作る。`rpi-usb-gadget status` は
  `/etc/modules-load.d/usb-gadget.conf` の有無で判定するため、この手順の
  後は "off" と表示されるが、ガジェットは `zerometry-usb-gadget.service`
  が動かしている
