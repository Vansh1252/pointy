"""Overlay look: palette, fonts, supersampling, DPI scaling, easing, and shared drawing helpers."""


from PIL import Image, ImageDraw, ImageFilter, ImageFont
import numpy as np

from . import win32
MARIGOLD = (245, 183, 0)
INK = (29, 42, 68)
PAPER = (246, 243, 234)
CORAL = (255, 107, 94)
SLATE = (138, 147, 166)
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
BODY = font("SegUIVar.ttf", 14.5, "Regular")
LABEL = font("bahnschrift.ttf", 12.5, "SemiBold", "seguisb.ttf")


def ease_out_cubic(t):
    return 1 - (1 - t) ** 3


def ease_in_out_cubic(t):
    return 4 * t ** 3 if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2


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
INK_W = 4.5  # stroke width, design px


_hand = {}


def hand_font(size):
    """Handwriting for notes Pointy writes on the screen (Ink Free; Segoe Print if it's missing)."""
    size = round(size)
    if size not in _hand:
        _hand[size] = font("Inkfree.ttf", size, fallback="segoepr.ttf")
    return _hand[size]


def card(width, height, radius, alpha=247, pad=None, shadow=110, blur=5, drop=3):
    """An ink-blue rounded card with a soft drop shadow, on a transparent canvas with `pad` all round.
    Speech bubbles, the thinking bubble and the sketch card are all one of these."""
    pad = px(10) if pad is None else pad
    img = Image.new("RGBA", (width + 2 * pad, height + 2 * pad))
    box = (pad, pad, pad + width, pad + height)
    under = Image.new("RGBA", img.size)
    ImageDraw.Draw(under).rounded_rectangle((box[0], box[1] + px(drop), box[2], box[3] + px(drop)), radius,
                                            fill=(5, 8, 16, shadow))
    img.alpha_composite(under.filter(ImageFilter.GaussianBlur(px(blur))))
    ImageDraw.Draw(img).rounded_rectangle(box, radius, fill=INK + (alpha,))
    return img


def draw_strokes(d, lines, under, over):
    """Hand-drawn pen lines: marigold over a soft dark edge (so they show on light and dark screens),
    with round ends. `lines` are point arrays already in canvas pixels."""
    for ln in lines:
        pts = [tuple(v) for v in ln]
        if len(pts) < 2:
            continue
        for width, color in ((under, (5, 8, 16, 90)), (over, MARIGOLD + (255,))):
            d.line(pts, fill=color, width=width, joint="curve")
            r = width / 2
            for x, y in (pts[0], pts[-1]):  # round ends
                d.ellipse((x - r, y - r, x + r, y + r), fill=color)


def bezier(p0, p1, p2, n):
    t = np.linspace(0, 1, n)[:, None]
    return (1 - t) ** 2 * p0 + 2 * (1 - t) * t * p1 + t ** 2 * p2
SK_TITLE = font("bahnschrift.ttf", 17, "SemiBold", "seguisb.ttf")
SK_NODE = font("SegUIVar.ttf", 13, "Semibold Text", "seguisb.ttf")
SK_SMALL = font("SegUIVar.ttf", 11, "Regular")
MUTED_RGB = (154, 163, 184)
