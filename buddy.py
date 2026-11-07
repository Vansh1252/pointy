"""The on-screen buddy: a small marigold arrow that lives beside your mouse,
flies to whatever Pointy is talking about, and speaks through a bubble.

Drawn with Pillow into a small per-pixel-alpha layered window
(UpdateLayeredWindow) that moves with the arrow, so edges are smooth, shadows
are real, and the rest of the screen is never covered.
"""
import ctypes, math, time
import ctypes.wintypes as wt
import tkinter as tk

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

# ---------- palette & type ----------
MARIGOLD = (245, 183, 0)
INK = (29, 42, 68)
PAPER = (246, 243, 234)
CORAL = (255, 107, 94)
SLATE = (138, 147, 166)
FONTS = r"C:\Windows\Fonts"

SS = 2  # supersampling: draw at 2x, shrink for smooth edges

user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
DPI = user32.GetDpiForSystem() / 96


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


# ---------- native layered window ----------
class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
                ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]


user32.GetDC.restype = wt.HDC
user32.GetDC.argtypes = [wt.HWND]
user32.GetParent.restype = wt.HWND
user32.GetParent.argtypes = [wt.HWND]
user32.UpdateLayeredWindow.argtypes = [wt.HWND, wt.HDC, ctypes.POINTER(wt.POINT), ctypes.POINTER(wt.SIZE),
                                       wt.HDC, ctypes.POINTER(wt.POINT), wt.COLORREF,
                                       ctypes.POINTER(BLENDFUNCTION), wt.DWORD]
gdi32.CreateCompatibleDC.restype = wt.HDC
gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
gdi32.CreateDIBSection.restype = wt.HBITMAP
gdi32.CreateDIBSection.argtypes = [wt.HDC, ctypes.c_void_p, wt.UINT, ctypes.POINTER(ctypes.c_void_p),
                                   wt.HANDLE, wt.DWORD]
gdi32.SelectObject.restype = wt.HGDIOBJ
gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]


class LayeredWindow:
    """A click-through, always-on-top window whose pixels come from an RGBA image."""

    def __init__(self, root):
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.geometry("1x1+-100+-100")
        self.win.update()
        self.hwnd = user32.GetParent(self.win.winfo_id())
        ex = 0x80000 | 0x20 | 0x80 | 0x8000000  # LAYERED|TRANSPARENT|TOOLWINDOW|NOACTIVATE
        user32.SetWindowLongW(self.hwnd, -20, user32.GetWindowLongW(self.hwnd, -20) | ex)
        # leave the buddy, bubbles and ink out of screenshots, so the model only sees the user's screen
        user32.SetWindowDisplayAffinity(self.hwnd, 0x11)  # WDA_EXCLUDEFROMCAPTURE (Windows 10 2004+)
        self.screen_dc = user32.GetDC(None)
        self.mem_dc = gdi32.CreateCompatibleDC(self.screen_dc)
        self.size, self.bits = None, ctypes.c_void_p()
        self.blend = BLENDFUNCTION(0, 0, 255, 1)  # AC_SRC_OVER, per-pixel alpha

    def _ensure(self, w, h):
        if self.size == (w, h):
            return
        bmi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        bmp = gdi32.CreateDIBSection(self.mem_dc, ctypes.byref(bmi), 0, ctypes.byref(self.bits), None, 0)
        old = gdi32.SelectObject(self.mem_dc, bmp)
        if self.size:
            gdi32.DeleteObject(old)
        self.size = (w, h)

    def show(self, img, x, y):
        w, h = img.size
        self._ensure(w, h)
        a = np.asarray(img, dtype=np.uint16)
        alpha = a[..., 3:4]
        bgra = np.empty((h, w, 4), np.uint8)
        bgra[..., :3] = (a[..., 2::-1] * alpha // 255).astype(np.uint8)  # premultiplied BGR
        bgra[..., 3] = alpha[..., 0]
        ctypes.memmove(self.bits, bgra.ctypes.data, bgra.nbytes)
        user32.UpdateLayeredWindow(self.hwnd, self.screen_dc, ctypes.byref(wt.POINT(round(x), round(y))),
                                   ctypes.byref(wt.SIZE(w, h)), self.mem_dc, ctypes.byref(wt.POINT(0, 0)),
                                   0, ctypes.byref(self.blend), 2)


# ---------- sprites ----------
def arrow_sprites(color=MARIGOLD):
    """Upright arrow (tip at top-centre) and its soft shadow, supersampled."""
    s = px(1)
    w, h = round(30 * s), round(38 * s)
    cx, top = w / 2, 5 * s
    pts = [(cx, top), (cx + 10 * s, top + 26 * s), (cx, top + 20.5 * s), (cx - 10 * s, top + 26 * s)]
    arrow = Image.new("RGBA", (w, h))
    d = ImageDraw.Draw(arrow)
    d.polygon(pts, fill=color + (255,))
    d.line(pts + [pts[0]], fill=(255, 255, 255, 255), width=max(1, round(1.8 * s)), joint="curve")
    shadow = Image.new("RGBA", (w, h))
    ImageDraw.Draw(shadow).polygon(pts, fill=(10, 14, 24, 120))
    shadow = shadow.filter(ImageFilter.GaussianBlur(2.2 * s))
    return arrow, shadow, (cx, top)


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


class Bubble:
    """Speech bubble laid out once for the full text, then revealed word by word
    so it never changes size while it 'types'."""

    PAD_X, PAD_Y, RADIUS, MAX_W, SHADOW, MAX_LINES = 14, 11, 14, 300, 10, 7

    def __init__(self, text, label=None):
        self.label = label
        max_w = px(self.MAX_W) - 2 * px(self.PAD_X)
        self.lines = wrap(text.split(), BODY, max_w)
        if len(self.lines) > self.MAX_LINES:  # long answers get cut, not a bubble taller than the screen
            self.lines = self.lines[:self.MAX_LINES]
            self.lines[-1] = self.lines[-1] + ["…"]
            while len(self.lines[-1]) > 2 and BODY.getlength(" ".join(self.lines[-1])) > max_w:
                del self.lines[-1][-2]
        self.words = [w for line in self.lines for w in line]
        self.text = " ".join(self.words)
        asc, desc = BODY.getmetrics()
        self.line_h = round((asc + desc) * 1.18)
        self.label_h = round(sum(LABEL.getmetrics()) * 1.25) if label else 0
        text_w = max(BODY.getlength(" ".join(l)) for l in self.lines) if self.lines else 0
        if label:
            text_w = max(text_w, LABEL.getlength(label))
        self.box_w = round(text_w) + 2 * px(self.PAD_X)
        self.box_h = self.label_h + self.line_h * len(self.lines) + 2 * px(self.PAD_Y)
        sh = px(self.SHADOW)
        self.size = (self.box_w + 2 * sh, self.box_h + 2 * sh)
        self._cache = (None, None)
        self._base_img = None

    def _base(self):
        sh = px(self.SHADOW)
        img = Image.new("RGBA", self.size)
        box = (sh, sh, sh + self.box_w, sh + self.box_h)
        shadow = Image.new("RGBA", self.size)
        ImageDraw.Draw(shadow).rounded_rectangle((box[0], box[1] + px(3), box[2], box[3] + px(3)),
                                                 px(self.RADIUS), fill=(5, 8, 16, 110))
        img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(px(5))))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle(box, px(self.RADIUS), fill=INK + (247,))
        if self.label:
            d.text((sh + px(self.PAD_X), sh + px(self.PAD_Y)), self.label, font=LABEL, fill=MARIGOLD + (255,))
        return img

    def render(self, revealed):
        if self._cache[0] == revealed:
            return self._cache[1]
        if self._base_img is None:
            self._base_img = self._base()
        img = self._base_img.copy()
        d = ImageDraw.Draw(img)
        sh = px(self.SHADOW)
        x, y = sh + px(self.PAD_X), sh + px(self.PAD_Y) + self.label_h
        left = revealed
        for line in self.lines:
            if left <= 0:
                break
            d.text((x, y), " ".join(line[:left]), font=BODY, fill=PAPER + (255,))
            left -= len(line)
            y += self.line_h
        self._cache = (revealed, img)
        return img


_think_base = None


def thinking_bubble(t):
    global _think_base
    sh, r = px(10), px(5)
    w, h = px(64), px(34)
    if _think_base is None:
        img = Image.new("RGBA", (w + 2 * sh, h + 2 * sh))
        shadow = Image.new("RGBA", img.size)
        ImageDraw.Draw(shadow).rounded_rectangle((sh, sh + px(3), sh + w, sh + h + px(3)), px(17), fill=(5, 8, 16, 100))
        img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(px(5))))
        ImageDraw.Draw(img).rounded_rectangle((sh, sh, sh + w, sh + h), px(17), fill=INK + (247,))
        _think_base = img
    img = _think_base.copy()
    d = ImageDraw.Draw(img)
    for i in range(3):
        phase = (t * 2.4 - i * 0.18) % 1
        lift = math.sin(phase * math.pi) * px(4) if phase < 0.5 else 0  # hop, then rest
        cx, cy = sh + px(17) + i * px(15), sh + h / 2 - lift
        a = 150 + int(105 * (lift / px(4)))
        d.ellipse((cx - r / 1.6, cy - r / 1.6, cx + r / 1.6, cy + r / 1.6), fill=PAPER + (a,))
    return img


def layout(pos, W, H, has_bubble, screen):
    """Where the arrow tip sits inside a W x H (supersampled) canvas, and whether the
    bubble flips left/up to stay on a screen of size `screen` (device pixels)."""
    if not has_bubble:
        return np.array([W / 2, H / 2]), False, False
    flip_x = pos[0] + (W - px(70)) / SS > screen[0]
    flip_y = pos[1] + (H - px(70)) / SS > screen[1]
    tip = np.array([W - px(70) if flip_x else px(70), H - px(70) if flip_y else px(70)], float)
    return tip, flip_x, flip_y


# ---------- the buddy ----------
REST_ANGLE = -45.0  # degrees; arrow tip points up-left like a normal cursor


class Buddy:
    def __init__(self, root, mic_level=lambda: 0.0, show_idle=lambda: True):
        self.layer = LayeredWindow(root)
        self.mic_level, self.show_idle = mic_level, show_idle
        self.arrow, self.arrow_shadow, self.tip = arrow_sprites()
        self.arrows = {"idle": self.arrow, "thinking": self.arrow,
                       "listening": arrow_sprites(CORAL)[0], "paused": arrow_sprites(SLATE)[0]}
        self.arrows["dictating"] = self.arrows["listening"]
        p = wt.POINT()
        user32.GetCursorPos(ctypes.byref(p))
        self.pos = np.array([p.x + 14.0 * DPI, p.y + 18.0 * DPI])
        self.vel = np.zeros(2)
        self.angle = REST_ANGLE
        self.state = "idle"
        self.flight = None      # (start, ctrl, end, t0, duration)
        self.at_target = None   # screen point we're pointing at
        self.ripple_t0 = None
        self.bubble, self.bubble_t0, self.hold_until, self.fade_t0 = None, 0, 0, None
        self.cps = 13.0         # reveal speed, chars per second (~ speech)
        self.level = 0.0
        self.bars = np.zeros(20)
        self.last = time.perf_counter()
        self.drawn_at, self.hidden = 0.0, False

    # --- events from the app ---
    def set_state(self, state):
        self.state = state
        if state in ("listening", "dictating", "thinking"):
            self.bubble = None

    def say(self, text, label=None, target=None, rate=0, paused=False, sticky=False):
        """Show a bubble (flying to `target` first). A sticky bubble stays until the next
        say() or finish(), so a step-by-step answer controls its own pace."""
        self.state = "paused" if paused else "idle"
        self.cps = 13.0 * (1 + 0.1 * rate)
        self.bubble = Bubble(text, label)
        self.bubble_t0, self.fade_t0 = time.perf_counter(), None
        self.at_target = None
        if target:
            self._fly(np.array(target, float))
            self.at_target = np.array(target, float)
            if self.flight:  # bubble opens once the arrow has landed
                self.bubble_t0 += self.flight[4]
        self.hold_until = math.inf if sticky else self.bubble_t0 + len(self.bubble.text) / self.cps + 3.5

    def finish(self):
        """End of a presented answer: let the last bubble linger a moment, then go."""
        if self.bubble and self.hold_until == math.inf:
            now = time.perf_counter()
            self.hold_until = max(now, self.bubble_t0 + len(self.bubble.text) / self.cps) + 3.0

    def ride(self, point):
        """Follow the ink pen's tip while a mark is being drawn."""
        if self.bubble is not None:
            self.at_target = np.array(point, float)

    def dismiss(self):
        if self.bubble and self.fade_t0 is None:
            self.fade_t0 = time.perf_counter()

    @property
    def busy(self):
        return self.bubble is not None or self.state in ("listening", "dictating", "thinking")

    # --- motion ---
    def _fly(self, end):
        start = self.pos.copy()
        d = end - start
        dist = float(np.hypot(*d))
        if dist < 4:
            return
        normal = np.array([-d[1], d[0]]) / dist
        ctrl = start + d * 0.5 + normal * min(140.0, dist * 0.22) * DPI  # gentle arc
        dur = min(0.95, 0.38 + dist / (2600 * DPI))
        self.flight = (start, ctrl, end, time.perf_counter(), dur)

    def _cursor(self):
        p = wt.POINT()
        user32.GetCursorPos(ctypes.byref(p))
        return np.array([p.x + 14.0 * DPI, p.y + 18.0 * DPI])

    def _move(self, now, dt):
        if self.flight:
            start, ctrl, end, t0, dur = self.flight
            t = min(1.0, (now - t0) / dur)
            e = ease_in_out_cubic(t)
            p = (1 - e) ** 2 * start + 2 * (1 - e) * e * ctrl + e ** 2 * end
            tangent = 2 * (1 - e) * (ctrl - start) + 2 * e * (end - ctrl)
            if np.hypot(*tangent) > 1e-3 and t < 0.92:
                target_angle = math.degrees(math.atan2(tangent[1], tangent[0])) + 90  # sprite points up
                self.angle = self._turn(self.angle, target_angle, dt, 18)
            self.vel = (p - self.pos) / max(dt, 1e-3)
            self.pos = p
            if t >= 1:
                self.flight = None
                if self.at_target is not None:
                    self.ripple_t0 = now
            return
        if self.at_target is not None and self.bubble is not None:
            goal = self.at_target
        else:
            if self.at_target is not None:      # bubble gone: head home
                self.at_target = None
                home = self._cursor()
                if np.hypot(*(home - self.pos)) > 60 * DPI:
                    return self._fly(home)
            goal = self._cursor()
        # critically damped spring: keeps up with the mouse without wobble
        k = 520.0
        c = 2 * math.sqrt(k)
        self.vel += ((goal - self.pos) * k - self.vel * c) * dt
        self.pos += self.vel * dt
        self.angle = self._turn(self.angle, REST_ANGLE, dt, 10)

    @staticmethod
    def _turn(a, b, dt, speed):
        diff = (b - a + 180) % 360 - 180
        return a + diff * min(1.0, dt * speed)

    # --- drawing ---
    def settled(self):
        return (self.state in ("idle", "paused") and self.bubble is None and self.flight is None
                and self.ripple_t0 is None and self.level < 0.01 and float(np.hypot(*self.vel)) < 8)

    def step(self):
        now = time.perf_counter()
        dt = self._advance(now)
        visible = self.show_idle() or self.busy or self.flight is not None
        if not visible:
            if not self.hidden:
                self.layer.show(Image.new("RGBA", (1, 1)), -10, -10)
                self.hidden = True
            return
        if self.settled() and not self.hidden and now - self.drawn_at < 0.1:
            return  # nothing moving: the slow breathing only needs ~10 fps
        frame, origin = self._draw(now, dt)
        self.layer.show(frame, *origin)
        self.drawn_at, self.hidden = now, False

    def render(self):
        """Advance one frame and draw it; returns (RGBA image, screen origin). Used by tests."""
        now = time.perf_counter()
        dt = self._advance(now)
        return self._draw(now, dt)

    def _advance(self, now):
        dt = min(1 / 30, now - self.last)
        self.last = now
        self._move(now, dt)
        if self.bubble and self.fade_t0 is None and now > self.hold_until:
            self.fade_t0 = now
        if self.fade_t0 is not None and now - self.fade_t0 > 0.22:
            self.bubble, self.fade_t0 = None, None
        return dt

    def _draw(self, now, dt):
        has_bubble = self.bubble is not None or self.state == "thinking"
        if self.bubble is not None:
            bw, bh = self.bubble.size
            W, H = bw + px(110), bh + px(110)
        elif has_bubble:
            W, H = px(200), px(170)
        else:
            W, H = px(150), px(150)
        screen = (user32.GetSystemMetrics(0), user32.GetSystemMetrics(1))
        tip_local, flip_x, flip_y = layout(self.pos, W, H, has_bubble, screen)
        canvas = Image.new("RGBA", (W, H))
        self._draw_ripple(canvas, tip_local, now)
        self._draw_halo(canvas, tip_local, dt)
        self._draw_arrow(canvas, tip_local)
        if has_bubble:
            self._draw_bubble(canvas, tip_local, flip_x, flip_y, now)
        origin = self.pos - tip_local / SS
        return canvas.reduce(SS), (origin[0], origin[1])

    def _draw_arrow(self, canvas, tip_local):
        arrow = self.arrows.get(self.state, self.arrow)
        breathe = 1 + 0.035 * math.sin(time.perf_counter() * 2.2) if self.state == "idle" and not self.flight else 1
        for sprite, offset in ((self.arrow_shadow, (0, px(2.5))), (arrow, (0, 0))):
            s = sprite
            if breathe != 1:
                s = s.resize((round(s.width * breathe), round(s.height * breathe)), Image.BICUBIC)
            rot = s.rotate(-self.angle, resample=Image.BICUBIC, expand=True)
            # where the tip ends up after rotating about the sprite centre
            tx, ty = self.tip[0] * breathe - s.width / 2, self.tip[1] * breathe - s.height / 2
            r = math.radians(self.angle)
            rx, ry = tx * math.cos(r) - ty * math.sin(r), tx * math.sin(r) + ty * math.cos(r)
            x = tip_local[0] - (rot.width / 2 + rx) + offset[0]
            y = tip_local[1] - (rot.height / 2 + ry) + offset[1]
            canvas.alpha_composite(rot, (round(x), round(y)))

    def _draw_halo(self, canvas, tip_local, dt):
        hearing = self.state in ("listening", "dictating")
        target = self.mic_level() if hearing else 0.0
        self.level += (target - self.level) * min(1.0, dt * 14)
        if not hearing and self.level < 0.01:
            return
        # bars sit round the arrow's body, not its tip
        r_ang = math.radians(self.angle + 90)
        centre = tip_local + np.array([math.cos(r_ang), math.sin(r_ang)]) * px(15)
        n = len(self.bars)
        noise = np.abs(np.sin(np.arange(n) * 1.7 + time.perf_counter() * 9))
        self.bars += ((0.25 + 0.75 * noise) * self.level - self.bars) * min(1.0, dt * 18)
        d = ImageDraw.Draw(canvas)
        alpha = 230 if hearing else int(230 * self.level)
        for i in range(n):
            a = 2 * math.pi * i / n
            r0 = px(24)
            r1 = r0 + px(3) + self.bars[i] * px(16)
            p0 = centre + np.array([math.cos(a), math.sin(a)]) * r0
            p1 = centre + np.array([math.cos(a), math.sin(a)]) * r1
            d.line([tuple(p0), tuple(p1)], fill=CORAL + (alpha,), width=px(2.6))

    def _draw_ripple(self, canvas, tip_local, now):
        if self.ripple_t0 is None:
            return
        t = (now - self.ripple_t0) / 0.75
        if t >= 1:
            self.ripple_t0 = None
            return
        e = ease_out_cubic(t)
        r = px(5) + e * px(30)
        d = ImageDraw.Draw(canvas)
        cx, cy = tip_local
        d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=MARIGOLD + (int(220 * (1 - t)),), width=px(2.5))

    def _draw_bubble(self, canvas, tip_local, flip_x, flip_y, now):
        if self.state == "thinking" and self.bubble is None:
            img, appear, alpha = thinking_bubble(now), 1.0, 1.0
        else:
            elapsed = now - self.bubble_t0
            if elapsed < 0:
                return
            revealed, chars = 0, 0
            for wd in self.bubble.words:
                chars += len(wd) + 1
                if chars > elapsed * self.cps + 6:  # first few letters show at once
                    break
                revealed += 1
            img = self.bubble.render(max(1, revealed))
            appear = ease_out_cubic(min(1.0, elapsed / 0.2))
            alpha = appear
            if self.fade_t0 is not None:
                alpha = 1 - min(1.0, (now - self.fade_t0) / 0.22)
        scale = 0.92 + 0.08 * appear
        if scale != 1:
            img = img.resize((round(img.width * scale), round(img.height * scale)), Image.BICUBIC)
        if alpha < 1:
            img = img.copy()
            img.putalpha(img.getchannel("A").point(lambda v: int(v * alpha)))
        gap = np.array([px(14), px(16)])
        x = tip_local[0] - img.width - gap[0] + px(10) if flip_x else tip_local[0] + gap[0]
        y = tip_local[1] - img.height - gap[1] + px(10) if flip_y else tip_local[1] + gap[1]
        canvas.alpha_composite(img, (max(0, round(x)), max(0, round(y))))


# ---------- ink: hand-drawn marks on the screen ----------
INK_W = 4.5  # stroke width, design px


def _bezier(p0, p1, p2, n):
    t = np.linspace(0, 1, n)[:, None]
    return (1 - t) ** 2 * p0 + 2 * (1 - t) * t * p1 + t ** 2 * p2


def ink_path(kind, rect):
    """Strokes (list of Nx2 point arrays, desktop px) for a mark around `rect` = (x1, y1, x2, y2).
    Every mark starts and ends near the element's bottom-right, so the buddy and its bubble
    end up beside the element instead of on top of it."""
    x1, y1, x2, y2 = rect
    w, h = x2 - x1, y2 - y1
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    pad = 8 * DPI
    wobble = (int(x1 * 7 + y1 * 13) % 628) / 100  # same element -> same hand-drawn wobble
    if kind == "circle":
        rx, ry = w / 2 + pad + w * 0.06, h / 2 + pad + h * 0.12
        t = np.linspace(0, 1, 72)
        a = math.radians(35) - 2 * math.pi * 1.07 * t  # a little more than once round, like a pen
        r = 1 + 0.035 * np.sin(3 * a + wobble)
        return [np.column_stack([cx + rx * r * np.cos(a), cy + ry * r * np.sin(a)])]
    if kind == "box":
        bx1, by1, bx2, by2 = x1 - pad, y1 - pad, x2 + pad, y2 + pad
        rad = min(10 * DPI, (bx2 - bx1) / 4, (by2 - by1) / 4)
        pts = []
        corners = [((bx2 - rad, by2 - rad), 0), ((bx1 + rad, by2 - rad), 90),
                   ((bx1 + rad, by1 + rad), 180), ((bx2 - rad, by1 + rad), 270)]
        for (ccx, ccy), start in corners:  # bottom-right first, clockwise on screen
            for deg in np.linspace(start, start + 90, 8):
                pts.append((ccx + rad * math.cos(math.radians(deg)), ccy + rad * math.sin(math.radians(deg))))
        pts.append(pts[0])
        pts.append((pts[0][0], pts[0][1] - min(14 * DPI, (by2 - by1) / 3)))  # overshoot past the start
        return [np.array(pts)]
    if kind == "underline":
        t = np.linspace(0, 1, 24)
        y = y2 + 5 * DPI + np.sin(math.pi * t) * 2 * DPI
        return [np.column_stack([x1 - 4 * DPI + (w + 8 * DPI) * t, y])]
    if kind == "arrow":
        sw, sh = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
        tail = np.array([x2 + 80 * DPI, y2 + 60 * DPI])
        if tail[0] > sw - 20 * DPI:
            tail[0] = x1 - 80 * DPI
        if tail[1] > sh - 20 * DPI:
            tail[1] = y1 - 60 * DPI
        head = np.array([min(max(tail[0], x1 - pad / 2), x2 + pad / 2),
                         min(max(tail[1], y1 - pad / 2), y2 + pad / 2)])
        d = head - tail
        normal = np.array([-d[1], d[0]]) / max(1e-6, float(np.hypot(*d)))
        shaft = _bezier(tail, tail + d * 0.5 + normal * float(np.hypot(*d)) * 0.12, head, 24)
        ang = math.atan2(*(head - shaft[-4])[::-1])
        wings = [np.array([head, head - 15 * DPI * np.array([math.cos(ang + s), math.sin(ang + s)])])
                 for s in (0.5, -0.5)]
        return [shaft] + wings
    return []


class Ink:
    """A see-through layer that draws marks with a pen animation, then fades them out.
    Redraws only while something is moving."""

    FADE = 0.35

    def __init__(self, root):
        self.layer = LayeredWindow(root)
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
                           "dur": min(0.9, max(0.35, total / (1100 * DPI)))})
        self._rebox()

    def show_stroke(self, points):
        """Draw the user's own mouse path as it is made (no pen animation)."""
        ln = np.array(points, float)
        length = max(1e-6, float(np.sum(np.hypot(*np.diff(ln, axis=0).T))))
        self.marks = [{"lines": [ln], "lengths": [length], "total": length, "t0": -1e9, "dur": 1e-6}]
        self._rebox()

    def _rebox(self):
        allpts = np.vstack([ln for m in self.marks for ln in m["lines"]])
        margin = INK_W * 3 * DPI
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
        W, H = int((bx2 - bx1) * SS) + 2, int((by2 - by1) * SS) + 2
        canvas = Image.new("RGBA", (W, H))
        d = ImageDraw.Draw(canvas)
        under, over = round(INK_W * 2.1 * DPI * SS), round(INK_W * DPI * SS)
        for m in self.marks:
            p = self._progress(m, now)
            if p <= 0:
                continue
            for ln in self._partial(m, p)[0]:
                pts = [tuple(v) for v in (ln - (bx1, by1)) * SS]
                if len(pts) < 2:
                    continue
                for width, color in ((under, (10, 14, 24, 80)), (over, MARIGOLD + (255,))):
                    d.line(pts, fill=color, width=width, joint="curve")
                    r = width / 2
                    for x, y in (pts[0], pts[-1]):  # round caps
                        d.ellipse((x - r, y - r, x + r, y + r), fill=color)
        frame = canvas.reduce(SS)
        if alpha < 1:
            frame.putalpha(frame.getchannel("A").point(lambda v: int(v * alpha)))
        self.layer.show(frame, bx1, by1)
        self.shown_static = not moving


# ---------- sketches: diagrams and charts drawn to explain an idea ----------
SK_TITLE = font("bahnschrift.ttf", 17, "SemiBold", "seguisb.ttf")
SK_NODE = font("SegUIVar.ttf", 13, "Semibold Text", "seguisb.ttf")
SK_SMALL = font("SegUIVar.ttf", 11, "Regular")
MUTED_RGB = (154, 163, 184)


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
    ctrl = a + d * 0.5 + (np.array([0.0, px(70)]) if below else normal * dist * bend)
    shaft = _bezier(a, ctrl, b, 22)
    ang = math.atan2(*(b - shaft[-4])[::-1])
    wing = px(11)
    wings = [np.array([b, b - wing * np.array([math.cos(ang + s), math.sin(ang + s)])]) for s in (0.5, -0.5)]
    return [shaft] + wings


def _piece(strokes, texts, dur=0.75):
    lengths = [float(np.sum(np.hypot(*np.diff(ln, axis=0).T))) for ln in strokes]
    return {"lines": strokes, "lengths": lengths, "total": max(1e-6, sum(lengths)),
            "texts": texts, "t0": None, "dur": dur}


def sketch_layout(spec, screen_w):
    """Turn a sketch spec into a card size and drawable pieces (canvas px, supersampled).
    Flow: boxes in columns by arrow order, arrows between them. Bars: a simple bar chart."""
    pad, title_h = px(28), px(48)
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
        label_w = max((SK_SMALL.getlength(lbl[:24]) for _, _, lbl in edges if lbl), default=0)
        bw, bh, gx, gy = px(136), px(62), max(px(56), round(label_w) + px(20)), px(34)
        width = pad * 2 + cols * bw + (cols - 1) * gx
        scale = min(1.0, screen_w * SS * 0.92 / width)  # a wide flow shrinks to fit the screen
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
            strokes = ink_path("box", (x1 + px(4), y1 + px(4), x2 - px(4), y2 - px(4)))
            texts = []
            lines = wrap(n["label"].split(), SK_NODE, bw - px(18))[:2]
            line_h = sum(SK_NODE.getmetrics())
            ty = (y1 + y2) / 2 - line_h * len(lines) / 2
            for ln in lines:
                texts.append(((x1 + x2) / 2, ty, " ".join(ln), SK_NODE, PAPER, "ma"))
                ty += line_h
            for a, b, label in edges:  # arrows into this box
                if b != n["id"] or a not in rects or a == b:
                    continue
                ax1, ay1, ax2, ay2 = rects[a]
                if layer[b] > layer[a]:
                    start, end, below = (ax2 + px(6), (ay1 + ay2) / 2), (x1 - px(8), (y1 + y2) / 2), False
                elif layer[b] == layer[a]:
                    start, end, below = ((ax1 + ax2) / 2, ay2 + px(6)), ((x1 + x2) / 2, y1 - px(8)), False
                else:  # a loop back to an earlier step: curve underneath
                    start, end, below = ((ax1 + ax2) / 2, ay2 + px(6)), ((x1 + x2) / 2, y2 + px(8)), True
                strokes = _arrow_strokes(start, end, below=below) + strokes
                if label:
                    mid = (np.array(start) + np.array(end)) / 2
                    texts.append((mid[0], mid[1] - px(16), label[:24], SK_SMALL, MUTED_RGB, "ms"))
            pieces.append({**_piece(strokes, texts), "id": n["id"]})
    else:  # bars
        bars = spec["bars"]
        top = max(b["value"] for b in bars) or 1
        bw, gap, plot_h = px(44), px(30), px(170)
        W = max(px(380), pad * 2 + len(bars) * bw + (len(bars) - 1) * gap)
        H = title_h + pad + px(18) + plot_h + px(40) + pad
        base_y = title_h + pad + px(18) + plot_h
        x0 = (W - (len(bars) * bw + (len(bars) - 1) * gap)) / 2
        axis = np.array([[pad, base_y], [W - pad, base_y]], float)
        pieces.append({**_piece([axis], [], dur=0.4), "id": "axis"})
        for i, b in enumerate(bars):
            h = max(px(3), plot_h * max(0.0, b["value"]) / top)
            x1 = x0 + i * (bw + gap)
            outline = np.array([[x1, base_y], [x1, base_y - h], [x1 + bw, base_y - h], [x1 + bw, base_y]], float)
            texts = [(x1 + bw / 2, base_y - h - px(6), f"{b['value']:g}", SK_SMALL, PAPER, "ms"),
                     (x1 + bw / 2, base_y + px(8), b["label"][:14], SK_SMALL, MUTED_RGB, "ma")]
            pieces.append({**_piece([outline], texts, dur=0.55), "id": f"bar{i}",
                           "fill": (x1, base_y - h, x1 + bw, base_y)})
    return W, H, pieces


class Sketch:
    """A card in the middle of the screen where Pointy draws a diagram or chart, piece by piece,
    with a pen the buddy can hold. Click-through, hidden from screenshots, redrawn only while moving."""

    FADE = 0.4

    def __init__(self, root):
        self.layer = LayeredWindow(root)
        self.pieces, self.base, self.origin = [], None, (0, 0)
        self.fade_t0 = self.hide_at = None
        self.shown_static = False

    def start(self, spec):
        sw, sh = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
        W, H, self.pieces = sketch_layout(spec, sw)
        W, H = int(W), int(H)
        pad = px(14)
        base = Image.new("RGBA", (W + 2 * pad, H + 2 * pad))
        shadow = Image.new("RGBA", base.size)
        ImageDraw.Draw(shadow).rounded_rectangle((pad, pad + px(4), pad + W, pad + H + px(4)), px(18),
                                                 fill=(5, 8, 16, 120))
        base.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(px(7))))
        d = ImageDraw.Draw(base)
        d.rounded_rectangle((pad, pad, pad + W, pad + H), px(18), fill=INK + (252,))
        d.text((pad + px(28), pad + px(16)), spec["title"][:60], font=SK_TITLE, fill=MARIGOLD + (255,))
        for p in self.pieces:  # piece coordinates are inside the card; move them onto the padded canvas
            p["lines"] = [ln + pad for ln in p["lines"]]
            p["texts"] = [(x + pad, y + pad, *rest) for x, y, *rest in p["texts"]]
            if "fill" in p:
                f = p["fill"]
                p["fill"] = (f[0] + pad, f[1] + pad, f[2] + pad, f[3] + pad)
        self.base = base
        self.origin = ((sw - base.width / SS) / 2, max(px(60) / SS, sh * 0.16))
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
                tip = Ink._partial(p, Ink._progress(p, now))[1]
                if tip is not None:
                    return (self.origin[0] + tip[0] / SS, self.origin[1] + tip[1] / SS)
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
        under, over = round(INK_W * 1.9 * DPI * SS), round(INK_W * 0.85 * DPI * SS)
        for p in self.pieces:
            if p["t0"] is None or now < p["t0"]:
                continue
            prog = Ink._progress(p, now)
            if "fill" in p and prog > 0.6:
                d.rectangle(p["fill"], fill=MARIGOLD + (int(70 * min(1.0, (prog - 0.6) / 0.4)),))
            for ln in Ink._partial(p, prog)[0]:
                pts = [tuple(v) for v in ln]
                if len(pts) < 2:
                    continue
                for width, color in ((under, (5, 8, 16, 90)), (over, MARIGOLD + (255,))):
                    d.line(pts, fill=color, width=width, joint="curve")
                    r = width / 2
                    for x, y in (pts[0], pts[-1]):
                        d.ellipse((x - r, y - r, x + r, y + r), fill=color)
            t_alpha = min(1.0, max(0.0, (now - p["t0"] - p["dur"] * 0.5) / 0.35))  # words appear as the pen finishes
            if t_alpha > 0:
                for x, y, text, f, color, anchor in p["texts"]:
                    d.text((x, y), text, font=f, fill=tuple(color) + (int(255 * t_alpha),), anchor=anchor)
        canvas.alpha_composite(overlay)
        frame = canvas.reduce(SS)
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
