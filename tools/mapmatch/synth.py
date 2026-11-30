#!/usr/bin/env python3
"""道路グラフの上を歩く合成の軌跡と、GNSS らしい誤差。

真値（リンク、リンク始点からの距離、真の高さ）を残す。高さの真値は
地図の高さ（中心線の頂点の高さを線形補間）である。地図そのものの誤差は
入っていない。

誤差のモデル（数字の根拠は documents/mapmatch-poc.md）:
- 水平：各軸 AR(1)、時定数 tau（30〜60 秒から一様に選ぶ）、定常の 1σ = sigma。
- 高さ：AR(1)、1σ = sigma * vfactor（vfactor = 1.7 は仮定）。
- hAcc：sigma に ±20% のゆらぎを掛けたもの（hAcc ≈ 1σ という報告に合わせる）。
- 速度：velN / velE に各軸白色雑音 0.24 m/s。静止で gSpeed の p95 ≈ 0.58 m/s
  になる値（レイリー分布の p95 = 2.448σ）。
- 外れ値：毎エポック確率 p_out で始まり、1〜3 エポック続く。各軸 N(0, (4 sigma)^2)
  のずれを足す。
"""
import math
import random

WALK_SPEED = 1.4          # m/s
VEL_NOISE = 0.24          # m/s 各軸（静止の gSpeed p95 ≈ 0.58 m/s に合わせる）
NO_WALK_RDCTG = {"高速自動車国道等"}   # 歩行者は歩かない（候補としては残る）


def walk(g, rng, duration, start_links):
    """1 Hz の真値の列を返す。各要素は dict。"""
    lid = rng.choice(start_links)
    lk = g.links[lid]
    s = rng.uniform(0, lk.length)
    fwd = rng.random() < 0.5          # True: u -> v の向き
    speed = rng.gauss(WALK_SPEED, 0.1)
    stop_left = 0
    out = []
    for t in range(duration):
        lk = g.links[lid]
        x, y, z, ex, ey = lk.point_at(s)
        if stop_left > 0:
            vx = vy = 0.0
        else:
            sgn = 1 if fwd else -1
            vx, vy = sgn * ex * speed, sgn * ey * speed
        out.append(dict(t=t, link=lid, s=s, x=x, y=y, z=z, vx=vx, vy=vy,
                        moving=stop_left == 0))
        if stop_left > 0:
            stop_left -= 1
            continue
        # 1 秒ぶん進む。節点を越えたら次のリンクを選ぶ
        step = max(0.3, speed + rng.gauss(0, 0.05))
        while step > 0:
            lk = g.links[lid]
            remain = (lk.length - s) if fwd else s
            if step < remain:
                s = s + step if fwd else s - step
                step = 0
                break
            step -= remain
            node = lk.v if fwd else lk.u
            nxt = [(l2, m) for l2, m in g.adj[node]
                   if l2 != lid and walkable(g.links[l2])]
            if nxt:
                l2, _ = rng.choice(nxt)
            else:
                l2 = lid                  # 行き止まり（または範囲の端）：引き返す
            lk2 = g.links[l2]
            fwd = lk2.u == node
            if lk2.u == lk2.v:            # 環状のリンク
                fwd = True
            s = 0.0 if fwd else lk2.length
            lid = l2
            if rng.random() < 0.1:        # 交差点で 10% の確率で立ち止まる
                stop_left = rng.randint(5, 30)
                step = 0
    return out


class AR1:
    def __init__(self, rng, sigma, tau):
        self.rng, self.sigma = rng, sigma
        self.a = math.exp(-1.0 / tau)
        self.b = sigma * math.sqrt(1 - self.a * self.a)
        self.v = rng.gauss(0, sigma)

    def step(self):
        self.v = self.a * self.v + self.b * self.rng.gauss(0, 1)
        return self.v


def add_noise(truth, rng, sigma, vfactor=1.7, p_out=0.005):
    tau = rng.uniform(30, 60)
    en, ee = AR1(rng, sigma, tau), AR1(rng, sigma, tau)
    ez = AR1(rng, sigma * vfactor, tau)
    out_left = 0
    ox = oy = 0.0
    fixes = []
    for tr in truth:
        dx, dy, dz = ee.step(), en.step(), ez.step()
        if out_left == 0 and rng.random() < p_out:
            out_left = rng.randint(1, 3)
            ox, oy = rng.gauss(0, 4 * sigma), rng.gauss(0, 4 * sigma)
        outlier = out_left > 0
        if outlier:
            dx += ox
            dy += oy
            out_left -= 1
        fixes.append(dict(
            t=tr["t"], x=tr["x"] + dx, y=tr["y"] + dy, z=tr["z"] + dz,
            velE=tr["vx"] + rng.gauss(0, VEL_NOISE),
            velN=tr["vy"] + rng.gauss(0, VEL_NOISE),
            hAcc=sigma * rng.uniform(0.8, 1.2), outlier=outlier))
    return fixes


def walkable(lk):
    return lk.rdctg not in NO_WALK_RDCTG


def make_walks(g, seed, n_walks, duration, start=None):
    """真値の軌跡の列。どの誤差の水準でも同じ軌跡を使う（比べやすくするため）。

    start を与えると、歩き始めのリンクをその中から選ぶ。
    """
    rng = random.Random(seed)
    if start is None:
        start = [lk.id for lk in g.links if walkable(lk) and lk.length > 5]
    return [walk(g, rng, duration, start) for _ in range(n_walks)]


def make_fixes(walks, seed, sigma, vfactor=1.7):
    """各軌跡に誤差を足した測位の列。seed と sigma を固定すれば同じものが出る。"""
    rng = random.Random(seed * 1000 + int(sigma * 10))
    return [add_noise(tr, rng, sigma, vfactor) for tr in walks]
