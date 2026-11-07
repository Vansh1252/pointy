"""The buddy: a marigold arrow beside the mouse that flies to things and speaks in a bubble."""
import ctypes
import ctypes.wintypes as wt
import math
import time

from PIL import Image, ImageDraw, ImageFilter
import numpy as np

from . import layered
from . import style
from . import win32


def arrow_sprites(color=style.MARIGOLD):
    """Upright arrow (tip at top-centre) and its soft shadow, supersampled."""
    s = style.px(1)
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


class Bubble:
    """Speech bubble laid out once for the full text, then revealed word by word
    so it never changes size while it 'types'."""

    PAD_X, PAD_Y, RADIUS, MAX_W, SHADOW, MAX_LINES = 14, 11, 14, 300, 10, 7

    def __init__(self, text, label=None):
        self.label = label
        max_w = style.px(self.MAX_W) - 2 * style.px(self.PAD_X)
        self.lines = style.wrap(text.split(), style.BODY, max_w)
        if len(self.lines) > self.MAX_LINES:  # long answers get cut, not a bubble taller than the screen
            self.lines = self.lines[:self.MAX_LINES]
            self.lines[-1] = self.lines[-1] + ["…"]
            while len(self.lines[-1]) > 2 and style.BODY.getlength(" ".join(self.lines[-1])) > max_w:
                del self.lines[-1][-2]
        self.words = [w for line in self.lines for w in line]
        self.text = " ".join(self.words)
        asc, desc = style.BODY.getmetrics()
        self.line_h = round((asc + desc) * 1.18)
        self.label_h = round(sum(style.LABEL.getmetrics()) * 1.25) if label else 0
        text_w = max(style.BODY.getlength(" ".join(l)) for l in self.lines) if self.lines else 0
        if label:
            text_w = max(text_w, style.LABEL.getlength(label))
        self.box_w = round(text_w) + 2 * style.px(self.PAD_X)
        self.box_h = self.label_h + self.line_h * len(self.lines) + 2 * style.px(self.PAD_Y)
        sh = style.px(self.SHADOW)
        self.size = (self.box_w + 2 * sh, self.box_h + 2 * sh)
        self._cache = (None, None)
        self._base_img = None

    def _base(self):
        sh = style.px(self.SHADOW)
        img = style.card(self.box_w, self.box_h, style.px(self.RADIUS), pad=sh)
        d = ImageDraw.Draw(img)
        if self.label:
            d.text((sh + style.px(self.PAD_X), sh + style.px(self.PAD_Y)), self.label, font=style.LABEL, fill=style.MARIGOLD + (255,))
        return img

    def render(self, revealed):
        if self._cache[0] == revealed:
            return self._cache[1]
        if self._base_img is None:
            self._base_img = self._base()
        img = self._base_img.copy()
        d = ImageDraw.Draw(img)
        sh = style.px(self.SHADOW)
        x, y = sh + style.px(self.PAD_X), sh + style.px(self.PAD_Y) + self.label_h
        left = revealed
        for line in self.lines:
            if left <= 0:
                break
            d.text((x, y), " ".join(line[:left]), font=style.BODY, fill=style.PAPER + (255,))
            left -= len(line)
            y += self.line_h
        self._cache = (revealed, img)
        return img
_think_base = None


def thinking_bubble(t):
    global _think_base
    sh, r = style.px(10), style.px(5)
    w, h = style.px(64), style.px(34)
    if _think_base is None:
        _think_base = style.card(w, h, style.px(17), pad=sh, shadow=100)
    img = _think_base.copy()
    d = ImageDraw.Draw(img)
    for i in range(3):
        phase = (t * 2.4 - i * 0.18) % 1
        lift = math.sin(phase * math.pi) * style.px(4) if phase < 0.5 else 0  # hop, then rest
        cx, cy = sh + style.px(17) + i * style.px(15), sh + h / 2 - lift
        a = 150 + int(105 * (lift / style.px(4)))
        d.ellipse((cx - r / 1.6, cy - r / 1.6, cx + r / 1.6, cy + r / 1.6), fill=style.PAPER + (a,))
    return img


def layout(pos, W, H, has_bubble, screen):
    """Where the arrow tip sits inside a W x H (supersampled) canvas, and whether the
    bubble flips left/up to stay on a screen of size `screen` (device pixels)."""
    if not has_bubble:
        return np.array([W / 2, H / 2]), False, False
    flip_x = pos[0] + (W - style.px(70)) / style.SS > screen[0]
    flip_y = pos[1] + (H - style.px(70)) / style.SS > screen[1]
    tip = np.array([W - style.px(70) if flip_x else style.px(70), H - style.px(70) if flip_y else style.px(70)], float)
    return tip, flip_x, flip_y
REST_ANGLE = -45.0  # degrees; arrow tip points up-left like a normal cursor


class Buddy:
    def __init__(self, root, mic_level=lambda: 0.0, show_idle=lambda: True):
        self.layer = layered.LayeredWindow(root)
        self.mic_level, self.show_idle = mic_level, show_idle
        self.arrow, self.arrow_shadow, self.tip = arrow_sprites()
        self.arrows = {"idle": self.arrow, "thinking": self.arrow,
                       "listening": arrow_sprites(style.CORAL)[0], "paused": arrow_sprites(style.SLATE)[0]}
        self.arrows["dictating"] = self.arrows["listening"]
        p = wt.POINT()
        win32.user32.GetCursorPos(ctypes.byref(p))
        self.pos = np.array([p.x + 14.0 * style.DPI, p.y + 18.0 * style.DPI])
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
        ctrl = start + d * 0.5 + normal * min(140.0, dist * 0.22) * style.DPI  # gentle arc
        dur = min(0.95, 0.38 + dist / (2600 * style.DPI))
        self.flight = (start, ctrl, end, time.perf_counter(), dur)

    def _cursor(self):
        p = wt.POINT()
        win32.user32.GetCursorPos(ctypes.byref(p))
        return np.array([p.x + 14.0 * style.DPI, p.y + 18.0 * style.DPI])

    def _move(self, now, dt):
        if self.flight:
            start, ctrl, end, t0, dur = self.flight
            t = min(1.0, (now - t0) / dur)
            e = style.ease_in_out_cubic(t)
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
                if np.hypot(*(home - self.pos)) > 60 * style.DPI:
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
            W, H = bw + style.px(110), bh + style.px(110)
        elif has_bubble:
            W, H = style.px(200), style.px(170)
        else:
            W, H = style.px(150), style.px(150)
        screen = (win32.user32.GetSystemMetrics(0), win32.user32.GetSystemMetrics(1))
        tip_local, flip_x, flip_y = layout(self.pos, W, H, has_bubble, screen)
        canvas = Image.new("RGBA", (W, H))
        self._draw_ripple(canvas, tip_local, now)
        self._draw_halo(canvas, tip_local, dt)
        self._draw_arrow(canvas, tip_local)
        if has_bubble:
            self._draw_bubble(canvas, tip_local, flip_x, flip_y, now)
        origin = self.pos - tip_local / style.SS
        return canvas.reduce(style.SS), (origin[0], origin[1])

    def _draw_arrow(self, canvas, tip_local):
        arrow = self.arrows.get(self.state, self.arrow)
        breathe = 1 + 0.035 * math.sin(time.perf_counter() * 2.2) if self.state == "idle" and not self.flight else 1
        for sprite, offset in ((self.arrow_shadow, (0, style.px(2.5))), (arrow, (0, 0))):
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
        centre = tip_local + np.array([math.cos(r_ang), math.sin(r_ang)]) * style.px(15)
        n = len(self.bars)
        noise = np.abs(np.sin(np.arange(n) * 1.7 + time.perf_counter() * 9))
        self.bars += ((0.25 + 0.75 * noise) * self.level - self.bars) * min(1.0, dt * 18)
        d = ImageDraw.Draw(canvas)
        alpha = 230 if hearing else int(230 * self.level)
        for i in range(n):
            a = 2 * math.pi * i / n
            r0 = style.px(24)
            r1 = r0 + style.px(3) + self.bars[i] * style.px(16)
            p0 = centre + np.array([math.cos(a), math.sin(a)]) * r0
            p1 = centre + np.array([math.cos(a), math.sin(a)]) * r1
            d.line([tuple(p0), tuple(p1)], fill=style.CORAL + (alpha,), width=style.px(2.6))

    def _draw_ripple(self, canvas, tip_local, now):
        if self.ripple_t0 is None:
            return
        t = (now - self.ripple_t0) / 0.75
        if t >= 1:
            self.ripple_t0 = None
            return
        e = style.ease_out_cubic(t)
        r = style.px(5) + e * style.px(30)
        d = ImageDraw.Draw(canvas)
        cx, cy = tip_local
        d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=style.MARIGOLD + (int(220 * (1 - t)),), width=style.px(2.5))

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
            appear = style.ease_out_cubic(min(1.0, elapsed / 0.2))
            alpha = appear
            if self.fade_t0 is not None:
                alpha = 1 - min(1.0, (now - self.fade_t0) / 0.22)
        scale = 0.92 + 0.08 * appear
        if scale != 1:
            img = img.resize((round(img.width * scale), round(img.height * scale)), Image.BICUBIC)
        if alpha < 1:
            img = img.copy()
            img.putalpha(img.getchannel("A").point(lambda v: int(v * alpha)))
        gap = np.array([style.px(14), style.px(16)])
        x = tip_local[0] - img.width - gap[0] + style.px(10) if flip_x else tip_local[0] + gap[0]
        y = tip_local[1] - img.height - gap[1] + style.px(10) if flip_y else tip_local[1] + gap[1]
        canvas.alpha_composite(img, (max(0, round(x)), max(0, round(y))))
