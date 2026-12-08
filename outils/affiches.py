"""Les quatre affiches du site, dessinées par programme puis « imprimées » comme une sérigraphie.

Chaque encre est un calque en niveaux de gris (SVG) : le blanc est plein, les gris deviennent une trame de points. Les encres
sont posées l'une après l'autre, avec un léger décalage, des bords irréguliers et du grain.

    python outils/affiches.py            écrit web_cloud/fond-*.webp (demande playwright, numpy, pillow, scipy)
"""
from __future__ import annotations

import io
import math
import random
import sys
from pathlib import Path

import numpy as np
from PIL import Image
from playwright.sync_api import sync_playwright
from scipy.ndimage import gaussian_filter

W, H = 1800, 1200
OUT = Path(__file__).resolve().parent.parent / "web_cloud"
LIGHT = "#FFD24A"


def rgb(h):
    return np.array([int(h[i:i + 2], 16) for i in (1, 3, 5)], dtype=float)


def poly(pts, v=255):
    return f'<polygon points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in pts)}" fill="rgb({v},{v},{v})"/>'


def circ(x, y, r, v=255):
    return f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r:.1f}" fill="rgb({v},{v},{v})"/>'


def line(x1, y1, x2, y2, w, v=255, cap="butt"):
    return f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="rgb({v},{v},{v})" stroke-width="{w:.1f}" stroke-linecap="{cap}"/>'


def grad(name, stops, kind="v", **k):
    s = "".join(f'<stop offset="{o}" stop-color="rgb({v},{v},{v})"/>' for o, v in stops)
    if kind == "r":
        return f'<radialGradient id="{name}" gradientUnits="userSpaceOnUse" cx="{k["x"]}" cy="{k["y"]}" r="{k["r"]}">{s}</radialGradient>'
    return f'<linearGradient id="{name}" gradientUnits="userSpaceOnUse" x1="0" y1="{k["y1"]}" x2="0" y2="{k["y2"]}">{s}</linearGradient>'


def lamp(x, y, s=1.0, cols=4, rows=3):
    """Pylône et rampe de projecteurs."""
    mast = line(x, y, x, y + 520 * s, 11 * s) + line(x - 16 * s, y + 520 * s, x, y + 60 * s, 5 * s) + line(x + 16 * s, y + 520 * s, x, y + 60 * s, 5 * s)
    bulbs = "".join(circ(x + (c - (cols - 1) / 2) * 34 * s, y - (r - (rows - 1) / 2) * 32 * s, 13 * s) for c in range(cols) for r in range(rows))
    w, h = cols * 34 * s + 14 * s, rows * 32 * s + 12 * s
    return mast, f'<rect x="{x - w / 2}" y="{y - h / 2}" width="{w}" height="{h}" rx="{8 * s}" fill="#fff"/>', bulbs


def rays(x, y, n, r0, r1, spread=0.5, phase=0.0, v=255):
    out = ""
    for i in range(n):
        a, d = 2 * math.pi * (i + phase) / n, math.pi / n * spread
        out += poly([(x + r0 * math.cos(a), y + r0 * math.sin(a)), (x + r1 * math.cos(a - d), y + r1 * math.sin(a - d)),
                     (x + r1 * math.cos(a + d), y + r1 * math.sin(a + d))], v)
    return out


# ------------------------------------------------------------------ les quatre scènes : (fond, [(encre, svg, decalage, trame)])
def penalty():
    base, hor, cx = "#0A5138", 560, 900
    at = lambda x, z: (cx + x * 1500 / z, hor + 1500 * 0.62 / z * 1.0 * 100 / 100)      # sol : x en mètres, z en profondeur
    P = lambda x, z: (cx + x * 1080 / z, hor + 2500 / z)
    stripes = "".join(poly([P(-60, a), P(60, a), P(60, b), P(-60, b)]) for a, b in ((4.2, 5.6), (7.4, 9.8), (13, 17.5), (25, 40)))
    fade = grad("f", [(0, 255), (0.55, 190), (1, 0)], y1=hor, y2=1010)
    g1, g2 = grad("g1", [(0, 235), (0.35, 110), (1, 0)], "r", x=330, y=210, r=560), grad("g2", [(0, 235), (0.35, 110), (1, 0)], "r", x=1470, y=210, r=560)
    m1, box1, b1 = lamp(330, 210, 1.05)
    m2, box2, b2 = lamp(1470, 210, 1.05)
    rnd = random.Random(4)
    stand = f'<path d="M0 {hor} L0 395 Q 900 300 1800 395 L1800 {hor} Z" fill="rgb(120,120,120)"/><path d="M0 395 Q 900 300 1800 395 L1800 372 Q 900 272 0 372 Z" fill="#fff"/>'
    crowd = "".join(circ(x + rnd.uniform(-5, 5), y - 92 * (1 - ((x - 900) / 900) ** 2) * 0.55 + rnd.uniform(-4, 4), rnd.uniform(4.5, 7))
                    for y in range(425, hor - 8, 21) for x in range(8, 1800, 22) if rnd.random() < 0.62)
    gz, gl, gr, top = 11.2, P(-3.66, 11.2), P(3.66, 11.2), 2.44 * 1080 / 11.2
    bk = (hor + 2500 / 13.6)
    net = ""
    for i in range(0, 25):
        x = gl[0] + (gr[0] - gl[0]) * i / 24
        net += line(x, gl[1] - top, cx + (x - cx) * 0.86, gl[1] - top * 0.86, 2.2, 190) + line(cx + (x - cx) * 0.86, gl[1] - top * 0.86, cx + (x - cx) * 0.84, bk, 2.2, 190)
    for i in range(0, 10):
        y = gl[1] - top * 0.86 + (bk - gl[1] + top * 0.86) * i / 9
        net += line(cx + (gl[0] - cx) * 0.86, y, cx + (gr[0] - cx) * 0.86, y, 2.2, 190)
        net += line(gl[0], gl[1] - top + top * i / 9, cx + (gl[0] - cx) * 0.86, y, 2, 170) + line(gr[0], gr[1] - top + top * i / 9, cx + (gr[0] - cx) * 0.86, y, 2, 170)
    posts = line(*gl, gl[0], gl[1] - top, 13) + line(*gr, gr[0], gr[1] - top, 13) + line(gl[0] - 6, gl[1] - top, gr[0] + 6, gr[1] - top, 13)
    L = lambda a, b, w: poly([a, b, (b[0], b[1] + w), (a[0], a[1] + w)])
    marks = L(P(-60, gz), P(60, gz), 7)
    a, b, c, d = P(-9.16, gz), P(-9.16, 9.1), P(9.16, 9.1), P(9.16, gz)
    marks += line(*a, *b, 9) + line(*d, *c, 9) + L(b, c, 11)
    bx, by, br = cx, 800, 128
    spot = f'<ellipse cx="{bx}" cy="{by + br - 6}" rx="196" ry="30" fill="#fff"/>'
    pent = lambda x, y, r, rot, sx=1.0, tilt=0.0: "".join([f'<g transform="translate({x:.1f} {y:.1f}) rotate({tilt}) scale({sx} 1)">' + poly([(r * math.cos(rot + 2 * math.pi * i / 5), r * math.sin(rot + 2 * math.pi * i / 5)) for i in range(5)]) + "</g>"])
    ball_dark, seams = pent(bx, by - 6, 44, -math.pi / 2), ""
    for i in range(5):
        t = -math.pi / 2 + 2 * math.pi * i / 5
        seams += line(bx + 42 * math.cos(t), by - 6 + 42 * math.sin(t), bx + 92 * math.cos(t), by - 6 + 92 * math.sin(t), 6)
        ball_dark += pent(bx + 112 * math.cos(t), by - 6 + 112 * math.sin(t), 37, t + math.pi, 1, 0)
        u = t + math.pi / 5
        seams += line(bx + 92 * math.cos(t), by - 6 + 92 * math.sin(t), bx + 101 * math.cos(u), by - 6 + 101 * math.sin(u), 5)
        seams += line(bx + 92 * math.cos(t + 2 * math.pi / 5), by - 6 + 92 * math.sin(t + 2 * math.pi / 5), bx + 101 * math.cos(u), by - 6 + 101 * math.sin(u), 5)
        seams += line(bx + 101 * math.cos(u), by - 6 + 101 * math.sin(u), bx + 130 * math.cos(u), by - 6 + 130 * math.sin(u), 5)
    clip = f'<clipPath id="b"><circle cx="{bx}" cy="{by}" r="{br}"/></clipPath>'
    shade = grad("s", [(0, 0), (0.62, 0), (1, 165)], "r", x=bx - 40, y=by - 55, r=205)
    shadow = f'<ellipse cx="{bx}" cy="{by + br - 2}" rx="150" ry="19" fill="#fff"/>'
    sky = grad("k", [(0, 0), (0.45, 40), (1, 120)], y1=0, y2=hor)
    return base, [
        ("#14805A", f'<defs>{sky}</defs><rect width="{W}" height="{hor}" fill="url(#k)"/>', 0, 9),
        (LIGHT, f'<defs>{g1}{g2}</defs><g><rect width="1800" height="{hor}" fill="url(#g1)" /></g><g style="mix-blend-mode:screen"><rect width="1800" height="{hor}" fill="url(#g2)"/></g>', 2, 11),
        ("#083F2C", stand.replace("rgb(120,120,120)", "#fff") + m1 + m2 + box1 + box2, 0, 8),
        ("#2BB673", crowd, 3, 8),
        ("#1FA463", f'<defs>{fade}<mask id="m"><rect y="{hor}" width="{W}" height="700" fill="url(#f)"/></mask></defs><rect y="{hor}" width="{W}" height="14" fill="#fff"/><g mask="url(#m)">{stripes}</g>', 0, 8),
        ("#F4F8EF", b1 + b2 + net, 0, 6), ("#F4F8EF", marks + posts + spot, 0, 8),
        ("#083F2C", shadow, 4, 8), ("#F4F8EF", circ(bx, by, br), 0, 8),
        (LIGHT, f'<defs>{clip}{shade}</defs><g clip-path="url(#b)"><rect x="700" y="600" width="400" height="400" fill="url(#s)"/></g>', 0, 8),
        ("#083F2C", f'<defs>{clip}</defs><g clip-path="url(#b)">{ball_dark}{seams}</g>', 2, 8)]


def ciel():
    base, rot = "#20308F", -14
    cx, cy, u = 900, 500, 15.5                       # u : pixels par mètre
    g = f'<g transform="rotate({rot} {cx} {cy})">'
    stripes = "".join(f'<rect x="{cx + (i * 2) * 5.5 * u - 5.5 * u / 2:.0f}" y="-700" width="{5.5 * u:.0f}" height="2600" fill="#fff"/>' for i in range(-9, 10))
    fade = grad("f", [(0, 255), (0.52, 225), (0.86, 0)], y1=0, y2=H)
    ring = lambda r, w, x=cx, y=cy: f'<circle cx="{x}" cy="{y}" r="{r}" fill="none" stroke="#fff" stroke-width="{w}"/>'
    X, Y = 52.5 * u, 34 * u
    marks = line(cx, cy - Y, cx, cy + Y, 7) + ring(9.15 * u, 7) + circ(cx, cy, 10)
    marks += f'<rect x="{cx - X}" y="{cy - Y}" width="{2 * X}" height="{2 * Y}" fill="none" stroke="#fff" stroke-width="7"/>'
    for s in (-1, 1):
        for d, h in ((16.5, 20.16), (5.5, 9.16)):
            marks += f'<rect x="{min(cx + s * X, cx + s * (X - d * u))}" y="{cy - h * u}" width="{d * u}" height="{2 * h * u}" fill="none" stroke="#fff" stroke-width="7"/>'
        marks += circ(cx + s * (X - 11 * u), cy, 8)
    rnd = random.Random(11)
    A = [(-21, -3), (-14, -17), (-13, 12), (-7, -7), (-5.5, 19), (3, -14.5), (9, 4), (15.5, -22), (18, 15)]
    B = [(22, -5), (17, -12), (14, 9), (6.5, -5), (5, 22), (-3, 6.5), (-9.5, -12), (-17, 3.5), (-1.5, -23)]
    shadows, a_p, b_p, hair = "", "", "", ""
    sx, sy = 8.6 * u, 5.2 * u
    for k, (px, py) in enumerate(A + B):
        x, y = cx + px * u, cy + py * u
        L = math.hypot(sx, sy)
        nx, ny = -sy / L, sx / L
        leg = rnd.choice((-1, 1)) * 7
        shadows += poly([(x + nx * 8, y + ny * 8), (x - nx * 8, y - ny * 8), (x + sx * 0.62 - nx * 15, y + sy * 0.62 - ny * 15), (x + sx * 0.62 + nx * 15, y + sy * 0.62 + ny * 15)])
        shadows += circ(x + sx * 0.76, y + sy * 0.76, 13) + line(x + sx * .4, y + sy * .4, x + sx * .5 + nx * 34, y + sy * .5 + ny * 34 + leg, 9, 255, "round") + line(x + sx * .4, y + sy * .4, x + sx * .5 - nx * 34, y + sy * .5 - ny * 34 - leg, 9, 255, "round")
        body = f'<ellipse cx="{x}" cy="{y}" rx="19" ry="12" transform="rotate({rnd.uniform(0, 180):.0f} {x} {y})" fill="#fff"/>'
        if k < len(A):
            a_p += body
        else:
            b_p += body
        hair += circ(x, y, 6.5)
    ball = circ(cx + 1.6 * u, cy + 1.2 * u, 8.5)
    M = f'<defs>{fade}<mask id="m"><rect width="{W}" height="{H}" fill="url(#f)"/></mask></defs>'
    glow = grad("q", [(0, 150), (0.5, 60), (1, 0)], "r", x=250, y=-60, r=1050)
    return base, [
        ("#3F5FD6", f'{M}<g mask="url(#m)">{g}{stripes}</g></g>', 0, 9),
        ("#86A8FF", f'<defs>{glow}</defs><rect width="{W}" height="{H}" fill="url(#q)"/>', 2, 10),
        ("#F2F5FF", f'{M}<g mask="url(#m)">{g}{marks}</g></g>', 0, 7),
        ("#141F66", f'{M}<g mask="url(#m)">{g}{shadows}</g></g>', 3, 8),
        (LIGHT, f'{g}{a_p}</g>', 0, 8), ("#F2F5FF", f'{g}{b_p}</g>', 0, 8), ("#141F66", f'{g}{hair}</g>', 0, 8), ("#FF6B4A", f'{g}{ball}</g>', 0, 8)]


def tribune():
    base = "#84194A"
    rnd = random.Random(21)
    sky = grad("k", [(0, 30), (0.55, 120), (1, 200)], y1=0, y2=760)
    def puff(x0, y0, n, lean, r0, r1, seed, h):
        q, out = random.Random(seed), []
        for i in range(n):
            t = i / (n - 1)
            out.append((x0 + lean * t + q.uniform(-1, 1) * (30 + 150 * t), y0 - h * t + q.uniform(-18, 18), r0 + (r1 - r0) * t ** 0.8 * q.uniform(0.72, 1.12)))
        return out
    clouds = [puff(690, 770, 26, -190, 40, 150, 3, 620), puff(1090, 770, 28, 210, 42, 165, 8, 660), puff(890, 780, 22, 20, 36, 130, 15, 520)]
    body = "".join(circ(x, y, r) for c in clouds for x, y, r in c)
    allp = [c for cl in clouds for c in cl]

    def crescents(angle, thick, keep, inner):
        """Croissants sur le bord des volutes, du côté de la lumière ou de l'ombre."""
        q, out, a = random.Random(keep), "", math.radians(angle)
        for x, y, r in allp:
            mx, my = x + r * 0.9 * math.cos(a), y + r * 0.9 * math.sin(a)
            hidden = sum((mx - X) ** 2 + (my - Y) ** 2 < (R * 0.97) ** 2 for X, Y, R in allp if (X, Y, R) != (x, y, r))
            if hidden and not (hidden <= 3 and q.random() < inner):
                continue
            d = r * thick
            out += f'<path fill-rule="evenodd" d="M{x - r} {y} a{r} {r} 0 1 0 {2 * r} 0 a{r} {r} 0 1 0 {-2 * r} 0 Z" fill="#fff" mask="url(#c{len(masks)})"/>'
            masks.append(f'<mask id="c{len(masks)}"><rect width="{W}" height="{H}" fill="#fff"/>{circ(x - d * math.cos(a), y - d * math.sin(a), r * 1.02, 0)}</mask>')
        return out

    masks = []
    dark = crescents(48, 0.17, 5, 0.42)
    lite = crescents(-132, 0.22, 9, 0.5)
    MK = f"<defs>{''.join(masks)}</defs>"
    edge = "".join(circ(x + r * 0.16, y + r * 0.2, r * 0.97) for c in clouds for x, y, r in c)
    roof = '<path d="M0 150 L520 262 L520 300 L0 214 Z M1800 150 L1280 262 L1280 300 L1800 214 Z" fill="#fff"/>' + "".join(line(x, 150 + x * 0.215, x + 70, 214 + x * 0.165, 6) for x in range(0, 500, 70)) + "".join(line(1800 - x, 150 + x * 0.215, 1730 - x, 214 + x * 0.165, 6) for x in range(0, 500, 70))
    lamps = "".join(circ(40 + i * 62, 232 + i * 11.2, 17) + circ(1760 - i * 62, 232 + i * 11.2, 17) for i in range(8))
    glow = grad("g", [(0, 200), (0.4, 80), (1, 0)], "r", x=260, y=280, r=430) + grad("h", [(0, 200), (0.4, 80), (1, 0)], "r", x=1540, y=280, r=430)

    def fan(x, y, s, up, q):
        """Supporter de dos : tête, épaules, bras levés ou non."""
        o = circ(x, y - 78 * s, 27 * s) + f'<path d="M{x - 62 * s} {y + 260 * s} Q{x - 66 * s} {y - 44 * s} {x - 20 * s} {y - 48 * s} L{x + 20 * s} {y - 48 * s} Q{x + 66 * s} {y - 44 * s} {x + 62 * s} {y + 260 * s} Z" fill="#fff"/>'
        if up:
            for sd in (-1, 1):
                ex, ey = x + sd * (74 + q.uniform(-10, 14)) * s, y - (96 + q.uniform(-12, 12)) * s
                hx, hy = x + sd * (60 + q.uniform(-14, 26)) * s, y - (182 + q.uniform(-20, 20)) * s
                o += line(x + sd * 46 * s, y - 24 * s, ex, ey, 23 * s, 255, "round") + line(ex, ey, hx, hy, 19 * s, 255, "round") + circ(hx, hy - 5 * s, 12.5 * s)
        return o

    far = "".join(fan(x + rnd.uniform(-9, 9), 770 + rnd.uniform(-10, 10), 0.5, rnd.random() < 0.5, rnd) for x in range(0, 1830, 62))
    mid = "".join(fan(x + rnd.uniform(-12, 12), 868 + rnd.uniform(-12, 12), 0.78, rnd.random() < 0.5, rnd) for x in range(-20, 1860, 104))
    scarf_o, scarf_s, near, hands = "", "", "", ""
    for x, s, up in ((90, 1.15, 0), (285, 1.2, 1), (520, 1.18, 0), (900, 1.34, 2), (1270, 1.2, 0), (1500, 1.2, 1), (1710, 1.15, 0)):
        y = 1010 + (s - 1.2) * 60
        near += fan(x, y, s, False, rnd)
        if up:
            w, top = 176 * s, y - 214 * s
            hands += line(x - 46 * s, y - 24 * s, x - 108 * s, y - 112 * s, 25 * s, 255, "round") + line(x - 108 * s, y - 112 * s, x - w * 0.86, top + 12, 21 * s, 255, "round")
            hands += line(x + 46 * s, y - 24 * s, x + 108 * s, y - 112 * s, 25 * s, 255, "round") + line(x + 108 * s, y - 112 * s, x + w * 0.86, top + 12, 21 * s, 255, "round")
            sag, th = 26 * s, 44 * s
            up_y = lambda t: top + sag * (1 - (2 * t - 1) ** 2)
            n, x0, x1 = 12, x - w, x + w
            for i in range(n):
                a, b = i / n, (i + 1) / n
                q = poly([(x0 + (x1 - x0) * a, up_y(a)), (x0 + (x1 - x0) * b, up_y(b)), (x0 + (x1 - x0) * b, up_y(b) + th), (x0 + (x1 - x0) * a, up_y(a) + th)])
                scarf_o += q
                scarf_s += q if i % 2 else ""
            for e, sg in ((x0, -1), (x1, 1)):
                scarf_o += "".join(line(e, top + 5 + k * th / 6, e + sg * 20 * s, top + 9 + k * th / 6, 4 * s) for k in range(6))
    flares = "".join(circ(x, y, 15) + rays(x, y, 10, 20, 62, 0.42, 0.3) for x, y in ((690, 768), (1090, 766), (890, 786)))
    low = grad("z", [(0, 0), (1, 255)], y1=930, y2=1110)
    return base, [
        ("#C22E5E", f'<defs>{sky}</defs><rect width="{W}" height="800" fill="url(#k)"/>', 0, 10),
        (LIGHT, f'<defs>{glow}</defs><rect width="{W}" height="800" fill="url(#g)"/><g style="mix-blend-mode:screen"><rect width="{W}" height="800" fill="url(#h)"/></g>', 2, 11),
        ("#5C0F35", roof, 0, 8), ("#FFF1EC", lamps, 0, 8),
        ("#A3234F", edge, 5, 8), ("#FF5D48", body, 0, 8), ("#D93A50", MK + dark, 0, 8), ("#FFB48A", MK + lite, 0, 8),
        ("#B02355", far, 0, 8), (LIGHT, flares, 0, 8), ("#6A1140", mid, 0, 8),
        (LIGHT, scarf_o, 3, 8), ("#FF5D48", scarf_s, 0, 8), ("#4D0B2C", hands + near, 0, 8),
        (base, f'<defs>{low}</defs><rect y="930" width="{W}" height="280" fill="url(#z)"/>', 0, 8)]


def tunnel():
    base, vx, vy = "#8A3810", 900, 470
    ow, oh = 236, 214                                # demi-ouverture
    fr = [1.0, 1.32, 1.78, 2.42, 3.35, 4.7, 6.8]
    R = lambda k: (vx - ow * k, vy - oh * k * 0.92, vx + ow * k, vy + oh * k)
    def arch(k, floor=None):
        x0, y0, x1, y1 = R(k)
        y1 = floor or y1
        r = (x1 - x0) * 0.2
        return f"M{x0} {y1} L{x0} {y0 + r} Q{x0} {y0} {x0 + r} {y0} L{x1 - r} {y0} Q{x1} {y0} {x1} {y0 + r} L{x1} {y1} Z"
    ribs = "".join(f'<path fill-rule="evenodd" d="{arch(fr[i + 1])} {arch(fr[i + 1] * 0.93, R(fr[i + 1])[3])}" fill="#fff"/>' for i in range(len(fr) - 1))
    wall = "".join(f'<path fill-rule="evenodd" d="{arch(fr[i + 1])} {arch(fr[i])}" fill="rgb({v},{v},{v})"/>' for i, v in enumerate((215, 165, 120, 80, 45, 20)))
    x0, y0, x1, y1 = R(1)
    opening = f'<path d="{arch(1)}" fill="#fff"/>'
    clip = f'<clipPath id="o"><path d="{arch(1)}"/></clipPath>'
    sky = grad("k", [(0, 60), (1, 220)], y1=y0, y2=vy)
    stand = f'<path d="M{x0} {vy + 8} L{x0} {vy - 62} Q{vx} {vy - 112} {x1} {vy - 62} L{x1} {vy + 8} Z" fill="#fff"/>'
    rnd = random.Random(5)
    crowd = "".join(circ(x + rnd.uniform(-3, 3), y - 34 * (1 - ((x - vx) / ow) ** 2) + rnd.uniform(-2, 2), 3.6) for y in range(int(vy) - 44, int(vy) + 4, 11) for x in range(int(x0) + 6, int(x1), 11) if rnd.random() < 0.7)
    masts = "".join(line(vx + s * 150, vy - 40, vx + s * 150, vy - 168, 6) + f'<rect x="{vx + s * 150 - 29}" y="{vy - 190}" width="58" height="30" rx="4" fill="#fff"/>' for s in (-1, 1))
    grass = f'<rect x="{x0}" y="{vy + 8}" width="{2 * ow}" height="{oh}" fill="#fff"/>'
    gl = "".join(poly([(vx + a * 60, vy + 8), (vx + b * 60, vy + 8), (vx + b * 420, y1), (vx + a * 420, y1)]) for a, b in ((-4, -3), (-2, -1), (0, 1), (2, 3)))
    chalk = line(x0, vy + 74, x1, vy + 74, 7) + line(vx, vy + 74, vx, vy + 8, 4) + f'<ellipse cx="{vx}" cy="{vy + 30}" rx="92" ry="15" fill="none" stroke="#fff" stroke-width="4"/>'
    steps = "".join(poly([(vx - ow * (1 + .1 * i), y1 + 24 * i), (vx + ow * (1 + .1 * i), y1 + 24 * i), (vx + ow * (1.05 + .1 * i), y1 + 24 * i + 12), (vx - ow * (1.05 + .1 * i), y1 + 24 * i + 12)]) for i in range(0, 4))
    fy = grad("f", [(0, 255), (0.5, 120), (1, 0)], y1=y1 + 80, y2=1010)
    beam = poly([(vx - ow * 1.3, y1 + 90), (vx + ow * 1.3, y1 + 90), (vx + 760, 1060), (vx - 760, 1060)])
    floor = f'<defs>{fy}<mask id="m"><rect y="{y1}" width="{W}" height="600" fill="url(#f)"/></mask></defs><g mask="url(#m)">{beam}</g>'
    boards = "".join(line(vx + k * 84, y1 + 92, vx + k * 330, 1200, 4 + abs(k) * .4) for k in range(-8, 9))
    lights = ""
    for i in range(1, 6):
        k = (fr[i] * fr[i + 1]) ** 0.5
        a = R(k)
        w = 34 * k
        lights += poly([(vx - w, a[1] + 8 * k), (vx + w, a[1] + 8 * k), (vx + w * 1.14, a[1] - 3 * k), (vx - w * 1.14, a[1] - 3 * k)])
    px, py, s = vx, y1 - 6, 1.12                      # joueur de dos, sur la dernière marche
    man = circ(px, py - 188 * s, 17 * s) + f'<path d="M{px - 34 * s} {py - 152 * s} Q{px} {py - 172 * s} {px + 34 * s} {py - 152 * s} L{px + 28 * s} {py - 78 * s} L{px - 28 * s} {py - 78 * s} Z" fill="#fff"/>'
    man += f'<path d="M{px - 29 * s} {py - 80 * s} L{px + 29 * s} {py - 80 * s} L{px + 33 * s} {py - 46 * s} L{px + 4 * s} {py - 46 * s} L{px} {py - 60 * s} L{px - 4 * s} {py - 46 * s} L{px - 33 * s} {py - 46 * s} Z" fill="#fff"/>'
    man += line(px - 18 * s, py - 50 * s, px - 20 * s, py, 14 * s, 255, "round") + line(px + 18 * s, py - 50 * s, px + 20 * s, py, 14 * s, 255, "round")
    man += line(px - 31 * s, py - 146 * s, px - 48 * s, py - 106 * s, 12 * s, 255, "round") + line(px - 48 * s, py - 106 * s, px - 40 * s, py - 76 * s, 10 * s, 255, "round")
    man += line(px + 31 * s, py - 146 * s, px + 50 * s, py - 112 * s, 12 * s, 255, "round") + line(px + 50 * s, py - 112 * s, px + 46 * s, py - 84 * s, 10 * s, 255, "round")
    ball = circ(px + 50 * s, py - 70 * s, 16 * s)
    long = poly([(px - 24, py + 20), (px + 24, py + 20), (px + 96, 985), (px - 96, 985)])
    sh = grad("w", [(0, 255), (1, 0)], y1=py, y2=985)
    return base, [
        ("#C25A1A", wall, 0, 10), ("#6B2809", ribs, 0, 8), (LIGHT, floor, 0, 10), ("#6B2809", f'<g opacity="1">{boards}</g>', 2, 8),
        (LIGHT, lights, 0, 8), (LIGHT, opening, 0, 8), ("#FFF6E4", f'<defs>{clip}{sky}</defs><g clip-path="url(#o)"><rect x="{x0}" y="{y0}" width="{2 * ow}" height="{vy - y0}" fill="url(#k)"/></g>', 0, 8),
        ("#F58A2E", f'<defs>{clip}</defs><g clip-path="url(#o)">{stand}{masts}</g>', 0, 8), ("#FFF6E4", f'<defs>{clip}</defs><g clip-path="url(#o)">{crowd}</g>', 1, 8),
        ("#2E9E5B", f'<defs>{clip}</defs><g clip-path="url(#o)">{grass}</g>', 0, 8), ("#55BF75", f'<defs>{clip}</defs><g clip-path="url(#o)">{gl}</g>', 0, 8),
        ("#FFF6E4", f'<defs>{clip}</defs><g clip-path="url(#o)">{chalk}</g>', 0, 8), ("#F58A2E", steps, 0, 8),
        ("#6B2809", f'<defs>{sh}<mask id="n"><rect width="{W}" height="{H}" fill="url(#w)"/></mask></defs><g mask="url(#n)">{long}</g>', 0, 9),
        ("#4A1A05", man, 0, 8), ("#FFF6E4", ball, 0, 8)]


SCENES = {"play": penalty, "statpicks": ciel, "boost": tribune, "learn": tunnel}


# ------------------------------------------------------------------ impression
def screen(period: float, angle: float) -> np.ndarray:
    y, x = np.mgrid[0:H, 0:W]
    a = math.radians(angle)
    u, v = (x * math.cos(a) + y * math.sin(a)) * 2 * math.pi / period, (-x * math.sin(a) + y * math.cos(a)) * 2 * math.pi / period
    return (np.cos(u) * np.cos(v) + 1) / 2


def print_poster(page, name: str) -> None:
    base, layers = SCENES[name]()
    rng = np.random.default_rng(7)
    fine, wide = rng.normal(0, 1, (H, W)), gaussian_filter(rng.normal(0, 1, (H, W)), 2.2)
    wide /= wide.std()
    speck = gaussian_filter(rng.normal(0, 1, (H, W)), 1.1)
    speck /= speck.std()
    img = np.ones((H, W, 3)) * rgb(base)
    for n, (ink, svg, shift, period) in enumerate(layers):
        page.set_content(f'<body style="margin:0;background:#000"><svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">{svg}</svg>')
        m = np.asarray(Image.open(io.BytesIO(page.screenshot(clip={"x": 0, "y": 0, "width": W, "height": H}))).convert("L"), dtype=float) / 255
        if shift:
            m = np.roll(np.roll(m, shift, 1), -shift // 2, 0)
        m = np.clip(gaussian_filter(m, 0.9) + wide * 0.035, 0, 1)                           # bords irréguliers
        dots = screen(period, 22 + 17 * (n % 4))
        a = np.where(m > 0.965, 1.0, np.clip((m - (1 - dots) * 0.98) * 7 + 0.5, 0, 1) * (m > 0.02))      # trame de points
        a = np.where((m > 0.9) & (m <= 0.965), np.maximum(a, 0.96), a)
        a = a * (1 - 0.55 * (speck > 2.35)) * 0.985                                         # petits manques d'encre
        img = img * (1 - a[..., None]) + rgb(ink) * a[..., None]
    img = img + fine[..., None] * 1.6 + wide[..., None] * 1.6
    # le bas se fond exactement dans la couleur de la page
    t = np.clip((np.arange(H) - 905) / (1165 - 905), 0, 1) ** 1.4
    img = img * (1 - t[:, None, None]) + rgb(base) * t[:, None, None]
    im = Image.fromarray(np.clip(img, 0, 255).astype("uint8"))
    im.resize((1500, 1000), Image.LANCZOS).save(OUT / f"fond-{name}.webp", quality=52, method=6)
    im.crop((390, 0, 1410, H)).resize((816, 960), Image.LANCZOS).save(OUT / f"fond-{name}-m.webp", quality=50, method=6)
    if name == "play":            # icône de l'application : le ballon sur le point de penalty
        for f, px, half in (("icon-192", 192, 205), ("icon-512", 512, 205), ("apple-touch-icon", 180, 205), ("icon-maskable", 512, 262)):
            im.crop((900 - half, 788 - half, 900 + half, 788 + half)).resize((px, px), Image.LANCZOS).save(OUT / f"{f}.png", optimize=True)
    print(name, (OUT / f"fond-{name}.webp").stat().st_size // 1024, "ko", (OUT / f"fond-{name}-m.webp").stat().st_size // 1024, "ko (téléphone)")


if __name__ == "__main__":
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(viewport={"width": W, "height": H})
        for s in sys.argv[1:] or SCENES:
            print_poster(page, s)
        b.close()
