#!/usr/bin/env python3
"""疑似受信機：合成の UBX NAV-PVT（84 バイト版）を 1 Hz で pty に流す。

受信機を持たない状態でロガーを試すためのもの。**出すデータはすべて合成**
であり実測ではない（AGENTS.md のフィクスチャ規律）。位置は実在しない
原点まわりの合成トラック。

時刻フラグの動きは、ファクトシート(2) の実測に似せた筋書きで再現する
（数値は時間を縮められる）：

  - 0〜20 秒: 日付が 3236 年（桁あふれ）、valid=0、tAcc=0xFFFFFFFF
  - 20 秒〜: 1980-01-06 起点の日付
  - --valid-time 秒: validTime が立つ（日付はまだ 1980-01-12 相当）
  - --valid-date 秒: validDate が立ち、日付が正しくなる。
    ただし UTC は閏秒の既定値 16 のまま（正しい 18 より 2 秒進んでいる）
  - --resolved 秒: fullyResolved が立ち、UTC が 2 秒戻る（同じ UTC が重複）
  - --fix 秒: 3D 測位（fixType=3, gnssFixOK）

iTOW は最初から連続（1000 ms 刻み）。週番号は NAV-PVT にはない。

使い方:
    python3 fake_receiver.py [--resolved 120] ...
    → 標準出力の 1 行目に pty の名前（/dev/pts/N）を出し、流し続ける
    python3 fake_receiver.py --out file.ubx --count 3600   # ファイルに書く
"""
import argparse
import math
import os
import pty
import select
import random
import struct
import sys
import time
import tty

_PVT = struct.Struct("<IHBBBBBBIiBBBBiiiiIIiiiiiIIH6s")  # 84 バイト

# 合成の起点時刻（GPS 週 2443 の土曜 00:00 頃）。実在の観測とは無関係。
GPS_EPOCH = 315964800  # 1980-01-06T00:00:00Z の Unix 時刻
WEEK = 2443
TOW0_S = 6 * 86400  # 週の 6 日目
LEAP_TRUE, LEAP_ROM = 18, 16


def checksum(data):
    a = b = 0
    for x in data:
        a = (a + x) & 0xFF
        b = (b + a) & 0xFF
    return bytes((a, b))


def frame(cls, mid, payload):
    body = bytes((cls, mid)) + struct.pack("<H", len(payload)) + payload
    return b"\xb5\x62" + body + checksum(body)


def utc_fields(unix_s):
    t = time.gmtime(unix_s)
    return t.tm_year, t.tm_mon, t.tm_mday, t.tm_hour, t.tm_min, t.tm_sec


class Scenario:
    def __init__(self, a):
        self.a = a
        self.rng = random.Random(a.seed)
        self.lat, self.lon, self.heading = 35.0, 135.0, 0.0  # 合成の原点
        self.hmsl = 30000

    def timegps(self, i):
        a = self.a
        itow = (TOW0_S + i) * 1000
        valid = (0x01 if i >= a.valid_time else 0) | (0x02 if i >= a.valid_date else 0) | \
            (0x04 if i >= a.resolved else 0)
        leap = LEAP_TRUE if i >= a.resolved else LEAP_ROM
        week = WEEK if i >= a.valid_date else 0
        tacc = 0xFFFFFFFF if i < a.valid_time else 50
        return frame(0x01, 0x20, struct.pack("<IihbBI", itow, 0, week, leap, valid, tacc))

    def epoch(self, i):
        a, rng = self.a, self.rng
        itow = (TOW0_S + i) * 1000
        gps_s = GPS_EPOCH + WEEK * 604800 + TOW0_S + i

        valid = 0
        if i < 20:
            ymd = (3236, 1, 12, 0, 0, i)
        elif i < a.valid_date:
            ymd = utc_fields(GPS_EPOCH + 6 * 86400 + (i - 20))  # 1980-01-12 起点
        if i >= a.valid_time:
            valid |= 0x02
        if i >= a.valid_date:
            valid |= 0x01
            leap = LEAP_TRUE if i >= a.resolved else LEAP_ROM
            ymd = utc_fields(gps_s - leap)
        if i >= a.resolved:
            valid |= 0x04
        tacc = 0xFFFFFFFF if i < a.valid_time else \
            max(20, int(5e6 / (1 + i - a.valid_time)))

        fix = i >= a.fix
        if fix:
            speed = 0.0 if (i // 600) % 3 == 2 else 1.4  # 歩行と静止
            if i % 300 == 0:
                self.heading = (self.heading + rng.choice((90, -90, 180))) % 360
            self.lat += speed * math.cos(math.radians(self.heading)) / 111320
            self.lon += speed * math.sin(math.radians(self.heading)) / \
                (111320 * math.cos(math.radians(self.lat)))
            self.hmsl += rng.choice((-20, 0, 0, 20)) if speed else 0
            nlat = self.lat + rng.gauss(0, 2.5) / 111320
            nlon = self.lon + rng.gauss(0, 2.5) / 111320
            vals = dict(
                fixtype=3, flags=0x01, numsv=rng.randint(6, 11),
                lon=round(nlon * 1e7), lat=round(nlat * 1e7),
                height=self.hmsl + 35000, hmsl=self.hmsl + round(rng.gauss(0, 1500)),
                hacc=round(abs(rng.gauss(4000, 1500))), vacc=round(abs(rng.gauss(7000, 2000))),
                gspeed=round(speed * 1000 + rng.gauss(0, 300)) if speed else abs(round(rng.gauss(0, 300))),
                headmot=round(self.heading * 1e5) % 36000000 if speed else 0,
                pdop=rng.randint(150, 350))
        else:
            vals = dict(fixtype=0, flags=0, numsv=rng.randint(0, 3), lon=0, lat=0,
                        height=0, hmsl=-17000, hacc=0xFFFFFFFF & -1, vacc=0xFFFFFFFF & -1,
                        gspeed=0, headmot=0, pdop=9999)
        nano = rng.randint(-500000, 500000) if valid & 0x02 else 0
        # 予約欄：実機では 0 でないことがある（ファクトシート(2)）。合成値。
        reserved = bytes((0x00, 0x00, rng.randint(0, 255), 0x00, 0x00, 0x00))
        payload = _PVT.pack(
            itow, *ymd, valid, tacc, nano, vals["fixtype"], vals["flags"], 0,
            vals["numsv"], vals["lon"], vals["lat"], vals["height"], vals["hmsl"],
            vals["hacc"], vals["vacc"], 0, 0, 0, vals["gspeed"], vals["headmot"],
            500, 18000000, vals["pdop"], reserved)
        return frame(0x01, 0x07, payload)


GPTXT = (b"$GPTXT,01,01,02,u-blox ag - www.u-blox.com*50\r\n"
         b"$GPTXT,01,01,02,ANTSTATUS=OK*3B\r\n")
NMEA_EPOCH = (b"$GPRMC,,V,,,,,,,,,,N*53\r\n$GPVTG,,,,,,,,,N*30\r\n"
              b"$GPGGA,,,,,,0,00,99.99,,,,,,*48\r\n$GPGSA,A,1,,,,,,,,,,,,,99.99,99.99,99.99*30\r\n"
              b"$GPGLL,,,,,,V,N*64\r\n")


class Receiver:
    """受信機の振る舞いの最小限：CFG に ACK を返し、出力を切り替え、
    NAV-TIMEGPS の問い合わせに答える。合成であり、実機の全挙動ではない。"""

    def __init__(self, a, sc):
        self.a, self.sc = a, sc
        self.pvt_on = a.preconfigured
        self.ubx_only = a.preconfigured
        self.pending = []  # (due, bytes)
        self.acks = 0
        self.cfgs = 0

    def due(self, now):
        out = [x for x in self.pending if x[0] <= now]
        self.pending = [x for x in self.pending if x[0] > now]
        return out

    def next_due(self):
        return min((x[0] for x in self.pending), default=float("inf"))

    def _reply(self, now, data, delay_ms):
        self.pending.append((now + delay_ms / 1000.0, data))

    def receive(self, buf, now, i):
        while True:
            j = buf.find(b"\xb5\x62")
            if j < 0:
                buf.clear()
                return
            if j + 6 > len(buf):
                del buf[:j]
                return
            n = struct.unpack_from("<H", buf, j + 4)[0]
            end = j + 8 + n
            if end > len(buf):
                del buf[:j]
                return
            body = bytes(buf[j + 2:end - 2])
            ok = checksum(body) == bytes(buf[end - 2:end])
            del buf[:end]
            if ok:
                self._handle(body[0], body[1], body[4:], now, i)

    def _handle(self, cls, mid, payload, now, i):
        if cls == 0x06:  # CFG
            self.cfgs += 1
            if self.cfgs <= self.a.drop_acks:
                return
            if cls == 0x06 and mid == 0x01 and payload[:2] == b"\x01\x07":
                self.pvt_on = payload[2] != 0 if len(payload) == 3 else any(payload[2:])
            if cls == 0x06 and mid == 0x00 and len(payload) >= 20 and payload[0] == 3:
                out_mask = struct.unpack_from("<H", payload, 14)[0]
                self.ubx_only = out_mask == 0x0001
            delay = self.a.first_ack_ms if self.acks == 0 else self.a.ack_ms
            self.acks += 1
            self._reply(now, frame(0x05, 0x01, bytes((cls, mid))), delay)
        elif cls == 0x01 and mid == 0x20 and not payload:  # NAV-TIMEGPS の問い合わせ
            self._reply(now, self.sc.timegps(i), 15)

    def epoch_output(self, i):
        out = b""
        if not self.ubx_only:
            out += NMEA_EPOCH
        if self.pvt_on:
            out += self.sc.epoch(i)
        return out


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--valid-time", type=int, default=94)
    p.add_argument("--valid-date", type=int, default=104)
    p.add_argument("--resolved", type=int, default=1386, help="fullyResolved（屋内実測 23.1 分）")
    p.add_argument("--fix", type=int, default=390, help="3D 測位の開始")
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--rate", type=float, default=1.0, help="エポック/秒")
    p.add_argument("--count", type=int, default=0, help="0 なら止めるまで")
    p.add_argument("--out", help="pty の代わりにファイルへ（待たずに書く）")
    p.add_argument("--garbage", action="store_true", help="先頭に NMEA 風の行を混ぜる")
    p.add_argument("--preconfigured", action="store_true",
                   help="最初から UBX のみ・NAV-PVT を出す（設定済みの受信機）。"
                        "指定しなければ工場出荷の状態（NMEA のみ）から始め、CFG に応じて切り替わる")
    p.add_argument("--first-ack-ms", type=int, default=544, help="開いた直後の最初の ACK の遅れ（実測 544 ms）")
    p.add_argument("--ack-ms", type=int, default=20, help="2 回目以降の ACK の遅れ")
    p.add_argument("--drop-acks", type=int, default=0, help="最初の N 個の CFG に ACK を返さない（再送の試験）")
    a = p.parse_args()
    sc = Scenario(a)

    if a.out:
        with open(a.out, "wb") as f:
            if a.garbage:
                f.write(b"$GPTXT,01,01,02,ANTSTATUS=OK*3B\r\n")
            for i in range(a.count or 3600):
                f.write(sc.epoch(i))
        return

    master, slave = pty.openpty()
    tty.setraw(slave)
    print(os.ttyname(slave), flush=True)
    rx = Receiver(a, sc)
    period = 1.0 / a.rate
    t0 = time.monotonic()
    i = 0
    inbuf = bytearray()
    if a.garbage or not a.preconfigured:
        os.write(master, GPTXT)
    while not a.count or i < a.count:
        # 実機に似せて、エポック境界から約 110 ms 後に届ける（4B の実測値）
        target = t0 + i * period + 0.110
        while True:
            for when, data in rx.due(time.monotonic()):
                os.write(master, data)
            wait = min(target, rx.next_due()) - time.monotonic()
            if wait <= 0 and time.monotonic() >= target:
                break
            r, _, _ = select.select([master], [], [], max(0, wait))
            if r:
                inbuf += os.read(master, 4096)
                rx.receive(inbuf, time.monotonic(), i)
        os.write(master, rx.epoch_output(i))
        i += 1

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
