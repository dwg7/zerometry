#!/usr/bin/env python3
"""表現の比較：絶対値／整数差分／キーフレーム付き差分（±zstd）。

NAV-PVT レコードの列（navpvt.parse_stream の出力）を受け取り、核となる
6 フィールド（iTOW, lon, lat, hMSL, gSpeed, headMot）を 3 方式で
符号化してバイト数を比べる。lon/lat は受信機の時点で 1e-7 度の整数
（＝量子化済み）なので、差分は整数の差分であり誤差は蓄積しない。

比べるのはこの 6 フィールドだけである。gnssFixOK、fixType、validDate／
validTime／fullyResolved、GPS の週番号、精度の欄などは含まない。この
サイズ比較だけでは、完全な記録形式や保存の正本は選べない。

必要なもの: Python 3 と zstandard パッケージ。どちらかの方法で入れる:
    sudo apt install python3-zstandard          # Raspberry Pi OS / Debian
    python3 -m venv .venv && .venv/bin/pip install zstandard
    （venv の場合は .venv/bin/python tools/compare_expressions.py で実行）

使い方:
    python3 compare_expressions.py            # 合成フィクスチャで実行
    python3 compare_expressions.py log.ubx    # 実ログ（.ubx 生バイト列）

合成フィクスチャは実在の場所ではない座標で生成したテストデータであり、
実測ではない（AGENTS.md のフィクスチャ規律）。
"""
import math
import random
import struct
import sys

from navpvt import parse_stream

FIELDS = ("iTOW", "lon", "lat", "hMSL", "gSpeed", "headMot")
KEYFRAME_EVERY = 60  # キーフレーム間隔（エポック数）
_ABS = struct.Struct("<Iiiiii")  # iTOW は U4、他は I4


def encode_absolute(records):
    return b"".join(_ABS.pack(*(r[f] for f in FIELDS)) for r in records)


def _zz(n):
    return (n << 1) if n >= 0 else ((-n << 1) - 1)


def _varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _delta_stream(records, keyframe_every=None):
    out = bytearray()
    prev = None
    for i, r in enumerate(records):
        if prev is None or (keyframe_every and i % keyframe_every == 0):
            out += _ABS.pack(*(r[f] for f in FIELDS))
        else:
            for f in FIELDS:
                out += _varint(_zz(r[f] - prev[f]))
        prev = r
    return bytes(out)


def encode_delta(records):
    return _delta_stream(records)


def encode_keyframe(records):
    return _delta_stream(records, keyframe_every=KEYFRAME_EVERY)


def _unzz(n):
    return (n >> 1) if n % 2 == 0 else -((n >> 1) + 1)


def decode_delta(data, count, keyframe_every=None):
    """検証用デコーダ：整数差分が可逆（誤差蓄積なし）であることを確かめる。"""
    records = []
    pos = 0
    prev = None
    for i in range(count):
        if prev is None or (keyframe_every and i % keyframe_every == 0):
            vals = _ABS.unpack_from(data, pos)
            pos += _ABS.size
        else:
            vals = []
            for f in FIELDS:
                shift = val = 0
                while True:
                    b = data[pos]
                    pos += 1
                    val |= (b & 0x7F) << shift
                    shift += 7
                    if not (b & 0x80):
                        break
                vals.append(prev[f] + _unzz(val))
            vals = tuple(vals)
        prev = dict(zip(FIELDS, vals))
        records.append(prev)
    return records


def synthetic_fixture(n=3600, seed=42):
    """合成の徒歩トラック（1 Hz × 1 時間）。実在の場所ではない。

    歩行（1.4 m/s、方向転換あり）→ 静止 10 分 → 歩行、に GNSS らしい
    位置ノイズ（σ≈2.5 m）を載せたもの。
    """
    rng = random.Random(seed)
    lat0, lon0 = 35.0000000, 135.0000000  # 合成の原点
    lat, lon = lat0, lon0
    heading = 0.0  # deg, 北=0
    hmsl = 30000  # mm
    records = []
    for i in range(n):
        if 1500 <= i < 2100:
            speed = 0.0  # 静止区間
        else:
            speed = 1.4
            if i % 300 == 0 and i > 0:
                heading = (heading + rng.choice((90, -90, 180))) % 360
        step = speed * 1.0  # 1 秒分
        lat += step * math.cos(math.radians(heading)) / 111320.0
        lon += step * math.sin(math.radians(heading)) / \
            (111320.0 * math.cos(math.radians(lat)))
        hmsl += rng.choice((-20, 0, 0, 20)) if speed else 0
        nlat = lat + rng.gauss(0, 2.5) / 111320.0
        nlon = lon + rng.gauss(0, 2.5) / \
            (111320.0 * math.cos(math.radians(lat)))
        records.append({
            "iTOW": 1000 * (i + 1),
            "lon": round(nlon * 1e7),
            "lat": round(nlat * 1e7),
            "hMSL": hmsl + round(rng.gauss(0, 1500)),
            "gSpeed": round(speed * 1000 + rng.gauss(0, 300)) if speed
                      else abs(round(rng.gauss(0, 300))),
            "headMot": round(heading * 1e5 + rng.gauss(0, 5e5)) % 36000000
                      if speed else 0,
        })
    return records


def _zstandard():
    try:
        import zstandard
    except ImportError:
        sys.exit("zstandard パッケージがありません。次のどちらかで入れてください:\n"
                 "  sudo apt install python3-zstandard\n"
                 "  python3 -m venv .venv && .venv/bin/pip install zstandard")
    return zstandard


def report(records, label):
    n = len(records)
    if n == 0:
        sys.exit(f"{label}: NAV-PVT（84 バイト版）のレコードが 0 件なので比較できません。"
                 "入力が UBX の生バイト列か、チェックサムの合う NAV-PVT を含むかを"
                 "確かめてください。")
    zstd = _zstandard().ZstdCompressor(level=19)
    print(f"== {label}: {n} エポック"
          f"（件数を 1 Hz とみなした換算で {n / 3600:.2f} 時間分。実経過時間ではない）")
    print(f"比較対象は 6 フィールドのみ: {', '.join(FIELDS)}")
    print("対象外: gnssFixOK、fixType、validDate／validTime／fullyResolved、GPS 週番号、"
          "精度の欄など。\n参考の UBX 生は全フィールドを含むので中身は同じではない。"
          "この比較だけで記録形式や保存の正本は選べない。")
    print(f"{'方式':<28}{'そのまま':>12}{'zstd':>12}   (バイト/エポック, zstd)")
    baselines = [
        ("参考: UBX 生 (NAV-PVT 枠込み)", n * 92, None),
        ("A 絶対値 (24 B 固定)", None, None),
        ("B 整数差分", None, None),
        (f"C キーフレーム (毎 {KEYFRAME_EVERY})", None, None),
    ]
    encoders = [None, encode_absolute, encode_delta, encode_keyframe]
    for (name, fixed, _), enc in zip(baselines, encoders):
        if enc is None:
            print(f"{name:<28}{fixed:>12} {'—':>12}   ({fixed / n:.1f})")
            continue
        raw = enc(records)
        comp = zstd.compress(raw)
        print(f"{name:<28}{len(raw):>12}{len(comp):>12}   ({len(comp) / n:.2f})")
    # 可逆性の検証
    src = [tuple(r[f] for f in FIELDS) for r in records]
    for enc_name, kf in (("B", None), ("C", KEYFRAME_EVERY)):
        dec = decode_delta(
            encode_delta(records) if kf is None
            else encode_keyframe(records), n, keyframe_every=kf)
        assert [tuple(d[f] for f in FIELDS) for d in dec] == src, enc_name
    print("検証: B・C とも復号して元の整数列と完全一致（誤差蓄積なし）")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        recs = parse_stream(open(sys.argv[1], "rb").read())
        report(recs, f"実ログ {sys.argv[1]}")
    else:
        report(synthetic_fixture(), "合成フィクスチャ（実測ではない）")
