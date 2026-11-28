#!/usr/bin/env python3
"""実機の受信記録から、位置・高さ・速度を合成値に置き換えたテスト用データを作る。

使い方（生ログのある機械の上で実行する。生ログは持ち出さない）:
    python3 -I make_navpvt_fixture.py LOG OUTDIR NAME HH:MM:SS HH:MM:SS [NAME HH:MM:SS HH:MM:SS ...]

LOG は kikicom 側の調査用ロガー（ubxlib.py）の記録で、1 行 1 件:
    <unix 時刻> RX <UBX 名> len=<n> <本文の 16 進>     受信した UBX
    <unix 時刻> NMEA <文>                              受信した NMEA（行末の CRLF は省かれている）
    <unix 時刻> TX <種類> <UBX 名> payload=<16 進> frame=<16 進> # <目的>   送ったもの
時刻の範囲（ホストの現地時刻）ごとに、OUTDIR に次を書く:
    NAME.ubx          受信したバイト列（UBX と NMEA を受信順に連結。UBX のチェックサムは置き換え後に再計算）
    NAME-arrival.tsv  受信 1 件 1 行: 到着時刻（最初の受信からの ms、単調増加）、バイト位置、長さ、種類
    NAME-sent.tsv     ホストが送ったもの: 時刻（同じ起点の ms）、種類、メッセージ、本文
    NAME-pvt.tsv      NAV-PVT の読み解き（時刻とフラグ。位置の列はない）

置き換えの規則:
- NAV-PVT の lon・lat・height・hMSL（24〜39 バイト目）:
  - 0 は 0 のまま（電源投入直後、受信機は位置を 0 で埋める）
  - 測位の近く（記録全体の gnssFixOK のエポックの中央値から 100 km 未満）: 合成の基準点 ANCHOR に
    中央値からの差を足す。揺れ方は本物のまま、場所と高さだけ動く
  - 測位なしの遠い推定値（1,000 km 以上。hAcc は「不明」）: 合成の基準点 FAR_ANCHOR に、その中で
    最も多い値からの差を足す。値の跳び方は残すが、元の値は残さない
  - 100〜1,000 km の値は規則が想定していないので止まる
- NAV-PVT の velN・velE・velD・gSpeed・headMot（48〜67 バイト目）: 0
- それ以外の欄（時刻、フラグ、tAcc、hAcc、vAcc、numSV、sAcc、headAcc、pDOP、予約欄）は受信機が出したまま
- NAV-SVINFO: 各衛星の仰角・方位を 0（衛星の並びから場所が絞れるため）
- NMEA: GSV の仰角・方位を空にする。GGA・RMC・GLL・VTG に位置・速度が入っていたら止まる（規則が未定義）
- 位置を含むその他の UBX（NAV-POSLLH・NAV-POSECEF・NAV-SOL・NAV-VEL* など）が来たら止まる

最後に、書いた .ubx を読み直し、NAV-PVT の位置が元の位置から 300 km 以内のもの、元の値が
そのまま残ったもの、チェックサムが合わないものが 0 件であることを確かめる。元の位置は表示しない。
"""
import calendar, math, os, statistics, struct, sys, time
from collections import Counter

ANCHOR = (135.0, 35.0, 100.0, 60.0)        # lon, lat [deg], height, hMSL [m]: 合成の値
FAR_ANCHOR = (150.0, 20.0, 500.0, 460.0)   # 測位なしの遠い推定値の置き場（合成の値）
NEAR_KM, FAR_KM, CHECK_KM = 100.0, 1000.0, 300.0

UBX_ID = {  # 受け入れる UBX（位置を含まないもの、または上の規則で置き換えるもの）
    "NAV-PVT": (0x01, 0x07), "NAV-STATUS": (0x01, 0x03), "NAV-DOP": (0x01, 0x04),
    "NAV-TIMEGPS": (0x01, 0x20), "NAV-TIMEUTC": (0x01, 0x21), "NAV-CLOCK": (0x01, 0x22),
    "NAV-SVINFO": (0x01, 0x30), "ACK-NAK": (0x05, 0x00), "ACK-ACK": (0x05, 0x01),
    "INF-ERROR": (0x04, 0x00), "INF-WARNING": (0x04, 0x01), "INF-NOTICE": (0x04, 0x02),
    "INF-TEST": (0x04, 0x03), "INF-DEBUG": (0x04, 0x04),
    "MON-HW": (0x0A, 0x09), "MON-TXBUF": (0x0A, 0x08), "MON-VER": (0x0A, 0x04),
    "CFG-PRT": (0x06, 0x00), "CFG-MSG": (0x06, 0x01), "CFG-RATE": (0x06, 0x08),
    "CFG-INF": (0x06, 0x02), "CFG-RXM": (0x06, 0x11), "CFG-PM2": (0x06, 0x3B),
}


def km(lon, lat, rlon, rlat):
    return math.hypot((lat - rlat) * 1e-7 * 111.2,
                      (lon - rlon) * 1e-7 * 111.2 * math.cos(math.radians(rlat * 1e-7)))


def ubx(cls, mid, payload):
    body = bytes([cls, mid]) + struct.pack("<H", len(payload)) + payload
    a = b = 0
    for x in body:
        a = (a + x) & 0xFF; b = (b + a) & 0xFF
    return b"\xb5\x62" + body + bytes([a, b])


def nmea(sentence):
    """'$...*hh' の本文から、チェックサムを付け直した 1 行（CRLF 付き）を作る。"""
    body = sentence[1:].split("*")[0]
    ck = 0
    for ch in body.encode():
        ck ^= ch
    return f"${body}*{ck:02X}\r\n".encode()


def read_log(path):
    for line in open(path, encoding="utf-8", errors="replace"):
        p = line.rstrip("\n").split(" ", 3)
        if len(p) < 3:
            continue
        try:
            t = float(p[0])
        except ValueError:
            continue
        if p[1] == "RX" and len(p) == 4 and not p[2].startswith("BAD"):
            rest = p[3].split()
            yield t, "RX", p[2], bytes.fromhex(rest[1]) if len(rest) > 1 else b""
        elif p[1] == "NMEA":
            yield t, "NMEA", None, " ".join(p[2:])
        elif p[1] == "TX" and len(p) == 4:
            yield t, "TX", p[2], p[3]


def sanitize_nmea(s, where):
    f = s.split("*")[0].split(",")
    kind = f[0][3:]
    if kind == "GSV":
        for k in range(4, len(f), 4):          # 衛星ごとに PRN, 仰角, 方位, C/N0
            if k + 2 < len(f):
                f[k + 1] = ""; f[k + 2] = ""
        return ",".join(f)
    pos = {"GGA": (2, 4, 9), "RMC": (3, 5, 7), "GLL": (1, 3), "VTG": (1, 5, 7)}.get(kind, ())
    if any(i < len(f) and f[i] for i in pos):
        sys.exit(f"{where}: NMEA {kind} has position/speed; rule undefined")
    return s.split("*")[0]


def main():
    log, out = sys.argv[1], sys.argv[2]
    wins = [(sys.argv[i], sys.argv[i + 1], sys.argv[i + 2]) for i in range(3, len(sys.argv), 3)]
    pvts = [b for _, k, n, b in read_log(log) if k == "RX" and n == "NAV-PVT" and len(b) == 84]
    fix = [struct.unpack_from("<iiii", b, 24) for b in pvts if b[21] & 1]
    ref = [round(statistics.median(x[k] for x in fix)) for k in range(4)]
    far = Counter(struct.unpack_from("<iiii", b, 24) for b in pvts
                  if any(struct.unpack_from("<ii", b, 24))
                  and km(*struct.unpack_from("<ii", b, 24), ref[0], ref[1]) >= FAR_KM)
    fref = far.most_common(1)[0][0] if far else None
    scale = (1e7, 1e7, 1e3, 1e3)
    anchor = [round(ANCHOR[k] * scale[k]) for k in range(4)]
    fanchor = [round(FAR_ANCHOR[k] * scale[k]) for k in range(4)]
    originals = {struct.unpack_from("<ii", b, 24) for b in pvts} - {(0, 0)}
    os.makedirs(out, exist_ok=True)

    for name, t0s, t1s in wins:
        sel = [r for r in read_log(log) if t0s <= time.strftime("%H:%M:%S", time.localtime(r[0])) < t1s]
        rx = [r for r in sel if r[1] in ("RX", "NMEA")]
        t0 = rx[0][0]
        fu = open(os.path.join(out, name + ".ubx"), "wb")
        fa = open(os.path.join(out, name + "-arrival.tsv"), "w")
        fs = open(os.path.join(out, name + "-sent.tsv"), "w")
        fp = open(os.path.join(out, name + "-pvt.tsv"), "w")
        fa.write("i\tt_ms\toffset\tlen\tkind\n")
        fs.write("t_ms\tkind\tmessage\tpayload_hex\tpurpose\n")
        fp.write("i\tt_ms\thost_minus_utc_ms\titow\tutc\tvalidDate\tvalidTime\tfullyResolved\t"
                 "gnssFixOK\tfixType\tnumSV\ttAcc_ns\thAcc_m\tpos_rule\n")
        off = i = 0; last_ms = 0; counts = Counter()
        for t, kind, nm, data in sel:
            ms = max(last_ms, round((t - t0) * 1000))
            if kind == "TX":
                what, rest = data.split(" ", 1) if " " in data else (data, "")
                pl = next((w[8:] for w in rest.split("#")[0].split() if w.startswith("payload=")), "")
                why = rest.split("# ", 1)[1] if "# " in rest else ""
                fs.write(f"{ms}\t{nm}\t{what}\t{pl}\t{why}\n")
                continue
            last_ms = ms
            if kind == "NMEA":
                frame = nmea(sanitize_nmea(data, f"{name} #{i}")); label = "NMEA " + data[1:6]
            else:
                if nm not in UBX_ID:
                    sys.exit(f"{name} #{i}: UBX {nm} not in the allow list; rule undefined")
                p = bytearray(data); rule = ""
                if nm == "NAV-PVT":
                    pos = struct.unpack_from("<iiii", p, 24)
                    if not any(pos[:2]):
                        new, rule = list(pos), "zero"
                    else:
                        d = km(pos[0], pos[1], ref[0], ref[1])
                        if d < NEAR_KM:
                            new, rule = [anchor[k] + pos[k] - ref[k] for k in range(4)], "near"
                        elif d >= FAR_KM:
                            new, rule = [fanchor[k] + pos[k] - fref[k] for k in range(4)], "far"
                        else:
                            sys.exit(f"{name} #{i}: position {d:.0f} km from fix median; rule undefined")
                    struct.pack_into("<iiii", p, 24, *new)
                    struct.pack_into("<iiiii", p, 48, 0, 0, 0, 0, 0)
                    itow, yr, mo, dy, hh, mi, ss, valid = struct.unpack_from("<IHBBBBBB", p, 0)
                    tacc, nano = struct.unpack_from("<Ii", p, 12)
                    hacc, = struct.unpack_from("<I", p, 40)
                    hm = (t - calendar.timegm((yr, mo, dy, hh, mi, ss, 0, 0, 0)) - nano * 1e-9) * 1e3 \
                        if 1980 <= yr <= 2100 and 1 <= mo <= 12 and 1 <= dy <= 31 else float("nan")
                    fp.write(f"{i}\t{ms}\t{hm:.1f}\t{itow}\t{yr:04d}-{mo:02d}-{dy:02d}T{hh:02d}:{mi:02d}:{ss:02d}\t"
                             f"{valid & 1}\t{valid >> 1 & 1}\t{valid >> 2 & 1}\t{p[21] & 1}\t{p[20]}\t{p[23]}\t"
                             f"{tacc}\t{'unknown' if hacc == 0xFFFFFFFF else f'{hacc / 1e3:.1f}'}\t{rule}\n")
                elif nm == "NAV-SVINFO":
                    for k in range(8, len(p), 12):
                        p[k + 5] = 0; struct.pack_into("<h", p, k + 6, 0)
                frame = ubx(*UBX_ID[nm], bytes(p)); label = nm
            fu.write(frame)
            fa.write(f"{i}\t{ms}\t{off}\t{len(frame)}\t{label}\n")
            off += len(frame); i += 1; counts[label.split(",")[0]] += 1
        for f in (fu, fa, fs, fp):
            f.close()
        print(name, i, "received", dict(counts))

    # 読み直して確かめる
    bad = 0
    for name, _, _ in wins:
        d = open(os.path.join(out, name + ".ubx"), "rb").read()
        j = 0
        while (j := d.find(b"\xb5\x62", j)) >= 0 and j + 8 <= len(d):
            cls, mid, ln = d[j + 2], d[j + 3], struct.unpack_from("<H", d, j + 4)[0]
            fr = d[j:j + 8 + ln]
            if ubx(cls, mid, fr[6:6 + ln]) != fr:
                bad += 1
            if (cls, mid) == (0x01, 0x07):
                lon, lat = struct.unpack_from("<ii", fr, 6 + 24)
                if (lon or lat) and (km(lon, lat, ref[0], ref[1]) < CHECK_KM or (lon, lat) in originals):
                    bad += 1
            j += 8 + ln
    print("check: bad frames (checksum, near the real position, or original value):", bad)
    if bad:
        sys.exit(1)


if __name__ == "__main__":
    main()
