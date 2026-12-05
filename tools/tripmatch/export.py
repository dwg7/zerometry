#!/usr/bin/env python3
"""非公開の成果物：合わせた線の GeoJSON、2 版を重ねて見る HTML、食い違いの例の図。

**出力は経緯度や軌跡の形を含む。リポジトリの中には書かない。**
線は徒歩とバスの区間だけ。屋内の滞在と待ちの点は含めない。
本当の折り返しは別の線にする。

使い方:
    python3 -I export.py MAPDIR PUBLIC.csv SEGMENTS.json OUTDIR [EXAMPLES.json]
EXAMPLES.json（任意、リポジトリの外）: [{"name": .., "start": "hh:mm:ss", "end": ..}]
"""
import json
import math
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "mapmatch"))
import maps  # noqa: E402
import trip  # noqa: E402
from match import plen, split_turns  # noqa: E402

ATTR = "© OpenStreetMap contributors (ODbL) ／ 国土地理院最適化ベクトルタイル"
SIMPLIFY = 7.0
MIN_LINE = 20.0


def simplify(pts, tol):
    """Douglas–Peucker（再帰なし）。"""
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        (x0, y0), (x1, y1) = pts[a], pts[b]
        dx, dy = x1 - x0, y1 - y0
        L2 = dx * dx + dy * dy
        best, k = tol, None
        for i in range(a + 1, b):
            x, y = pts[i]
            t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((x - x0) * dx + (y - y0) * dy) / L2))
            d = math.hypot(x - x0 - t * dx, y - y0 - t * dy)
            if d > best:
                best, k = d, i
        if k is not None:
            keep[k] = True
            stack += [(a, k), (k, b)]
    return [p for p, f in zip(pts, keep) if f]


def inside_repo(path):
    d = os.path.abspath(path)
    while d != os.path.dirname(d):
        if os.path.exists(os.path.join(d, ".git")):
            return True
        d = os.path.dirname(d)
    return False


def main():
    mapdir, csv_path, seg_path, outdir = sys.argv[1:5]
    if inside_repo(outdir):
        raise SystemExit("OUTDIR はリポジトリの外にする")
    proj, nets = maps.load(mapdir)
    rows = trip.read_csv(csv_path, proj)
    with open(os.path.join(outdir, "match.json")) as f:
        M = json.load(f)

    def ll(p):
        lon, lat = proj.lonlat(*p)
        return [round(lon, 7), round(lat, 7)]

    drawn = {}
    for m in ("osm", "bvmap"):
        full, simp = [], []
        drawn[m] = []
        for p in M["parts"]:
            w = [r["hacc"] for r in rows if p["t0"] <= r["t"] <= p["t1"] and r["ok"]]
            h = statistics.median(w)
            k = 0
            for ln in p["maps"][m]["lines"]:
                for piece in split_turns(ln):
                    if plen(piece) < MIN_LINE:
                        continue
                    k += 1
                    xy = [(q[0], q[1]) for q in piece]
                    drawn[m].append(xy)
                    props = dict(name="%s-%s-%02d" % (p["name"], m, k), part=p["name"], mode=p["kind"],
                                 map=m, order=k, part_start=trip.hms(p["t0"]), part_end=trip.hms(p["t1"]),
                                 length_m=round(plen(piece)), hAcc_p50_m=round(h, 1),
                                 confidence="low" if h > 8 else "normal")
                    for dst, pts in ((full, xy), (simp, simplify(xy, SIMPLIFY))):
                        dst.append(dict(type="Feature", properties=props,
                                        geometry=dict(type="LineString", coordinates=[ll(q) for q in pts])))
        for suffix, feats in (("", full), ("-simplified7m", simp)):
            with open(os.path.join(outdir, f"matched-{m}{suffix}.geojson"), "w", encoding="utf-8") as f:
                json.dump(dict(type="FeatureCollection", attribution=ATTR, features=feats), f,
                          ensure_ascii=False)
        print(m, "lines", len(full), "km", round(sum(x["properties"]["length_m"] for x in full) / 1000, 2),
              "vertices", sum(len(x["geometry"]["coordinates"]) for x in full), "->",
              sum(len(x["geometry"]["coordinates"]) for x in simp))

    # 統合版（fuse.py の結果があれば。出所つきの GeoJSON は fuse.py が書く）
    fused_path = os.path.join(outdir, "match-fused.json")
    if os.path.exists(fused_path):
        with open(fused_path) as f:
            drawn["union"] = [[(q[0], q[1]) for q in piece] for p in json.load(f)["parts"]
                              for ln in p["maps"]["union"]["lines"] for piece in split_turns(ln)]

    # 重ね図
    fixes = []
    for p in M["parts"]:
        fixes.append([[r["t"], round(r["x"], 1), round(r["y"], 1)] for r in rows
                      if p["t0"] <= r["t"] <= p["t1"] and r["ok"]])
    cells = set()
    for part in fixes:
        for _, x, y in part:
            for i in range(-1, 2):
                for j in range(-1, 2):
                    cells.add((int(x // 150) + i, int(y // 150) + j))
    net = {}
    for m, n in nets.items():
        net[m] = []
        for _, _, pts, a in n.edges:
            if any((int(x // 150), int(y // 150)) in cells for x, y in pts):
                k = "r" if a["layer"] == "rail" else ("f" if a["foot"] else "d")
                net[m].append([k, [[round(x, 1), round(y, 1)] for x, y in pts]])
    views = [dict(name=p["name"], start=p["t0"], end=p["t1"]) for p in M["parts"]]
    cmp_path = os.path.join(outdir, "compare.json")
    if os.path.exists(cmp_path):
        with open(cmp_path) as f:
            for part, e in json.load(f)["disagreement"].items():
                for s in e["stretches_over12m"]:
                    t = trip.sec(s["start"])
                    views.append(dict(name="食い違い %s %s (%d s)" % (part, s["start"][:5], s["seconds"]),
                                      start=t, end=t + s["seconds"]))
    data = dict(net=net, match={m: [[[round(x, 1), round(y, 1)] for x, y in ln] for ln in v]
                                for m, v in drawn.items()}, fixes=fixes, views=views)
    html = HTML.replace("__ATTR__", ATTR).replace("__DATA__", json.dumps(data, ensure_ascii=False)
                                                  .replace("</", "<\\/"))
    with open(os.path.join(outdir, "overlay.html"), "w", encoding="utf-8") as f:
        f.write(html)
    print("overlay.html bytes", os.path.getsize(os.path.join(outdir, "overlay.html")))

    if len(sys.argv) > 5:
        with open(sys.argv[5], encoding="utf-8") as f:
            for ex in json.load(f):
                example(outdir, ex, data)


def example(outdir, ex, data, size=700):
    t0, t1 = trip.sec(ex["start"]), trip.sec(ex["end"])
    pts = [(x, y) for part in data["fixes"] for t, x, y in part if t0 <= t <= t1]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    half = max(max(xs) - min(xs), max(ys) - min(ys)) / 2 + 60
    k = size / (2 * half)
    P = lambda q: "%.1f,%.1f" % ((q[0] - cx + half) * k, (cy + half - q[1]) * k)
    near = lambda ln: any(abs(x - cx) < 1.4 * half and abs(y - cy) < 1.4 * half for x, y in ln)
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{len(data["match"]) * (size + 20) - 20}" height="{size}">'
           f'<rect width="100%" height="100%" fill="#ddd"/>']
    for i, m in enumerate(data["match"]):
        out.append(f'<svg x="{i * (size + 20)}" width="{size}" height="{size}">'
                   f'<rect width="{size}" height="{size}" fill="#fcfcfb"/>')
        for kind, ln in data["net"].get(m, data["net"]["osm"] + data["net"]["bvmap"]):
            if near(ln):
                col = {"r": "#eda100", "f": "#1baf7a", "d": "#9a9994"}[kind]
                out.append(f'<polyline fill="none" stroke="{col}" stroke-width="2" points="{" ".join(map(P, ln))}"/>')
        for ln in data["match"][m]:
            if near(ln):
                out.append(f'<polyline fill="none" stroke="#2a78d6" stroke-opacity="0.55" stroke-width="5" '
                           f'points="{" ".join(map(P, ln))}"/>')
        for q in pts:
            x, y = P(q).split(",")
            out.append(f'<circle cx="{x}" cy="{y}" r="1.8" fill="#e34948"/>')
        out.append(f'<text x="8" y="18" font-size="13">{m} {ex["name"]} {ex["start"]}-{ex["end"]} '
                   f'幅 {2 * half:.0f} m</text><text x="8" y="{size - 8}" font-size="10">{ATTR}</text></svg>')
    out.append("</svg>")
    with open(os.path.join(outdir, "example-%s.svg" % ex["name"]), "w", encoding="utf-8") as f:
        f.write("".join(out))


HTML = """<!doctype html>
<meta charset="utf-8"><title>マップマッチ重ね図（非公開）</title>
<style>body{margin:0;font:13px system-ui,sans-serif;background:#fcfcfb;color:#0b0b0b}
#bar{padding:6px 10px;display:flex;gap:12px;flex-wrap:wrap;align-items:center}
canvas{display:block;touch-action:none;cursor:grab}.sw{display:inline-block;width:14px;height:4px;margin-right:4px;vertical-align:middle}</style>
<div id="bar"><b>非公開（軌跡を含む）</b><select id="view"></select>
<label><input type="checkbox" id="n_osm" checked><span class="sw" style="background:#9a9994"></span>OSM の線</label>
<label><input type="checkbox" id="n_bvmap"><span class="sw" style="background:#4a3aa7"></span>bvmap の線</label>
<label><input type="checkbox" id="m_osm" checked><span class="sw" style="background:#2a78d6"></span>合わせた線 OSM</label>
<label><input type="checkbox" id="m_bvmap" checked><span class="sw" style="background:#eb6834"></span>合わせた線 bvmap</label>
<label><input type="checkbox" id="m_union"><span class="sw" style="background:#1baf7a"></span>合わせた線 統合</label>
<label><input type="checkbox" id="fx" checked><span class="sw" style="background:#e34948"></span>測位</label>
<span>点線＝徒歩の道、黄＝鉄道。ドラッグで移動、ホイールで拡大。<span id="info"></span></span>
<span>__ATTR__</span></div><canvas id="c"></canvas>
<script>
const D=__DATA__,c=document.getElementById('c'),g=c.getContext('2d'),$=id=>document.getElementById(id);
let cx=0,cy=0,k=0.05,drag=null;
const hms=t=>[t/3600|0,(t/60|0)%60,t%60].map(v=>String(v).padStart(2,'0')).join(':');
function line(p){g.beginPath();p.forEach((q,i)=>{const x=(q[0]-cx)*k+c.width/2,y=(cy-q[1])*k+c.height/2;i?g.lineTo(x,y):g.moveTo(x,y)});g.stroke()}
function draw(){g.clearRect(0,0,c.width,c.height);
 for(const [m,col] of [['osm','#9a9994'],['bvmap','#4a3aa7']]){if(!$('n_'+m).checked)continue;
  for(const [kind,p] of D.net[m]){g.strokeStyle=kind=='r'?'#eda100':col;g.lineWidth=1;g.setLineDash(kind=='f'?[4,3]:[]);line(p)}}
 g.setLineDash([]);
 for(const [m,col,w] of [['osm','#2a78d6',6],['bvmap','#eb6834',2.5],['union','#1baf7a',3]]){if(!D.match[m]||!$('m_'+m).checked)continue;
  g.strokeStyle=col;g.lineWidth=w;g.globalAlpha=.75;D.match[m].forEach(line);g.globalAlpha=1}
 if($('fx').checked){g.fillStyle='#e34948';const v=D.views[$('view').value];
  for(const part of D.fixes)for(const [t,x,y] of part){const on=t>=v.start&&t<=v.end;g.globalAlpha=on?1:.25;
   g.fillRect((x-cx)*k+c.width/2-1.5,(cy-y)*k+c.height/2-1.5,3,3)}g.globalAlpha=1}
 $('info').textContent=' 目盛り：100 px = '+Math.round(100/k)+' m'}
function fit(){const v=D.views[$('view').value];let a=1e9,b=-1e9,d=1e9,e=-1e9;
 for(const part of D.fixes)for(const [t,x,y] of part)if(t>=v.start&&t<=v.end){a=Math.min(a,x);b=Math.max(b,x);d=Math.min(d,y);e=Math.max(e,y)}
 cx=(a+b)/2;cy=(d+e)/2;k=Math.min(c.width/(b-a+150),c.height/(e-d+150));draw()}
D.views.forEach((v,i)=>$('view').add(new Option(v.name+' '+hms(v.start),i)));
function size(){c.width=innerWidth;c.height=innerHeight-$('bar').offsetHeight;fit()}
$('view').onchange=fit;document.querySelectorAll('input').forEach(i=>i.onchange=draw);
c.onpointerdown=e=>{drag=[e.clientX,e.clientY];c.setPointerCapture(e.pointerId)};c.onpointerup=()=>drag=null;
c.onpointermove=e=>{if(!drag)return;cx-=(e.clientX-drag[0])/k;cy+=(e.clientY-drag[1])/k;drag=[e.clientX,e.clientY];draw()};
c.onwheel=e=>{e.preventDefault();const f=Math.exp(-e.deltaY*.0015),r=c.getBoundingClientRect(),px=e.clientX-r.left-c.width/2,py=e.clientY-r.top-c.height/2;
 cx+=px/k-px/(k*f);cy-=py/k-py/(k*f);k*=f;draw()};
onresize=size;size();
</script>
"""

if __name__ == "__main__":
    main()
