#!/usr/bin/env python3
"""マップマッチングの 2 つの方式。どちらも 1 エポックずつ受け取る（オンライン）。

入力の fix は dict: x, y（局所座標 m）, z（高さ m）, velE, velN（m/s）, hAcc（m）。
出力の決定は (link id, リンク始点からの距離 s, 補間した高さ z)、決められなければ None。

v1 Greedy：近傍の候補を、距離＋進行方向の一致＋直前のリンクとの接続でスコアし、
          最小のものを選ぶ。
v2 HMM   ：Newson–Krumm 型。放出は距離（幅員の半分までは許す）、遷移は
          |道のり − 2 点間の直線距離|。Viterbi を、固定の遅れ（lag）で
          オンラインに確定させる。
"""
import math

MOVING_SPEED = 0.8   # m/s。これ未満なら進行方向を使わない（静止の gSpeed p95 ≈ 0.58）


def _radius(fix):
    return 3.0 * fix["hAcc"] + 10.0


class Greedy:
    name = "greedy"

    def __init__(self, g, w_head=15.0, pen_adj=5.0, pen_far=25.0):
        self.g = g
        self.w_head, self.pen_adj, self.pen_far = w_head, pen_adj, pen_far
        self.prev = None

    def step(self, fix):
        g = self.g
        cands = g.near_links(fix["x"], fix["y"], _radius(fix))
        if not cands:
            return None
        vx, vy = fix["velE"], fix["velN"]
        sp = math.hypot(vx, vy)
        nb = g.link_neighbors(self.prev) if self.prev is not None else set()
        best = None
        for d, lid, s, z, ex, ey in cands:
            cost = max(0.0, d - g.links[lid].width / 2)
            if sp >= MOVING_SPEED:
                cost += self.w_head * abs(vx * ey - vy * ex) / sp   # |sin| 向きは問わない
            if self.prev is not None and lid != self.prev:
                cost += self.pen_adj if lid in nb else self.pen_far
            if best is None or cost < best[0]:
                best = (cost, lid, s, z)
        self.prev = best[1]
        return best[1], best[2], best[3]


class HMM:
    """lags に挙げた遅れごとの決定を、1 回の前向き計算から同時に出す。

    step() は {lag: (t_out, 決定)} を返す。t_out は決定が属するエポック番号。
    """
    name = "hmm"

    def __init__(self, g, lags=(0, 5, 10), beta=3.0, k=12, use_z=False,
                 vfactor=1.7, travel="gc", use_heading=False, sig_head=0.35):
        self.g, self.lags, self.beta, self.k = g, lags, beta, k
        self.use_heading, self.sig_head = use_heading, sig_head
        self.use_z, self.vfactor, self.travel = use_z, vfactor, travel
        self.hist = []      # 各エポック: dict(cands, delta, back)。cands が空なら None
        self.last = None    # 候補のあった直前のエポックの添字
        self.breaks = 0

    def _emission(self, fix, d, lid, z, ex, ey):
        sig = max(fix["hAcc"], 1.0)
        de = max(0.0, d - self.g.links[lid].width / 2)
        lp = -0.5 * (de / sig) ** 2
        if self.use_heading:
            vx, vy = fix["velE"], fix["velN"]
            sp = math.hypot(vx, vy)
            if sp >= MOVING_SPEED:
                lp += -0.5 * (abs(vx * ey - vy * ex) / sp / self.sig_head) ** 2
        if self.use_z:
            lp += -0.5 * ((fix["z"] - z) / (self.vfactor * sig)) ** 2
        return lp

    def step(self, fix):
        g = self.g
        raw = g.near_links(fix["x"], fix["y"], _radius(fix))[: self.k]
        t = len(self.hist)
        if not raw:
            self.hist.append(None)
            return self._decide(t)
        cands = [(lid, s, z) for d, lid, s, z, ex, ey in raw]
        emis = [self._emission(fix, d, lid, z, ex, ey) for d, lid, s, z, ex, ey in raw]
        delta = list(emis)
        back = [-1] * len(cands)
        if self.last is not None:
            P = self.hist[self.last]
            pf = P["fix"]
            dt = t - self.last
            if self.travel == "speed":
                exp_travel = 0.5 * (math.hypot(pf["velE"], pf["velN"]) +
                                    math.hypot(fix["velE"], fix["velN"])) * dt
            else:
                exp_travel = math.hypot(fix["x"] - pf["x"], fix["y"] - pf["y"])
            any_ok = False
            for j, (lb, sb, _) in enumerate(cands):
                best, arg = -math.inf, -1
                for i, (la, sa, _) in enumerate(P["cands"]):
                    if P["delta"][i] == -math.inf:
                        continue
                    r = g.route_dist(la, sa, lb, sb)
                    if r == math.inf:
                        continue
                    v = P["delta"][i] - abs(r - exp_travel) / self.beta
                    if v > best:
                        best, arg = v, i
                if arg >= 0:
                    any_ok = True
                    delta[j] = best + emis[j]
                    back[j] = arg
                else:
                    delta[j] = -math.inf
            if not any_ok:          # 鎖が切れた：放出だけで出直す
                self.breaks += 1
                delta, back = list(emis), [-1] * len(cands)
            # 数値が流れないよう正規化
            m = max(delta)
            delta = [v - m for v in delta]
        self.hist.append(dict(cands=cands, delta=delta, back=back,
                              prev=self.last, fix=fix))
        self.last = t
        return self._decide(t)

    def _decide(self, t):
        """いまの最良の状態から後ろへたどり、各 lag の決定を出す。"""
        out = {}
        if self.last is None:
            for L in self.lags:
                if t - L >= 0:
                    out[L] = (t - L, None)
            return out
        path = self._backtrack(self.last, max(self.lags) + 1)
        for L in self.lags:
            tt = t - L
            if tt >= 0:
                out[L] = (tt, path.get(tt) or self._own_best(tt))
        return out

    def _own_best(self, t):
        """鎖が切れて後ろからたどれないとき：そのエポック単独の最良。"""
        H = self.hist[t]
        if H is None:
            return None
        return H["cands"][max(range(len(H["cands"])), key=lambda i: H["delta"][i])]

    def _backtrack(self, t, depth):
        H = self.hist[t]
        j = max(range(len(H["cands"])), key=lambda i: H["delta"][i])
        path = {}
        while t is not None and depth > 0:
            H = self.hist[t]
            path[t] = H["cands"][j]
            depth -= 1
            if H["back"][j] < 0:
                break
            t, j = H["prev"], H["back"][j]
        return path

    def flush(self):
        """終わりに、まだ確定していないエポックを全部たどって確定する。"""
        if self.last is None:
            return {}
        path = self._backtrack(self.last, len(self.hist))
        for t in range(len(self.hist)):
            if t not in path:
                path[t] = self._own_best(t)
        return path
