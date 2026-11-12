"""Exact pointing: Windows UI Automation knows where every button, field and menu item really is. The model's
box is a rough guess from a shrunk screenshot, so we look at what's actually under it and snap to that control."""
import concurrent.futures
import functools
import logging
import re
import threading

from . import replies
from . import win32

log = logging.getLogger("pointy")
# Control types worth pointing at (UIA_*ControlTypeId): buttons, fields, links, menu and list items, tabs...
CLICKABLE = {50000, 50002, 50003, 50004, 50005, 50007, 50011, 50013, 50015, 50019, 50024, 50029, 50031, 50036}
TEXTLIKE = {50006, 50020, 50026}  # images, text and group labels: fine when their name matches
_local = threading.local()
# Every UI Automation call runs on this one long-lived thread. Questions run on short-lived threads; COM objects
# made there were freed later from another thread, which crashed the whole engine (exit 0xC0000005).
_pool = concurrent.futures.ThreadPoolExecutor(1, thread_name_prefix="uia")


def _on_uia_thread(fn):
    @functools.wraps(fn)
    def run(*a, **kw):
        if threading.current_thread().name.startswith("uia"):
            return fn(*a, **kw)
        return _pool.submit(fn, *a, **kw).result()
    return run


def _automation():
    """The UI Automation object for this thread (COM objects belong to the thread that made them)."""
    if not hasattr(_local, "uia"):
        import comtypes
        import comtypes.client
        try:
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        except OSError:  # this thread already has COM (comtypes sets it up on the thread that imports it)
            pass
        _local.mod = comtypes.client.GetModule("UIAutomationCore.dll")
        _local.uia = comtypes.client.CreateObject(_local.mod.CUIAutomation, interface=_local.mod.IUIAutomation)
        _local.walker = _local.uia.ControlViewWalker
    return _local.uia, _local.mod, _local.walker


@_on_uia_thread
def controls_at(x, y, depth=3):
    """The control under a screen point and a few of its parents: [(rect, name, control type)], innermost first."""
    uia, mod, walker = _automation()
    el = uia.ElementFromPoint(mod.tagPOINT(int(x), int(y)))
    out = []
    for _ in range(depth):
        if not el or el.CurrentProcessId in win32.OWN_PIDS:
            break
        r = el.CurrentBoundingRectangle
        out.append(((r.left, r.top, r.right, r.bottom), el.CurrentName or "", el.CurrentControlType))
        el = walker.GetParentElement(el)
    return out


def _words(text):
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 1 and w not in ("the", "button", "icon", "menu")}


def _overlap(a, b):
    """How much of the smaller box lies inside the other (0-1)."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    smaller = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return w * h / max(smaller, 1)


def score(guess, label, rect, name, ctype):
    """How likely this control is the one the model meant (0 = not at all)."""
    w, h = rect[2] - rect[0], rect[3] - rect[1]
    gw, gh = guess[2] - guess[0], guess[3] - guess[1]
    if w < 6 or h < 6 or w * h > max(9 * gw * gh, 120 * 120 * 4):  # a whole window or panel is no answer
        return 0.0
    wanted, have = _words(label), _words(name)
    named = len(wanted & have) / len(wanted) if wanted else 0.0
    if ctype not in CLICKABLE and not (ctype in TEXTLIKE and named):
        return 0.0
    near = _overlap(guess, rect)
    cx, cy = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
    gx, gy = (guess[0] + guess[2]) / 2, (guess[1] + guess[3]) / 2
    distance = (abs(cx - gx) + abs(cy - gy)) / max(gw + gh, 40)
    return 2.0 * named + 1.0 * near + 0.3 * (ctype in CLICKABLE) - 0.4 * distance


def locate(box, geom, label=""):
    """Where a model's 0-1000 box really is on screen (desktop px), snapped to the control there; None without a box."""
    return snap(replies.to_rect(box, geom), label) if box else None


def snap(guess, label="", probe=None):
    """The real control's box for the model's guess, or the guess itself when nothing fits well.
    Looks at a grid of points over the guess (a bit wider when a name is given, since that can confirm it)."""
    probe = probe or controls_at
    x1, y1, x2, y2 = guess
    w, h = x2 - x1, y2 - y1
    grow = 0.6 if label else 0.15
    xs = [x1 - w * grow + (w * (1 + 2 * grow)) * i / 4 for i in range(5)]
    ys = [y1 - h * grow + (h * (1 + 2 * grow)) * i / 2 for i in range(3)]
    points = [((x1 + x2) / 2, (y1 + y2) / 2)] + [(x, y) for y in ys for x in xs]
    best, best_score, seen = None, 0.9, set()
    try:
        for x, y in points:
            for rect, name, ctype in probe(x, y):
                if rect in seen:
                    continue
                seen.add(rect)
                s = score(guess, label, rect, name, ctype)
                if s > best_score:
                    best, best_score = (rect, name), s
    except Exception:
        log.exception("UI Automation lookup failed; using the model's box")
        return guess
    if best is None:
        return guess
    log.info("snapped %r to the %r control at %s", label, best[1], best[0])
    return tuple(float(v) for v in best[0])


# What the model sees in the list, by control type. Text, images and panels are left out: they aren't acted on.
KINDS = {50000: "button", 50002: "checkbox", 50003: "dropdown", 50004: "field", 50005: "link", 50007: "item",
         50011: "menu item", 50013: "option", 50015: "slider", 50019: "tab", 50024: "item", 50029: "item",
         50031: "button"}
MAX_LISTED = 80  # enough for a page of results; each one costs the model ~10 tokens to read


@_on_uia_thread
def on_screen(geom, limit=MAX_LISTED):
    """The buttons, links and fields in the front window that are on the captured monitor, in reading order:
    [(rect, kind, name)]. One cached query, so even a busy web page takes well under a second."""
    left, top, w, h = geom
    try:
        uia, mod, _ = _automation()
        root = uia.ElementFromHandle(win32.user32.GetForegroundWindow())
        if not root or root.CurrentProcessId in win32.OWN_PIDS:
            return []
        req = uia.CreateCacheRequest()
        for prop in (30005, 30003, 30001):  # name, control type, bounding rectangle
            req.AddProperty(prop)
        visible = uia.CreatePropertyCondition(30022, False)  # IsOffscreen = False
        found = root.FindAllBuildCache(4, visible, req)  # 4 = all descendants
    except Exception:
        log.exception("couldn't list the controls on screen")
        return []
    out, seen = [], set()
    for i in range(found.Length if found else 0):
        try:
            el = found.GetElement(i)
            kind, name = KINDS.get(el.CachedControlType), " ".join((el.CachedName or "").split())
            r = el.CachedBoundingRectangle
            rect = (r.left, r.top, r.right, r.bottom)
        except Exception:  # gone while we looked (the page was still changing after a click): skip it
            continue
        if (not kind or not name or rect[2] - rect[0] < 4 or rect[3] - rect[1] < 4 or (name, rect) in seen
                or rect[2] <= left or rect[0] >= left + w or rect[3] <= top or rect[1] >= top + h):
            continue
        seen.add((name, rect))
        out.append((rect, kind, name))
    out.sort(key=lambda c: (round(c[0][1] / 16), c[0][0]))  # rows, then left to right
    return out[:limit]


def listing(controls, geom):
    """The list as the model reads it: number, kind, name and where it is on the 0-1000 screenshot scale."""
    left, top, w, h = geom
    lines = []
    for i, (r, kind, name) in enumerate(controls, 1):
        x, y = round(((r[0] + r[2]) / 2 - left) / w * 1000), round(((r[1] + r[3]) / 2 - top) / h * 1000)
        lines.append(f'{i}. {kind} "{name[:70]}" at ({x}, {y})')
    return "\n".join(lines)


@_on_uia_thread
def focused_is_password():
    """Whether the keyboard focus is in a password box (UI Automation knows, whatever the app looks like)."""
    try:
        uia, _, _ = _automation()
        el = uia.GetFocusedElement()
        return bool(el and el.CurrentIsPassword)
    except Exception:
        log.exception("couldn't check the focused control")
        return False
