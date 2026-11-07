"""Diagrams and charts Pointy draws on a card to explain an idea."""
import math
import time

from PIL import Image, ImageDraw
import numpy as np

from . import layered
from . import marks
from . import style
from . import win32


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


def sketch_layout(spec, screen_w):
    """Turn a sketch spec into a card size and drawable pieces (canvas px, supersampled).
    Flow: boxes in columns by arrow order, arrows between them. Bars: a simple bar chart."""
    pad, title_h = style.px(28), style.px(48)
    pieces = []
    if spec["kind"] == "flow":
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
            texts = []
            lines = style.wrap(n["label"].split(), style.SK_NODE, bw - style.px(18))[:2]
            line_h = sum(style.SK_NODE.getmetrics())
            ty = (y1 + y2) / 2 - line_h * len(lines) / 2
            for ln in lines:
                texts.append(((x1 + x2) / 2, ty, " ".join(ln), style.SK_NODE, style.PAPER, "ma"))
                ty += line_h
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
    else:  # bars
        bars = spec["bars"]
        top = max(b["value"] for b in bars) or 1
        bw, gap, plot_h = style.px(44), style.px(30), style.px(170)
        W = max(style.px(380), pad * 2 + len(bars) * bw + (len(bars) - 1) * gap)
        H = title_h + pad + style.px(18) + plot_h + style.px(40) + pad
        base_y = title_h + pad + style.px(18) + plot_h
        x0 = (W - (len(bars) * bw + (len(bars) - 1) * gap)) / 2
        axis = np.array([[pad, base_y], [W - pad, base_y]], float)
        pieces.append({**_piece([axis], [], dur=0.4), "id": "axis"})
        for i, b in enumerate(bars):
            h = max(style.px(3), plot_h * max(0.0, b["value"]) / top)
            x1 = x0 + i * (bw + gap)
            outline = np.array([[x1, base_y], [x1, base_y - h], [x1 + bw, base_y - h], [x1 + bw, base_y]], float)
            texts = [(x1 + bw / 2, base_y - h - style.px(6), f"{b['value']:g}", style.SK_SMALL, style.PAPER, "ms"),
                     (x1 + bw / 2, base_y + style.px(8), b["label"][:14], style.SK_SMALL, style.MUTED_RGB, "ma")]
            pieces.append({**_piece([outline], texts, dur=0.55), "id": f"bar{i}",
                           "fill": (x1, base_y - h, x1 + bw, base_y)})
    return W, H, pieces


class Sketch:
    """A card in the middle of the screen where Pointy draws a diagram or chart, piece by piece,
    with a pen the buddy can hold. Click-through, hidden from screenshots, redrawn only while moving."""

    FADE = 0.4

    def __init__(self, root):
        self.layer = layered.LayeredWindow(root)
        self.pieces, self.base, self.origin = [], None, (0, 0)
        self.fade_t0 = self.hide_at = None
        self.shown_static = False

    def start(self, spec):
        sw, sh = win32.user32.GetSystemMetrics(0), win32.user32.GetSystemMetrics(1)
        W, H, self.pieces = sketch_layout(spec, sw)
        W, H = int(W), int(H)
        pad = style.px(14)
        base = style.card(W, H, style.px(18), alpha=252, pad=pad, shadow=120, blur=7, drop=4)
        d = ImageDraw.Draw(base)
        d.text((pad + style.px(28), pad + style.px(16)), spec["title"][:60], font=style.SK_TITLE, fill=style.MARIGOLD + (255,))
        for p in self.pieces:  # piece coordinates are inside the card; move them onto the padded canvas
            p["lines"] = [ln + pad for ln in p["lines"]]
            p["texts"] = [(x + pad, y + pad, *rest) for x, y, *rest in p["texts"]]
            if "fill" in p:
                f = p["fill"]
                p["fill"] = (f[0] + pad, f[1] + pad, f[2] + pad, f[3] + pad)
        self.base = base
        self.origin = ((sw - base.width / style.SS) / 2, max(style.px(60) / style.SS, sh * 0.16))
        self.fade_t0 = self.hide_at = None
        self.shown_static = False
        if spec["kind"] == "bars":  # charts draw themselves: the axis, then each bar in turn
            self.reveal_all()

    def reveal(self, piece_id):
        """Start drawing one piece, right after whatever is still being drawn."""
        now = time.perf_counter()
        busy_until = max((p["t0"] + p["dur"] for p in self.pieces if p["t0"] is not None), default=now)
        for p in self.pieces:
            if p["id"] == piece_id and p["t0"] is None:
                p["t0"] = max(now, busy_until)
                self.shown_static = False

    def reveal_all(self):
        for p in self.pieces:
            self.reveal(p["id"])

    def linger(self, seconds=20.0):
        """After the explanation: keep the drawing up to study, then fade it."""
        self.reveal_all()
        self.hide_at = time.perf_counter() + seconds

    def fade(self):
        if self.pieces and self.fade_t0 is None:
            self.fade_t0 = time.perf_counter()

    def clear(self):
        self.pieces, self.base, self.fade_t0, self.hide_at = [], None, None, None
        self.layer.show(Image.new("RGBA", (1, 1)), -10, -10)

    def pen(self):
        """Where the pen is right now (desktop px), while a piece is being drawn; else None."""
        now = time.perf_counter()
        for p in self.pieces:
            if p["t0"] is not None and p["t0"] <= now < p["t0"] + p["dur"]:
                tip = marks.Ink._partial(p, marks.Ink._progress(p, now))[1]
                if tip is not None:
                    return (self.origin[0] + tip[0] / style.SS, self.origin[1] + tip[1] / style.SS)
        return None

    def render(self, now):
        """The card as drawn at time `now` (RGBA, device px), or None once it has faded away."""
        alpha = 1.0
        if self.fade_t0 is not None:
            alpha = 1 - (now - self.fade_t0) / self.FADE
            if alpha <= 0:
                return None
        canvas = self.base.copy()
        # Draw onto a separate transparent layer, then composite it: drawing straight onto the card would
        # replace its pixels, so soft edges and fills would punch see-through holes in it.
        overlay = Image.new("RGBA", canvas.size)
        d = ImageDraw.Draw(overlay)
        under, over = round(style.INK_W * 1.9 * style.DPI * style.SS), round(style.INK_W * 0.85 * style.DPI * style.SS)
        for p in self.pieces:
            if p["t0"] is None or now < p["t0"]:
                continue
            prog = marks.Ink._progress(p, now)
            if "fill" in p and prog > 0.6:
                d.rectangle(p["fill"], fill=style.MARIGOLD + (int(70 * min(1.0, (prog - 0.6) / 0.4)),))
            style.draw_strokes(d, marks.Ink._partial(p, prog)[0], under, over)
            t_alpha = min(1.0, max(0.0, (now - p["t0"] - p["dur"] * 0.5) / 0.35))  # words appear as the pen finishes
            if t_alpha > 0:
                for x, y, text, f, color, anchor in p["texts"]:
                    d.text((x, y), text, font=f, fill=tuple(color) + (int(255 * t_alpha),), anchor=anchor)
        canvas.alpha_composite(overlay)
        frame = canvas.reduce(style.SS)
        if alpha < 1:
            frame.putalpha(frame.getchannel("A").point(lambda v: int(v * alpha)))
        return frame

    def step(self):
        if not self.pieces:
            return
        now = time.perf_counter()
        if self.hide_at and now > self.hide_at:
            self.fade()
        moving = self.fade_t0 is not None or any(p["t0"] is not None and now < p["t0"] + p["dur"] + 0.4
                                                 for p in self.pieces)
        if not moving and self.shown_static:
            return
        frame = self.render(now)
        if frame is None:
            return self.clear()
        self.layer.show(frame, *self.origin)
        self.shown_static = not moving
