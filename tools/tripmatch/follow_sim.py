#!/usr/bin/env python3
"""michiyuki の follow（平滑化、注視点、速度の計画）の簡単なまね。**推定に使う。**

dwg7/michiyuki の main（b526331）の src/director-plan.ts（followPath）、
src/track-motion.ts（speedProfile）、src/shot-player.ts（trackCamera）、
src/flight-log.ts（方位の速さの数え方）を読んで、要る所だけを Python で
書き直したもの。**地形は平ら**（高さ 0）とするので、地形による高さと速度の
変化は入らない。michiyuki そのものは動かしていない。座標は局所の m。
"""
import bisect
import math

STEP, SMOOTH = 5.0, 200.0
GROUND_FLOW, HEADING_DPS, LATERAL, ACCEL, WINDOW = 0.5, 10.0, 3.0, 2.5, 25.0


def arcs(xy):
    s = [0.0]
    for p, q in zip(xy, xy[1:]):
        s.append(s[-1] + math.dist(p, q))
    return s


def at(xy, arc, s):
    c = min(arc[-1], max(0.0, s))
    i = max(1, min(len(arc) - 1, bisect.bisect_left(arc, c)))
    a, b = arc[i - 1], arc[i]
    f = (c - a) / (b - a) if b > a else 0.0
    (x0, y0), (x1, y1) = xy[i - 1], xy[i]
    return x0 + (x1 - x0) * f, y0 + (y1 - y0) * f


def prepare(line, height, pitch):
    """線から、カメラが通る平滑化した線を作る。(線, 道のり, 注視までの道のり lead)。"""
    xy = [p for i, p in enumerate(line) if i == 0 or math.dist(p, line[i - 1]) > 0.5]
    back = height * math.tan(math.radians(pitch))
    a, b = xy[0], xy[1]
    d = math.dist(a, b)
    xy = [(a[0] - (b[0] - a[0]) / d * back, a[1] - (b[1] - a[1]) / d * back)] + xy
    arc = arcs(xy)
    n = max(2, int(math.ceil(arc[-1] / STEP)) + 1)
    ds = arc[-1] / (n - 1)
    sampled = [at(xy, arc, i * ds) for i in range(n)]
    half = int(math.ceil(SMOOTH / ds)) // 2

    def mean(v):
        ext = ([2 * v[0] - v[min(n - 1, k)] for k in range(half, 0, -1)] + v +
               [2 * v[-1] - v[max(0, n - 1 - k)] for k in range(1, half + 1)])
        acc = [0.0]
        for x in ext:
            acc.append(acc[-1] + x)
        w = 2 * half + 1
        return [(acc[i + w] - acc[i]) / w for i in range(n)]
    sm = list(zip(mean(mean([p[0] for p in sampled])), mean(mean([p[1] for p in sampled]))))
    return sm, arcs(sm), round(back)


class Flight:
    """1 つの follow。曲がりの制限と方位の変わり方は速さによらないので一度だけ計算する。"""

    def __init__(self, line, height, pitch):
        self.height = height
        self.sm, self.arc, self.lead = prepare(line, height, pitch)
        total = self.arc[-1]
        self.s_end = max(0.0, total - min(self.lead, total))
        n = max(2, int(math.ceil(self.s_end / 2.0)) + 1)
        self.ds = self.s_end / (n - 1)
        self.ss = [self.ds * i for i in range(n)]

        def heading(s):
            p, q = at(self.sm, self.arc, s + WINDOW), at(self.sm, self.arc, s - WINDOW)
            return math.atan2(p[1] - q[1], p[0] - q[0])
        omega = math.radians(HEADING_DPS)
        self.limit = []
        for s in self.ss:
            d = abs(heading(s + 1.0) - heading(s - 1.0))
            if d > math.pi:
                d = 2 * math.pi - d
            k = d / 2.0
            self.limit.append(min(math.sqrt(LATERAL / k), omega / k) if k > 0 else math.inf)

    def bearing(self, s):
        b, lk = at(self.sm, self.arc, s), at(self.sm, self.arc, s + self.lead)
        return math.degrees(math.atan2(lk[0] - b[0], lk[1] - b[1]))

    def profile(self, speed):
        """speed_mps を与えたときの (時刻の列, 道のりの列)。"""
        cruise = max(5, round(min(speed, GROUND_FLOW * self.height)))
        v = [min(cruise, x) for x in self.limit]
        v[0] = v[-1] = 0.0
        for i in range(1, len(v)):
            v[i] = min(v[i], math.sqrt(v[i - 1] ** 2 + 2 * ACCEL * self.ds))
        for i in range(len(v) - 2, -1, -1):
            v[i] = min(v[i], math.sqrt(v[i + 1] ** 2 + 2 * ACCEL * self.ds))
        t = [0.0]
        for i in range(1, len(v)):
            m = (v[i - 1] + v[i]) / 2
            t.append(t[-1] + (self.ds / m if m > 1e-6 else math.sqrt(2 * self.ds / ACCEL)))
        return t, self.ss

    def fly(self, speed, dt=0.1):
        """(秒, 方位の速さの最大 度/s, 両端 5 秒を除く加速度の最大 m/s², 両端の加速度の最大)。"""
        t, s = self.profile(speed)
        end = t[-1]
        k, prev_b, rate = 1, None, 0.0
        pos = []
        for j in range(int(end / dt) + 1):
            now = j * dt
            while k < len(t) - 1 and t[k] < now:
                k += 1
            f = (now - t[k - 1]) / (t[k] - t[k - 1]) if t[k] > t[k - 1] else 0.0
            here = s[k - 1] + (s[k] - s[k - 1]) * min(1.0, max(0.0, f))
            b = self.bearing(here)
            if prev_b is not None:
                rate = max(rate, abs((b - prev_b + 180) % 360 - 180) / dt)
            prev_b = b
            pos.append(at(self.sm, self.arc, here))
        mid = edge = 0.0
        for j in range(2, len(pos)):
            a = math.hypot(pos[j][0] - 2 * pos[j - 1][0] + pos[j - 2][0],
                           pos[j][1] - 2 * pos[j - 1][1] + pos[j - 2][1]) / dt ** 2
            if 5 < j * dt < end - 5:
                mid = max(mid, a)
            else:
                edge = max(edge, a)
        return end, rate, mid, edge

    def rate(self, speed):
        """fly より速い見積もり：道のり当たりの方位の変化 × その場の速さ。"""
        t, s = self.profile(speed)
        if not hasattr(self, "_db"):
            b = [self.bearing(x) for x in s]
            self._db = [abs((b[i] - b[i - 1] + 180) % 360 - 180) / self.ds for i in range(1, len(b))]
        return max((self._db[i - 1] * self.ds / (t[i] - t[i - 1]) for i in range(1, len(t))), default=0.0)

    def best_speed(self, cap, limit, floor=5):
        """方位の速さが limit 以下になる最大の speed_mps（整数）。floor でも超えるなら None。"""
        cap = min(cap, int(GROUND_FLOW * self.height))
        if self.rate(cap) <= limit:
            return cap
        if self.rate(floor) > limit:
            return None
        lo, hi = floor, cap
        while hi - lo > 1:
            m = (lo + hi) // 2
            lo, hi = (m, hi) if self.rate(m) <= limit else (lo, m)
        return lo

    def paced(self, speed, pace):
        """timing.pace を付けたとき。全体の時間が 1/pace に縮むので、秒、方位の速さ、
        加速度は 1/pace、pace、pace² 倍（コンパイラが速さと上限を同じ比で掛けるため）。"""
        t, rate, mid, edge = self.fly(speed)
        return t / pace, rate * pace, mid * pace ** 2, edge * pace ** 2

    def gaze_off(self, line):
        """平滑化した線（注視点が通る線）が、元の線から離れる最大の距離（m、線の範囲の中）。"""
        dense = []
        for p, q in zip(line, line[1:]):
            n = max(1, int(math.dist(p, q) // 5))
            dense += [(p[0] + (q[0] - p[0]) * i / n, p[1] + (q[1] - p[1]) * i / n) for i in range(n)]
        dense.append(line[-1])
        pts = [at(self.sm, self.arc, s) for s in
               [self.lead + 5 * i for i in range(int(max(0.0, self.arc[-1] - self.lead) / 5) + 1)]]
        cell = {}
        for p in dense:
            cell.setdefault((int(p[0] // 100), int(p[1] // 100)), []).append(p)
        worst = 0.0
        for p in pts:
            near = [q for i in (-1, 0, 1) for j in (-1, 0, 1)
                    for q in cell.get((int(p[0] // 100) + i, int(p[1] // 100) + j), ())]
            worst = max(worst, min((math.dist(p, q) for q in near), default=100.0))
        return worst
