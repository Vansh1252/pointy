"""Layouts for the diagrams, charts and freehand drawings Pointy draws (the UI animates them)."""
import math
import re
import xml.etree.ElementTree as ET

import numpy as np

from . import marks
from . import style


def _flow_layers(ids, edges):
    """Column for each node: longest path from a starting node (loops can't push past the last column)."""
    layer = {i: 0 for i in ids}
    for _ in range(len(ids)):
        changed = False
        for a, b in edges:
            if layer[a] + 1 > layer[b] and layer[a] + 1 < len(ids):
                layer[b], changed = layer[a] + 1, True
        if not changed:
            break
    return layer


def _arrow_strokes(a, b, bend=0.12, below=False):
    """A hand-drawn arrow from a to b (canvas px): a slightly curved shaft and two wings."""
    a, b = np.array(a, float), np.array(b, float)
    d = b - a
    dist = max(1e-6, float(np.hypot(*d)))
    normal = np.array([-d[1], d[0]]) / dist
    ctrl = a + d * 0.5 + (np.array([0.0, style.px(70)]) if below else normal * dist * bend)
    shaft = style.bezier(a, ctrl, b, 22)
    ang = math.atan2(*(b - shaft[-4])[::-1])
    wing = style.px(11)
    wings = [np.array([b, b - wing * np.array([math.cos(ang + s), math.sin(ang + s)])]) for s in (0.5, -0.5)]
    return [shaft] + wings


def _piece(strokes, texts, dur=0.75):
    lengths = [float(np.sum(np.hypot(*np.diff(ln, axis=0).T))) for ln in strokes]
    return {"lines": strokes, "lengths": lengths, "total": max(1e-6, sum(lengths)),
            "texts": texts, "t0": None, "dur": dur}


NODE_KINDS = ("flow", "timeline", "mindmap")  # narrated: each part is drawn while its sentence is spoken
DATA_KINDS = ("bars", "pie", "line", "picture")  # draw themselves, one piece after another


def _ring(center, rx, ry=None, turns=1.04, n=80):
    """A hand-drawn circle or ellipse: a little more than once round, with a slight wobble."""
    a = -math.pi / 2 + np.linspace(0, 2 * math.pi * turns, n)
    wobble = 1 + 0.02 * np.sin(3 * a + 1.3)
    return np.column_stack([center[0] + rx * wobble * np.cos(a), center[1] + (ry or rx) * wobble * np.sin(a)])


def _label(x, y, text, width, where="center"):
    """Up to two wrapped lines of a label, centred on x: around y, ending just above y, or starting below y."""
    f = style.SK_NODE
    lines = [" ".join(ln) for ln in style.wrap(text.split(), f, width)[:2]]
    lh = sum(f.getmetrics())
    if where == "above":
        return [(x, y - (len(lines) - 1 - i) * lh, ln, f, style.PAPER, "ms") for i, ln in enumerate(lines)]
    top = y - lh * len(lines) / 2 if where == "center" else y
    return [(x, top + i * lh, ln, f, style.PAPER, "ma") for i, ln in enumerate(lines)]


def sketch_layout(spec, screen_w):
    """Turn a sketch spec into a card size and drawable pieces (canvas px, supersampled)."""
    pad, title_h = style.px(28), style.px(48)
    return LAYOUTS[spec["kind"]](spec, screen_w, pad, title_h)


def _flow(spec, screen_w, pad, title_h):
    """Boxes in columns by arrow order, arrows between them."""
    pieces = []
    nodes = spec["nodes"]
    edges = [(e["from"], e["to"], e.get("label", "")) for e in spec["edges"]]
    ids = [n["id"] for n in nodes]
    if not edges:  # no arrows given: read the boxes as a chain, in order
        edges = [(ids[i], ids[i + 1], "") for i in range(len(ids) - 1)]
    layer = _flow_layers(ids, [(a, b) for a, b, _ in edges if a != b])
    cols = max(layer.values()) + 1
    rows = max(sum(1 for i in ids if layer[i] == c) for c in range(cols))
    label_w = max((style.SK_SMALL.getlength(lbl[:24]) for _, _, lbl in edges if lbl), default=0)
    bw, bh, gx, gy = style.px(136), style.px(62), max(style.px(56), round(label_w) + style.px(20)), style.px(34)
    width = pad * 2 + cols * bw + (cols - 1) * gx
    scale = min(1.0, screen_w * style.SS * 0.92 / width)  # a wide flow shrinks to fit the screen
    bw, bh, gx, gy = (round(v * scale) for v in (bw, bh, gx, gy))
    W = pad * 2 + cols * bw + (cols - 1) * gx
    H = title_h + pad + rows * bh + (rows - 1) * gy + pad
    rects, used = {}, {}
    for n in nodes:
        c = layer[n["id"]]
        r = used.get(c, 0)
        used[c] = r + 1
        col_rows = sum(1 for i in ids if layer[i] == c)
        y0 = title_h + pad + (rows - col_rows) * (bh + gy) / 2 + r * (bh + gy)
        x0 = pad + c * (bw + gx)
        rects[n["id"]] = (x0, y0, x0 + bw, y0 + bh)
    for n in sorted(nodes, key=lambda n: (layer[n["id"]], ids.index(n["id"]))):
        x1, y1, x2, y2 = rects[n["id"]]
        strokes = marks.ink_path("box", (x1 + style.px(4), y1 + style.px(4), x2 - style.px(4), y2 - style.px(4)))
        texts = _label((x1 + x2) / 2, (y1 + y2) / 2, n["label"], bw - style.px(18))
        for a, b, label in edges:  # arrows into this box
            if b != n["id"] or a not in rects or a == b:
                continue
            ax1, ay1, ax2, ay2 = rects[a]
            if layer[b] > layer[a]:
                start, end, below = (ax2 + style.px(6), (ay1 + ay2) / 2), (x1 - style.px(8), (y1 + y2) / 2), False
            elif layer[b] == layer[a]:
                start, end, below = ((ax1 + ax2) / 2, ay2 + style.px(6)), ((x1 + x2) / 2, y1 - style.px(8)), False
            else:  # a loop back to an earlier step: curve underneath
                start, end, below = ((ax1 + ax2) / 2, ay2 + style.px(6)), ((x1 + x2) / 2, y2 + style.px(8)), True
            strokes = _arrow_strokes(start, end, below=below) + strokes
            if label:
                mid = (np.array(start) + np.array(end)) / 2
                texts.append((mid[0], mid[1] - style.px(16), label[:24], style.SK_SMALL, style.MUTED_RGB, "ms"))
        pieces.append({**_piece(strokes, texts), "id": n["id"]})
    return W, H, pieces


def _timeline(spec, screen_w, pad, title_h):
    """Events left to right on a line, labels alternating above and below."""
    nodes = spec["nodes"]
    step = min(style.px(160), round((screen_w * style.SS * 0.92 - pad * 2 - style.px(120)) / max(1, len(nodes) - 1)))
    W = pad * 2 + style.px(120) + step * (len(nodes) - 1)
    line_h = sum(style.SK_NODE.getmetrics())
    line_y = title_h + style.px(12) + style.px(22) + 2 * line_h  # room for two-line labels above
    H = line_y + style.px(22) + 2 * line_h + pad              # and below
    pieces = [{**_piece([np.array([[pad, line_y], [W - pad, line_y]], float)], [], dur=0.5), "id": "axis"}]
    for i, n in enumerate(nodes):
        x = pad + style.px(60) + i * step
        dot = _ring((x, line_y), style.px(8))
        above = i % 2 == 0  # alternate above and below, so long labels don't collide
        texts = _label(x, line_y - style.px(22) if above else line_y + style.px(22), n["label"], step - style.px(12),
                       "above" if above else "below")
        pieces.append({**_piece([dot], texts, dur=0.5), "id": n["id"]})
    return W, H, pieces


def _mindmap(spec, screen_w, pad, title_h):
    """The first idea in the middle, the others around it, each joined to the centre."""
    centre, *rest = spec["nodes"]
    R = style.px(175)
    cw, ch, bw, bh = style.px(150), style.px(62), style.px(128), style.px(54)
    reach_x, reach_y = R * 1.25 + bw / 2, R * 0.8 + bh / 2  # boxes sit on an oval around the centre
    W = int(2 * (reach_x + style.px(12)) + pad * 2)
    H = int(title_h + 2 * (reach_y + style.px(12)) + pad)
    c = np.array([W / 2, title_h + reach_y + style.px(12)])
    oval = _ring(c, cw / 2 + style.px(8), ch / 2 + style.px(8), n=90)
    pieces = [{**_piece([oval], _label(c[0], c[1], centre["label"], cw - style.px(14))), "id": centre["id"]}]
    for i, n in enumerate(rest):
        a = -math.pi / 2 + 2 * math.pi * i / max(1, len(rest))
        d = np.array([math.cos(a), math.sin(a)])
        bc = c + d * np.array([R * 1.25, R * 0.8])  # an oval layout suits wide labels
        box = marks.ink_path("box", (bc[0] - bw / 2, bc[1] - bh / 2, bc[0] + bw / 2, bc[1] + bh / 2))
        link = np.array([c + d * np.array([cw / 2 + style.px(10), ch / 2 + style.px(10)]),
                         bc - d * np.array([bw / 2 + style.px(12), bh / 2 + style.px(12)])])
        pieces.append({**_piece([link] + box, _label(bc[0], bc[1], n["label"], bw - style.px(16))), "id": n["id"]})
    return W, H, pieces


def _bars(spec, screen_w, pad, title_h):
    """A bar chart: the axis, then each bar growing in turn."""
    bars = spec["bars"]
    top = max(b["value"] for b in bars) or 1
    bw, gap, plot_h = style.px(44), style.px(30), style.px(170)
    W = max(style.px(380), pad * 2 + len(bars) * bw + (len(bars) - 1) * gap)
    H = title_h + pad + style.px(18) + plot_h + style.px(40) + pad
    base_y = title_h + pad + style.px(18) + plot_h
    x0 = (W - (len(bars) * bw + (len(bars) - 1) * gap)) / 2
    axis = np.array([[pad, base_y], [W - pad, base_y]], float)
    pieces = [{**_piece([axis], [], dur=0.4), "id": "axis"}]
    for i, b in enumerate(bars):
        h = max(style.px(3), plot_h * max(0.0, b["value"]) / top)
        x1 = x0 + i * (bw + gap)
        outline = np.array([[x1, base_y], [x1, base_y - h], [x1 + bw, base_y - h], [x1 + bw, base_y]], float)
        color = style.CHART[i % len(style.CHART)]
        texts = [(x1 + bw / 2, base_y - h - style.px(6), f"{b['value']:g}", style.SK_SMALL, style.PAPER, "ms"),
                 (x1 + bw / 2, base_y + style.px(8), b["label"][:14], style.SK_SMALL, style.MUTED_RGB, "ma")]
        pieces.append({**_piece([outline], texts, dur=0.55), "id": f"bar{i}", "fill": (x1, base_y - h, x1 + bw, base_y),
                       "color": color})
    return W, H, pieces


def _pie(spec, screen_w, pad, title_h):
    """A pie chart: the circle, then each slice's edge with its label and share."""
    bars = spec["bars"]
    total = sum(b["value"] for b in bars) or 1
    R = style.px(105)
    c = np.array([pad + R + style.px(10), title_h + pad + R + style.px(6)])
    row_h = style.px(24)
    legend_x, legend_y = c[0] + R + style.px(34), c[1] - row_h * len(bars) / 2 + row_h / 2
    label_w = max(style.SK_SMALL.getlength(f"{b['label'][:14]}  100%") for b in bars)
    W = int(legend_x + style.px(22) + label_w + pad)
    H = int(max(c[1] + R, legend_y + row_h * len(bars)) + pad + style.px(10))
    pieces = [{**_piece([_ring(c, R)], [], dur=0.6), "id": "circle"}]
    angle = -math.pi / 2
    for i, b in enumerate(bars):
        share = b["value"] / total
        color = style.CHART[i % len(style.CHART)]
        edge = np.array([c, c + R * np.array([math.cos(angle), math.sin(angle)])])
        y = legend_y + i * row_h
        s = style.px(6)
        text = (legend_x + style.px(16), y, f"{b['label'][:14]}  {share:.0%}", style.SK_SMALL, style.PAPER, "lm")
        pieces.append({**_piece([edge], [text], dur=0.4), "id": f"slice{i}", "color": color,
                       "wedge": ((c[0] - R, c[1] - R, c[0] + R, c[1] + R), math.degrees(angle), math.degrees(angle + share * 2 * math.pi)),
                       "fill": (legend_x - s, y - s, legend_x + s, y + s)})
        angle += share * 2 * math.pi
    return W, H, pieces


def _line(spec, screen_w, pad, title_h):
    """A line chart: the axes, then the line through each point with its value."""
    bars = spec["bars"]
    lo, hi = min(0.0, min(b["value"] for b in bars)), max(b["value"] for b in bars) or 1
    step, plot_h = style.px(70), style.px(160)
    W = max(style.px(380), pad * 2 + style.px(40) + step * (len(bars) - 1) + style.px(40))
    base_y = title_h + pad + style.px(20) + plot_h
    H = base_y + style.px(36) + pad
    x0 = pad + style.px(40)
    axes = np.array([[pad + style.px(10), title_h + pad], [pad + style.px(10), base_y], [W - pad, base_y]], float)
    pts = np.array([[x0 + i * step, base_y - plot_h * (b["value"] - lo) / ((hi - lo) or 1)] for i, b in enumerate(bars)], float)
    texts = []
    for (x, y), b in zip(pts, bars):
        texts += [(x, y - style.px(10), f"{b['value']:g}", style.SK_SMALL, style.PAPER, "ms"),
                  (x, base_y + style.px(8), b["label"][:12], style.SK_SMALL, style.MUTED_RGB, "ma")]
    dots = [_ring(p, style.px(4), n=24) for p in pts]
    return W, H, [{**_piece([axes], [], dur=0.5), "id": "axes"},
                  {**_piece([pts] + dots, texts, dur=1.0), "id": "line"}]


def _transform(attr):
    """An SVG transform as (sx, sy, tx, ty). Only translate and scale; rotations etc. are ignored."""
    sx = sy = 1.0
    tx = ty = 0.0
    for name, args in re.findall(r"(translate|scale)\s*\(([^)]*)\)", attr or ""):
        v = [float(a) for a in _NUM.findall(args)] or [0.0]
        if name == "translate":
            tx, ty = tx + sx * v[0], ty + sy * (v[1] if len(v) > 1 else 0.0)
        else:
            sx, sy = sx * v[0], sy * (v[1] if len(v) > 1 else v[0])
    return sx, sy, tx, ty


_NUM = re.compile(r"-?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def _path(d):
    """An SVG path's outline as polylines. Curves are sampled; arcs become straight lines."""
    toks = re.findall(r"[A-Za-z]|" + _NUM.pattern, d or "")
    lines, cur, pos, start, ctrl, cmd, i = [], [], np.zeros(2), np.zeros(2), None, "M", 0
    def nums(n):
        nonlocal i
        v = [float(t) for t in toks[i:i + n]]
        i += n
        return v
    while i < len(toks):
        if toks[i].isalpha():
            cmd, i = toks[i], i + 1
            if cmd in "Zz":
                if cur:
                    cur.append(start.copy())
                pos, ctrl = start.copy(), None
                continue
        need = {"M": 2, "L": 2, "T": 2, "H": 1, "V": 1, "Q": 4, "S": 4, "C": 6, "A": 7}.get(cmd.upper())
        if need is None or i + need > len(toks) or any(t.isalpha() for t in toks[i:i + need]):
            break
        v, rel, up = nums(need), cmd.islower(), cmd.upper()
        base = pos if rel else np.zeros(2)
        if up == "H":
            pts = [np.array([v[0] + (pos[0] if rel else 0), pos[1]])]
        elif up == "V":
            pts = [np.array([pos[0], v[0] + (pos[1] if rel else 0)])]
        else:
            pts = [base + v[k:k + 2] for k in range(0, need, 2)] if up != "A" else [base + v[5:7]]
        if up == "M":
            if len(cur) > 1:
                lines.append(np.array(cur))
            cur, start, cmd = [pts[0]], pts[0], ("l" if rel else "L")  # more pairs after M are lines
        elif up in ("Q", "T"):
            c = pts[0] if up == "Q" else (2 * pos - ctrl if ctrl is not None else pos)
            cur += list(style.bezier(pos, c, pts[-1], 12)[1:])
            ctrl = c
        elif up in ("C", "S"):
            c1 = pts[0] if up == "C" else (2 * pos - ctrl if ctrl is not None else pos)
            c2, end = pts[-2], pts[-1]
            t = np.linspace(0, 1, 14)[1:, None]
            cur += list((1 - t) ** 3 * pos + 3 * (1 - t) ** 2 * t * c1 + 3 * (1 - t) * t ** 2 * c2 + t ** 3 * end)
            ctrl = c2
        else:
            cur.append(pts[-1])
        if up not in ("Q", "T", "C", "S"):
            ctrl = None
        pos = np.array(cur[-1] if cur else pts[-1], float)
    if len(cur) > 1:
        lines.append(np.array(cur))
    return lines


def svg_strokes(svg):
    """The outlines of a simple SVG drawing as polylines in its own coordinates, plus the (x, y, w, h) box around them.
    Handles circle, ellipse, rect, line, polyline, polygon, path and translate/scale on groups; fills and text
    are ignored. Raises ValueError if there's nothing to draw."""
    m = re.search(r"<svg.*?</svg>", svg or "", re.S | re.I)
    if not m:
        raise ValueError("no <svg> in the model's answer")
    root = ET.fromstring(re.sub(r"\sxmlns(:\w+)?=\"[^\"]*\"", "", m.group(0)))  # plain tag names
    lines = []
    def walk(el, t):
        sx, sy, tx, ty = _transform(el.get("transform"))
        t = (t[0] * sx, t[1] * sy, t[2] + t[0] * tx, t[3] + t[1] * ty)
        f = lambda k: float((_NUM.findall(el.get(k) or "0") or ["0"])[0])
        tag, found = el.tag.split("}")[-1].lower(), []
        if tag == "circle":
            found = [_ring((f("cx"), f("cy")), f("r"), turns=1.0, n=40)]
        elif tag == "ellipse":
            found = [_ring((f("cx"), f("cy")), f("rx"), f("ry"), turns=1.0, n=40)]
        elif tag == "rect":
            x, y, w, h = f("x"), f("y"), f("width"), f("height")
            found = [np.array([[x, y], [x + w, y], [x + w, y + h], [x, y + h], [x, y]], float)]
        elif tag == "line":
            found = [np.array([[f("x1"), f("y1")], [f("x2"), f("y2")]], float)]
        elif tag in ("polyline", "polygon"):
            v = [float(n) for n in _NUM.findall(el.get("points") or "")]
            pts = list(zip(v[::2], v[1::2]))
            found = [np.array(pts + (pts[:1] if tag == "polygon" else []), float)] if len(pts) > 1 else []
        elif tag == "path":
            found = _path(el.get("d"))
        for ln in found:
            if len(ln) > 1 and (ln[0] != ln[-1]).any() or len(ln) > 2:
                lines.append(ln * (t[0], t[1]) + (t[2], t[3]))
        for child in el:
            walk(child, t)
    walk(root, (1.0, 1.0, 0.0, 0.0))
    if not lines:
        raise ValueError("the drawing had no shapes")
    lines = lines[:120]
    pts = np.concatenate(lines)  # frame the drawing itself (models often leave the view box half empty)
    lo, size = pts.min(axis=0), pts.max(axis=0) - pts.min(axis=0)
    m = max(size) * 0.06 + 1
    return lines, (lo[0] - m, lo[1] - m, size[0] + 2 * m, size[1] + 2 * m)


def _picture(spec, screen_w, pad, title_h):
    """A line drawing from svg_strokes, scaled into a square, drawn element by element."""
    lines, (vx, vy, vw, vh) = spec["picture"]
    size = style.px(300)
    k = size / max(vw, vh)
    W, H = int(size + pad * 2), int(title_h + vh * k + pad * 2)
    off = np.array([pad + (size - vw * k) / 2 - vx * k, title_h + pad - vy * k])
    pieces = []
    for i, ln in enumerate(lines):
        pts = ln * k + off
        length = float(np.sum(np.hypot(*np.diff(pts, axis=0).T)))
        pieces.append({**_piece([pts], [], dur=min(0.6, 0.12 + length / style.px(900))), "id": f"part{i}"})
    return W, H, pieces


LAYOUTS = {"flow": _flow, "timeline": _timeline, "mindmap": _mindmap, "bars": _bars, "pie": _pie, "line": _line,
           "picture": _picture}


# ---------- freehand drawings anywhere on the screen ----------
SHAPES = ("circle", "box", "underline", "line", "arrow", "check", "cross", "note")


def shape_strokes(shape, rect):
    """Hand-drawn strokes (desktop px) for one freehand shape in `rect` = (x1, y1, x2, y2)."""
    x1, y1, x2, y2 = rect
    if shape in ("circle", "box", "underline"):
        return marks.ink_path(shape, rect)
    if shape == "line":
        a, b = np.array([x1, y1], float), np.array([x2, y2], float)
        n = np.array([-(b - a)[1], (b - a)[0]]) * 0.04
        return [style.bezier(a, (a + b) / 2 + n, b, 20)]
    if shape == "arrow":
        return _arrow_strokes((x1, y1), (x2, y2))
    if shape == "check":
        w, h = x2 - x1, y2 - y1
        return [np.array([[x1, y1 + h * 0.55], [x1 + w * 0.38, y2], [x2, y1]], float)]
    if shape == "cross":
        return [np.array([[x1, y1], [x2, y2]], float), np.array([[x2, y1], [x1, y2]], float)]
    return []  # "note": text only


def drawing_layout(shapes):
    """Pieces for a freehand drawing, plus where its canvas sits on screen.
    `shapes` are dicts with "shape", "rect" (desktop px) and optional "text" and "say"."""
    all_pts, raw = [], []
    for i, s in enumerate(shapes):
        x1, y1, x2, y2 = s["rect"]
        strokes = shape_strokes(s["shape"], s["rect"])
        notes = []
        if s.get("text"):
            size = min(44, max(18, (y2 - y1) * 0.5 if s["shape"] == "note" else 22))
            f = style.hand_font(size)
            if s["shape"] == "note":
                tx, ty, anchor = x1, (y1 + y2) / 2, "lm"
            elif s["shape"] in ("circle", "box", "check", "cross"):  # inside the shape
                tx, ty, anchor = (x1 + x2) / 2, (y1 + y2) / 2, "mm"
            else:  # beside the end of a line or arrow, or under an underline
                tx, ty, anchor = x2 + 8, y2, "lm"
            notes.append((tx, ty, s["text"][:60], f, style.MARIGOLD, anchor))
            w = f.getlength(s["text"][:60]) / style.SS
            all_pts += [(tx - w, ty - size), (tx + w, ty + size)]
        for ln in strokes:
            all_pts += [tuple(p) for p in ln]
        all_pts += [(x1, y1), (x2, y2)]
        raw.append((strokes, notes, s))
    margin = 40
    ox, oy = min(p[0] for p in all_pts) - margin, min(p[1] for p in all_pts) - margin
    W = int((max(p[0] for p in all_pts) + margin - ox) * style.SS)
    H = int((max(p[1] for p in all_pts) + margin - oy) * style.SS)
    pieces = []
    for i, (strokes, notes, s) in enumerate(raw):
        lines = [(ln - (ox, oy)) * style.SS for ln in strokes]
        texts = [((x - ox) * style.SS, (y - oy) * style.SS, t, f, c, a, True) for x, y, t, f, c, a in notes]
        pieces.append({**_piece(lines, texts, dur=0.6 if lines else 0.35), "id": f"shape{i}", "say": s.get("say", "")})
    return W, H, pieces, (ox, oy)
