#!/usr/bin/env python3
"""座標を含まない折れ線の図（横軸は道のりか時刻）を SVG にする、小さな道具。"""
from xml.sax.saxutils import escape

BLUE, ORANGE, INK, MUTED, GRID, SURFACE = "#2a78d6", "#eb6834", "#0b0b0b", "#52514e", "#e4e3df", "#fcfcfb"
AQUA, BAND = "#1baf7a", "#e9e8e4"


class Chart:
    def __init__(self, width, height, title, note):
        self.w, self.h = width, height
        self.body = [f'<rect width="{width}" height="{height}" fill="{SURFACE}"/>']
        self.text(16, 24, title, 15, INK, weight="bold")
        self.text(16, height - 10, note, 10, MUTED)

    def text(self, x, y, s, size=11, color=MUTED, anchor="start", weight="normal"):
        self.body.append(f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{color}" '
                         f'text-anchor="{anchor}" font-weight="{weight}">{escape(s)}</text>')

    def panel(self, top, height, xr, yr, xticks, yticks, label, ylab, left=56, right=16):
        x0, x1 = left, self.w - right
        X = lambda v: x0 + (v - xr[0]) / (xr[1] - xr[0]) * (x1 - x0)
        Y = lambda v: top + height - (v - yr[0]) / (yr[1] - yr[0]) * height
        self.text(x0, top - 8, label, 12, INK)
        for v in yticks:
            self.line(x0, Y(v), x1, Y(v), GRID, 1)
            self.text(x0 - 6, Y(v) + 4, "%g" % v, anchor="end")
        for v, s in xticks:
            self.line(X(v), top + height, X(v), top + height + 4, MUTED, 1)
            self.text(X(v), top + height + 16, s, anchor="middle")
        self.line(x0, Y(max(yr[0], 0)), x1, Y(max(yr[0], 0)), MUTED, 1)
        self.text(12, top + height / 2, ylab, 11, MUTED)
        return X, Y

    def line(self, a, b, c, d, color, width, dash=""):
        extra = f' stroke-dasharray="{dash}"' if dash else ""
        self.body.append(f'<line x1="{a:.1f}" y1="{b:.1f}" x2="{c:.1f}" y2="{d:.1f}" '
                         f'stroke="{color}" stroke-width="{width}"{extra}/>')

    def rect(self, x, y, w, h, color, title=""):
        t = f"<title>{escape(title)}</title>" if title else ""
        self.body.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" '
                         f'fill="{color}">{t}</rect>')

    def poly(self, pts, color, width=1.5, title=""):
        if len(pts) < 2:
            return
        p = " ".join("%.1f,%.1f" % q for q in pts)
        t = f"<title>{escape(title)}</title>" if title else ""
        self.body.append(f'<polyline fill="none" stroke="{color}" stroke-width="{width}" '
                         f'stroke-linejoin="round" points="{p}">{t}</polyline>')

    def dot(self, x, y, r, color, title=""):
        t = f"<title>{escape(title)}</title>" if title else ""
        self.body.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r:.1f}" fill="{color}" '
                         f'stroke="{SURFACE}" stroke-width="1">{t}</circle>')

    def bar(self, x, y0, y1, w, color, title=""):
        t = f"<title>{escape(title)}</title>" if title else ""
        self.body.append(f'<rect x="{x:.1f}" y="{min(y0, y1):.1f}" width="{w:.1f}" '
                         f'height="{abs(y1 - y0):.1f}" fill="{color}">{t}</rect>')

    def legend(self, x, y, items):
        for color, s in items:
            self.line(x, y - 4, x + 18, y - 4, color, 3)
            self.text(x + 23, y, s, 11, INK)
            x += 40 + 11 * len(s)

    def save(self, path):
        with open(path, "w", encoding="utf-8") as f:
            f.write(f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.w}" height="{self.h}" '
                    f'viewBox="0 0 {self.w} {self.h}" font-family="system-ui, sans-serif">'
                    + "".join(self.body) + "</svg>\n")
