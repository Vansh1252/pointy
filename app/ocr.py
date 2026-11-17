"""Reading text off the screen with Windows' own OCR: on the PC, no download, about a tenth of a second for a
window. "Copy the text from this image", "copy the text on my screen", or circle something and say "copy this
text": what's written there goes on the clipboard, even in pictures, videos and apps that won't let you select."""
import asyncio
import atexit
import logging
import re

from . import screen, win32

log = logging.getLogger("pointy")
_engine = {}  # the OCR engine, made once (None: OCR isn't available on this PC)
# Let go of it before Python shuts down: released after Windows' runtime is gone, it crashes the exit.
atexit.register(_engine.clear)
WANTS = re.compile(r"^(?:copy|grab|extract|get|pull|read and copy)(?: me)?(?: all)? (?:the |this |that )?(?:text|words|writing)"
                   r"(?: (?:from|in|on|off|of) (?:the |this |that |my )?(?P<where>image|picture|photo|screenshot|screen|"
                   r"window|page|video|app|pdf|it|here|this|that))?$|^copy (?:what(?:'s| is) (?:written|on (?:the |my )?screen)"
                   r"(?: (?:here|in this (?:image|picture|window)))?|this text)$", re.I)


def engine():
    if "e" not in _engine:
        try:
            from winrt.windows.media.ocr import OcrEngine
            _engine["e"] = OcrEngine.try_create_from_user_profile_languages()
        except Exception:
            log.exception("Windows OCR isn't available")
            _engine["e"] = None
    return _engine["e"]


def _recognise(img):
    eng = engine()
    if eng is None:
        return None
    from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.storage.streams import DataWriter
    rgba = img.convert("RGBA")
    writer = DataWriter()
    writer.write_bytes(rgba.tobytes())
    bitmap = SoftwareBitmap.create_copy_from_buffer(writer.detach_buffer(), BitmapPixelFormat.RGBA8, rgba.width,
                                                   rgba.height, BitmapAlphaMode.PREMULTIPLIED)

    async def recognise():
        return await eng.recognize_async(bitmap)

    return asyncio.run(recognise())


def read_words(img):
    """Every word Windows OCR finds in a PIL image: [(text, (x1, y1, x2, y2), line number)], in image pixels."""
    result = _recognise(img)
    out = []
    for n, line in enumerate(result.lines if result else []):
        for w in line.words:
            r = w.bounding_rect
            out.append((w.text, (r.x, r.y, r.x + r.width, r.y + r.height), n))
    return out


def read_text(img):
    """The text in a PIL image, line by line. Small text is enlarged first: OCR reads it far better."""
    if img.height < 400 or img.width < 400:
        img = img.resize((img.width * 2, img.height * 2))
    result = _recognise(img)
    lines = [line.text for line in result.lines] if result else []
    return "\n".join(t for t in lines if len(t.strip()) > 1)  # a lone "x" or "o" is a window's close button


def area(region=None):
    """What to read: the circled area, else the window under the mouse (desktop px)."""
    if region:
        return region
    hwnd = win32.window_at(*win32.cursor_pos())
    r = win32._RECT()
    if hwnd and win32.user32.GetWindowRect(hwnd, win32.ctypes.byref(r)) and r.right - r.left > 20:
        left, top, w, h = screen.mouse_monitor()
        return max(r.left, left), max(r.top, top), min(r.right, left + w), min(r.bottom, top + h)
    left, top, w, h = screen.mouse_monitor()
    return left, top, left + w, top + h


def copy(region=None):
    """Read the text there and put it on the clipboard; returns what to say."""
    if engine() is None:
        return "Windows' text recognition isn't available on this PC, so I can't read text off the screen."
    try:
        img, _ = screen.grab_region(area(region))
    except screen.Private as e:
        return str(e)
    text = read_text(img).strip()
    if not text:
        return "I couldn't find any text there."
    win32.set_clipboard_text(text)
    words = len(text.split())
    start = " ".join(text.split()[:8]) + ("..." if words > 8 else "")
    return f"Copied {words} word{'s' if words != 1 else ''} to your clipboard: \"{start}\""
