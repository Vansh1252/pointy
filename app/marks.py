"""Hand-drawn marks (circle, box, underline, arrow) drawn around things on screen."""
import math
import time

from PIL import Image, ImageDraw
import numpy as np

from . import layered
from . import style
from . import win32


def ink_path(kind, rect):
    """Strokes (list of Nx2 point arrays, desktop px) for a mark around `rect` = (x1, y1, x2, y2).
    Every mark starts and ends near the element's bottom-right, so the buddy and its bubble
    end up beside the element instead of on top of it."""
    x1, y1, x2, y2 = rect
    w, h = x2 - x1, y2 - y1
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    pad = 8 * style.DPI
    wobble = (int(x1 * 7 + y1 * 13) % 628) / 100  # same element -> same hand-drawn wobble
    if kind == "circle":
        rx, ry = w / 2 + pad + w * 0.06, h / 2 + pad + h * 0.12
        t = np.linspace(0, 1, 72)
        a = math.radians(35) - 2 * math.pi * 1.07 * t  # a little more than once round, like a pen
        r = 1 + 0.035 * np.sin(3 * a + wobble)
        return [np.column_stack([cx + rx * r * np.cos(a), cy + ry * r * np.sin(a)])]
    if kind == "box":
        bx1, by1, bx2, by2 = x1 - pad, y1 - pad, x2 + pad, y2 + pad
        rad = min(10 * style.DPI, (bx2 - bx1) / 4, (by2 - by1) / 4)
        pts = []
        corners = [((bx2 - rad, by2 - rad), 0), ((bx1 + rad, by2 - rad), 90),
                   ((bx1 + rad, by1 + rad), 180), ((bx2 - rad, by1 + rad), 270)]
        for (ccx, ccy), start in corners:  # bottom-right first, clockwise on screen
            for deg in np.linspace(start, start + 90, 8):
                pts.append((ccx + rad * math.cos(math.radians(deg)), ccy + rad * math.sin(math.radians(deg))))
        pts.append(pts[0])
        pts.append((pts[0][0], pts[0][1] - min(14 * style.DPI, (by2 - by1) / 3)))  # overshoot past the start
        return [np.array(pts)]
    if kind == "underline":
        t = np.linspace(0, 1, 24)
        y = y2 + 5 * style.DPI + np.sin(math.pi * t) * 2 * style.DPI
        return [np.column_stack([x1 - 4 * style.DPI + (w + 8 * style.DPI) * t, y])]
    if kind == "arrow":
        sw, sh = win32.user32.GetSystemMetrics(0), win32.user32.GetSystemMetrics(1)
        tail = np.array([x2 + 80 * style.DPI, y2 + 60 * style.DPI])
        if tail[0] > sw - 20 * style.DPI:
            tail[0] = x1 - 80 * style.DPI
        if tail[1] > sh - 20 * style.DPI:
            tail[1] = y1 - 60 * style.DPI
        head = np.array([min(max(tail[0], x1 - pad / 2), x2 + pad / 2),
                         min(max(tail[1], y1 - pad / 2), y2 + pad / 2)])
        d = head - tail
        normal = np.array([-d[1], d[0]]) / max(1e-6, float(np.hypot(*d)))
        shaft = style.bezier(tail, tail + d * 0.5 + normal * float(np.hypot(*d)) * 0.12, head, 24)
        ang = math.atan2(*(head - shaft[-4])[::-1])
        wings = [np.array([head, head - 15 * style.DPI * np.array([math.cos(ang + s), math.sin(ang + s)])])
                 for s in (0.5, -0.5)]
        return [shaft] + wings
    return []


class Ink:
    """A see-through layer that draws marks with a pen animation, then fades them out.
    Redraws only while something is moving."""

    FADE = 0.35

    def __init__(self, root):
        self.layer = layered.LayeredWindow(root)
        self.marks, self.fade_t0, self.box, self.shown_static = [], None, None, False

    def clear(self):
        self.marks, self.fade_t0, self.shown_static = [], None, False
        self.layer.show(Image.new("RGBA", (1, 1)), -10, -10)

    def add(self, kind, rect, delay=0.0):
        lines = ink_path(kind, rect)
        if not lines:
            return
        lengths = [float(np.sum(np.hypot(*np.diff(ln, axis=0).T))) for ln in lines]
        total = sum(lengths)
        self.marks.append({"lines": lines, "lengths": lengths, "total": total,
                           "t0": time.perf_counter() + delay,
                           "dur": min(0.9, max(0.35, total / (1100 * style.DPI)))})
        self._rebox()

    def show_stroke(self, points):
        """Draw the user's own mouse path as it is made (no pen animation)."""
        ln = np.array(points, float)
        length = max(1e-6, float(np.sum(np.hypot(*np.diff(ln, axis=0).T))))
        self.marks = [{"lines": [ln], "lengths": [length], "total": length, "t0": -1e9, "dur": 1e-6}]
        self._rebox()

    def _rebox(self):
        allpts = np.vstack([ln for m in self.marks for ln in m["lines"]])
        margin = style.INK_W * 3 * style.DPI
        self.box = (*(allpts.min(axis=0) - margin), *(allpts.max(axis=0) + margin))
        self.fade_t0, self.shown_static = None, False

    def fade(self):
        if self.marks and self.fade_t0 is None:
            self.fade_t0 = time.perf_counter()

    @staticmethod
    def _progress(m, now):
        t = min(1.0, max(0.0, (now - m["t0"]) / m["dur"]))
        return 4 * t ** 3 if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2  # ease in-out

    @staticmethod
    def _partial(m, p):
        """The strokes drawn so far at progress p, and the pen tip."""
        left, out, tip = p * m["total"], [], None
        for ln, L in zip(m["lines"], m["lengths"]):
            if left <= 0:
                break
            if left >= L:
                out.append(ln)
                tip = ln[-1]
                left -= L
                continue
            seg = np.hypot(*np.diff(ln, axis=0).T)
            cum = np.concatenate([[0], np.cumsum(seg)])
            i = int(np.searchsorted(cum, left)) - 1
            f = (left - cum[i]) / max(seg[i], 1e-6)
            tip = ln[i] + (ln[i + 1] - ln[i]) * f
            out.append(np.vstack([ln[:i + 1], tip]))
            left = 0
        return out, tip

    def pen(self):
        """Where the pen is right now, while a mark is being drawn; else None."""
        now = time.perf_counter()
        for m in reversed(self.marks):
            if m["t0"] <= now < m["t0"] + m["dur"]:
                return self._partial(m, self._progress(m, now))[1]
        return None

    def step(self):
        if not self.marks:
            return
        now = time.perf_counter()
        moving = self.fade_t0 is not None or any(now < m["t0"] + m["dur"] + 0.05 for m in self.marks)
        if not moving and self.shown_static:
            return
        alpha = 1.0
        if self.fade_t0 is not None:
            alpha = 1 - (now - self.fade_t0) / self.FADE
            if alpha <= 0:
                return self.clear()
        bx1, by1, bx2, by2 = self.box
        W, H = int((bx2 - bx1) * style.SS) + 2, int((by2 - by1) * style.SS) + 2
        canvas = Image.new("RGBA", (W, H))
        d = ImageDraw.Draw(canvas)
        under, over = round(style.INK_W * 2.1 * style.DPI * style.SS), round(style.INK_W * style.DPI * style.SS)
        for m in self.marks:
            p = self._progress(m, now)
            if p <= 0:
                continue
            style.draw_strokes(d, [(ln - (bx1, by1)) * style.SS for ln in self._partial(m, p)[0]], under, over)
        frame = canvas.reduce(style.SS)
        if alpha < 1:
            frame.putalpha(frame.getchannel("A").point(lambda v: int(v * alpha)))
        self.layer.show(frame, bx1, by1)
        self.shown_static = not moving
