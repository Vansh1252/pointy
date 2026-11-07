"""Hand-drawn marks (circle, box, underline, arrow) drawn around things on screen."""
import math

import numpy as np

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
