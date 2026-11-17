"""Screenshots of the monitor you're working on (the one with the mouse), and circle-to-ask regions."""
import base64
import io

from PIL import Image, ImageDraw
import mss
import numpy as np

from . import style
from . import win32
from .config import cfg
MAX_EDGE = 1280  # screenshot long edge sent to the model


def primary_monitor(monitors):
    return next((m for m in monitors[1:] if m.get("is_primary")), monitors[1])


def monitor_at(monitors, x, y):
    """The monitor the point is on (the mouse: where the user is working), else the primary one."""
    return next((m for m in monitors[1:] if m["left"] <= x < m["left"] + m["width"] and m["top"] <= y < m["top"] + m["height"]),
                None) or primary_monitor(monitors)


class Private(RuntimeError):
    """A private app is in front, so no screenshot was taken. The message is shown to the user as it is."""


def app_key(name):
    return name.strip().lower().removesuffix(".exe")


def is_private(process):
    """Whether a program (e.g. "Bitwarden.exe") is on the user's private list."""
    key = app_key(process or "")
    return bool(key) and key in {app_key(n) for n in cfg["private_apps"].split(",") if n.strip()}


def private_app(area=None):
    """A private-list app that can be seen on `area` (a monitor, desktop px), or is in front; else "".
    Not just the window in front: Pointy's own menus take the front while it looks at what's behind them."""
    names = win32.windows_on(area) if area else set()
    names.add(win32.process_name(win32.user32.GetForegroundWindow()))
    return next((app_key(n) for n in sorted(names) if is_private(n)), "")


def grab_screen():
    """Full-resolution image of the monitor with the mouse + its (left, top, width, height) in desktop pixels.
    Every screenshot comes through here, so a private app in front stops all of them."""
    with mss.MSS() as s:
        mon = monitor_at(s.monitors, *win32.cursor_pos())
        app = private_app((mon["left"], mon["top"], mon["left"] + mon["width"], mon["top"] + mon["height"]))
        if app:
            raise Private(f"{app.title()} is open on this screen and it's on your private list, so I didn't "
                          "look. Minimise it or move it to another screen, then ask again.")
        shot = s.grab(mon)
    img = Image.frombytes("RGB", shot.size, shot.rgb)
    return img, (mon["left"], mon["top"], img.width, img.height)


def grab_region(area):
    """A small part of the desktop (left, top, right, bottom, desktop px) as a PIL image + its (left, top).
    The same private-app rule as a full screenshot."""
    left, top, right, bottom = (round(v) for v in area)
    app = private_app((left, top, right, bottom))
    if app:
        raise Private(f"{app.title()} is open there and it's on your private list.")
    with mss.MSS() as s:
        shot = s.grab({"left": left, "top": top, "width": max(1, right - left), "height": max(1, bottom - top)})
    return Image.frombytes("RGB", shot.size, shot.rgb), (left, top)


def mouse_monitor():
    """(left, top, width, height) of the monitor with the mouse, without taking a screenshot."""
    with mss.MSS() as s:
        m = monitor_at(s.monitors, *win32.cursor_pos())
    return m["left"], m["top"], m["width"], m["height"]


def encode(img, max_edge=MAX_EDGE):
    scale = min(1.0, max_edge / max(img.size))
    if scale < 1:
        img = img.resize((round(img.width * scale), round(img.height * scale)), Image.LANCZOS)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()


def screenshot():
    """JPEG of the monitor with the mouse + its (left, top, width, height) in desktop pixels."""
    img, geom = grab_screen()
    return encode(img), geom


def circled_region(points):
    """If the mouse path is a loop around something, its bounding box (desktop px); otherwise None,
    so ordinary mouse movement while talking doesn't count."""
    if len(points) < 8:
        return None
    pts = np.array(points, float)
    (x1, y1), (x2, y2) = pts.min(axis=0), pts.max(axis=0)
    w, h = x2 - x1, y2 - y1
    if min(w, h) < 24 * style.DPI or max(w, h) < 40 * style.DPI:
        return None
    length = float(np.hypot(*np.diff(pts, axis=0).T).sum())
    gap = float(np.hypot(*(pts[0] - pts[-1])))
    if length < 1.3 * (w + h) or gap > 0.45 * (w + h):  # a loop is about 1.57 x (w + h) long and ends near its start
        return None
    return (float(x1), float(y1), float(x2), float(y2))


def region_images(img, geom, region):
    """The screen with the circled area outlined, and a sharp zoomed-in crop of that area."""
    left, top = geom[0], geom[1]
    x1, y1, x2, y2 = region[0] - left, region[1] - top, region[2] - left, region[3] - top
    pad = 0.15 * max(x2 - x1, y2 - y1) + 20
    box = (max(0, int(x1 - pad)), max(0, int(y1 - pad)), min(img.width, int(x2 + pad)), min(img.height, int(y2 + pad)))
    crop = img.crop(box)
    grow = min(2.0, 1024 / max(crop.size))  # small areas get enlarged so their text is readable
    if grow > 1:
        crop = crop.resize((round(crop.width * grow), round(crop.height * grow)), Image.LANCZOS)
    full = img.copy()
    ImageDraw.Draw(full).ellipse((x1 - 6, y1 - 6, x2 + 6, y2 + 6), outline=(255, 140, 0), width=6)
    return full, crop


def same_screen(a, b, size=(96, 54)):
    """Whether two screenshots (base64 JPEG) show the same screen: a ticking clock or a blinking caret
    doesn't count as a change, a scrolled page or a new window does."""
    if a == b:
        return True
    try:
        x, y = (np.asarray(Image.open(io.BytesIO(base64.b64decode(s))).convert("L").resize(size), float) for s in (a, b))
    except Exception:
        return False
    diff = np.abs(x - y)
    return diff.mean() < 1.5 and (diff > 24).mean() < 0.01
