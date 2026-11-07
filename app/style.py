"""Palette, fonts and DPI scaling the drawing layouts are measured with (the UI draws them)."""


from PIL import ImageFont
import numpy as np

from . import win32
MARIGOLD = (245, 183, 0)
PAPER = (246, 243, 234)
CORAL = (255, 107, 94)
FONTS = r"C:\Windows\Fonts"
SS = 2  # supersampling: draw at 2x, shrink for smooth edges
DPI = win32.user32.GetDpiForSystem() / 96


def px(v):
    """Design units (96-dpi pixels) -> supersampled device pixels."""
    return round(v * DPI * SS)


def font(file, size, variation=None, fallback="segoeui.ttf"):
    try:
        f = ImageFont.truetype(f"{FONTS}\\{file}", px(size))
        if variation:
            f.set_variation_by_name(variation)
        return f
    except OSError:
        return ImageFont.truetype(f"{FONTS}\\{fallback}", px(size))


def wrap(words, f, max_w):
    lines, cur = [], []
    for wd in words:
        if cur and f.getlength(" ".join(cur + [wd])) > max_w:
            lines.append(cur)
            cur = []
        cur.append(wd)
    if cur:
        lines.append(cur)
    return lines


_hand = {}


def hand_font(size):
    """Handwriting for notes Pointy writes on the screen (Ink Free; Segoe Print if it's missing)."""
    size = round(size)
    if size not in _hand:
        _hand[size] = font("Inkfree.ttf", size, fallback="segoepr.ttf")
    return _hand[size]


def bezier(p0, p1, p2, n):
    t = np.linspace(0, 1, n)[:, None]
    return (1 - t) ** 2 * p0 + 2 * (1 - t) * t * p1 + t ** 2 * p2
SK_TITLE = font("bahnschrift.ttf", 17, "SemiBold", "seguisb.ttf")
SK_NODE = font("SegUIVar.ttf", 13, "Semibold Text", "seguisb.ttf")
SK_SMALL = font("SegUIVar.ttf", 11, "Regular")
MUTED_RGB = (154, 163, 184)
# Chart series, in order: marigold first (Pointy's own), then hues that stay apart on the ink card.
CHART = [MARIGOLD, CORAL, (79, 209, 197), (167, 139, 250), (96, 165, 250), (52, 211, 153), (251, 146, 60), PAPER]
