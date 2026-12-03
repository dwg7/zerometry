#!/usr/bin/env python3
"""UBX NAV-PVT (84 バイト版, protocol 14) パーサ。

生のバイト列（ファイル）から UBX フレームを走査し、NAV-PVT を辞書の
列として返す。NMEA テキストや $GPTXT 行が混ざっていても、同期バイト
0xB5 0x62 を探して再同期する。チェックサムが合わないフレームは捨てる。
長さの欄が残りの入力を超える候補も、偽の同期かもしれないので打ち切らず、
次の同期バイトから探し直す（入力末尾の本当の途中切れは、結果として無視
される）。

使い方:
    from navpvt import parse_stream
    records = parse_stream(open('log.ubx', 'rb').read())
"""
import struct

SYNC = b"\xb5\x62"
NAV_PVT_CLASS, NAV_PVT_ID = 0x01, 0x07
NAV_PVT_LEN = 84  # protocol 14 版。M8 以降の 92 バイト版とは違う

# NAV-PVT ペイロードのレイアウト (84 バイト)
# iTOW, year, month..sec, valid, tAcc, nano, fixType, flags, flags2, numSV,
# lon, lat, height, hMSL, hAcc, vAcc, velN/E/D, gSpeed, headMot,
# sAcc, headAcc, pDOP, reserved
_PVT = struct.Struct("<IHBBBBBBIiBBBBiiiiIIiiiiiIIH6s")
assert _PVT.size == NAV_PVT_LEN


def _checksum(data: bytes) -> tuple[int, int]:
    ck_a = ck_b = 0
    for b in data:
        ck_a = (ck_a + b) & 0xFF
        ck_b = (ck_b + ck_a) & 0xFF
    return ck_a, ck_b


def parse_pvt(payload: bytes) -> dict:
    (itow, year, month, day, hour, minute, sec, valid, tacc, nano,
     fixtype, flags, _flags2, numsv, lon, lat, height, hmsl, hacc, vacc,
     veln, vele, veld, gspeed, headmot, sacc, headacc, pdop, _res) = \
        _PVT.unpack(payload)
    return {
        "iTOW": itow,  # ms
        "utc": (year, month, day, hour, minute, sec),
        "validDate": bool(valid & 0x01),
        "validTime": bool(valid & 0x02),
        "fullyResolved": bool(valid & 0x04),
        "tAcc": tacc,  # ns
        "nano": nano,  # ns
        "fixType": fixtype,
        "gnssFixOK": bool(flags & 0x01),
        "psmState": (flags >> 2) & 0x07,
        "numSV": numsv,
        "lon": lon,  # 1e-7 deg
        "lat": lat,  # 1e-7 deg
        "height": height,  # mm (楕円体高)
        "hMSL": hmsl,  # mm
        "hAcc": hacc,  # mm
        "vAcc": vacc,  # mm
        "velN": veln, "velE": vele, "velD": veld,  # mm/s
        "gSpeed": gspeed,  # mm/s
        "headMot": headmot,  # 1e-5 deg
        "sAcc": sacc,  # mm/s
        "headAcc": headacc,  # 1e-5 deg
        "pDOP": pdop,  # 0.01
    }


def parse_stream(data: bytes) -> list[dict]:
    """バイト列から NAV-PVT レコードを順に取り出す。"""
    records = []
    i, n = 0, len(data)
    while True:
        j = data.find(SYNC, i)
        if j < 0 or j + 6 > n:
            break
        cls, msgid, length = data[j + 2], data[j + 3], \
            struct.unpack_from("<H", data, j + 4)[0]
        end = j + 6 + length + 2
        if end > n:
            # 末尾の途中切れか、偽の同期の長さ欄。ここで打ち切ると後ろの
            # 正常なフレームを落とすので、次の同期バイトから探し直す
            i = j + 1
            continue
        payload = data[j + 6:j + 6 + length]
        ck = _checksum(data[j + 2:j + 6 + length])
        if ck == (data[end - 2], data[end - 1]):
            if cls == NAV_PVT_CLASS and msgid == NAV_PVT_ID \
                    and length == NAV_PVT_LEN:
                records.append(parse_pvt(payload))
            i = end
        else:
            i = j + 1  # 同期バイトの次から探し直す
    return records
