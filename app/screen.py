"""Screenshots of the primary monitor, and circle-to-ask regions."""
import base64
import io

from PIL import Image, ImageDraw
import mss
import numpy as np

from . import style
MAX_EDGE = 1280  # screenshot long edge sent to the model


def primary_monitor(monitors):
    return next((m for m in monitors[1:] if m.get("is_primary")), monitors[1])


def grab_screen():
    """Full-resolution image of the primary monitor + its (left, top, width, height) in desktop pixels."""
    with mss.MSS() as s:
        mon = primary_monitor(s.monitors)
        shot = s.grab(mon)
    img = Image.frombytes("RGB", shot.size, shot.rgb)
    return img, (mon["left"], mon["top"], img.width, img.height)


def encode(img, max_edge=MAX_EDGE):
    scale = min(1.0, max_edge / max(img.size))
    if scale < 1:
        img = img.resize((round(img.width * scale), round(img.height * scale)), Image.LANCZOS)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()


def screenshot():
    """JPEG of the primary monitor + its (left, top, width, height) in desktop pixels."""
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
