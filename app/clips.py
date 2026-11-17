"""Clipboard history: the last 20 bits of text the user copied, in memory only (never saved, never sent to the model
unless asked). "what did I copy earlier" lists them; "paste what I copied before this" or "paste number 3" pastes
one. Not kept: what's copied from a private-list app or a password manager (they mark their copies so), and what
Pointy itself puts on the clipboard (reading a page, dictation)."""
import collections
import ctypes
import logging
import re
import time

from . import bus, screen, win32

log = logging.getLogger("pointy")
history = collections.deque(maxlen=20)  # newest first; history[0] is what's on the clipboard now
LIST = re.compile(r"^(?:what did i copy(?: earlier| before| today| recently)?|(?:show|read)(?: me)? my clipboard(?: history)?|"
                  r"(?:my )?clipboard history|what(?:'s| is) (?:in )?my clipboard history)$", re.I)
NUMBER = {"second": 2, "third": 3, "fourth": 4, "fifth": 5, "2nd": 2, "3rd": 3, "4th": 4, "5th": 5}
PASTE = re.compile(r"^paste (?:(?:what|the thing) i copied before (?:this|that)|the (?:previous|last|earlier|other) "
                   r"(?:thing i copied|copy|clip)|my (?:previous|last|earlier) copy|(?:number|clip|item) (?P<n>\d{1,2})|"
                   r"the (?P<nth>second|third|fourth|fifth|2nd|3rd|4th|5th)(?: (?:one|thing|item|clip))?(?: i copied)?)$", re.I)
_seq = ctypes.windll.user32.GetClipboardSequenceNumber
# Password managers mark what they copy with these, asking clipboard history apps to skip it.
SKIP = [ctypes.windll.user32.RegisterClipboardFormatW(n) for n in
        ("ExcludeClipboardContentFromMonitorProcessing", "Clipboard Viewer Ignore")]
_HISTORY_OK = ctypes.windll.user32.RegisterClipboardFormatW("CanIncludeInClipboardHistory")


def _private():
    if any(win32.user32.IsClipboardFormatAvailable(f) for f in SKIP):
        return True
    if win32.user32.IsClipboardFormatAvailable(_HISTORY_OK):
        def no():
            h = win32.user32.GetClipboardData(_HISTORY_OK)
            p = win32.kernel32.GlobalLock(h) if h else None
            try:
                return bool(p) and ctypes.c_uint32.from_address(p).value == 0
            finally:
                if p:
                    win32.kernel32.GlobalUnlock(h)
        if win32._with_clipboard(no):
            return True
    return screen.is_private(win32.process_name(win32.user32.GetForegroundWindow()))


def keep(text):
    """Add a copy to the history; one already there stays where it is (Pointy putting it back after a paste)."""
    if text and text.strip() and text not in history:
        history.appendleft(text[:20000])


def watch():
    """Notice each new copy (checked every second)."""
    last = _seq()
    while True:
        time.sleep(1)
        try:
            seq = _seq()
            if seq == last:
                continue
            last = seq
            if bus.working.is_set() or _private():  # Pointy copying a page or pasting dictation; or private
                continue
            keep(win32.clipboard_text())
        except Exception:
            log.exception("clipboard history check failed")


def short(text, n=60):
    t = " ".join(text.split())
    return t if len(t) <= n else t[:n - 1] + "…"


def reply(q):
    """(what to say, the list) for "what did I copy", or None."""
    if not LIST.match(q):
        return None
    if not history:
        return "I haven't seen you copy anything since I started.", ""
    items = list(history)[:10]
    return (f"Your last {len(items)} copies, newest first. Say \"paste number 2\" to paste one.",
            "\n".join(f"{i}. {short(t, 120)}" for i, t in enumerate(items, 1)))


def wanted(q):
    """The text "paste what I copied before this" or "paste number 3" means, or None."""
    m = PASTE.match(q)
    if not m:
        return None
    i = int(m.group("n")) if m.group("n") else NUMBER[m.group("nth").lower()] if m.group("nth") else 2
    return history[i - 1] if 0 < i <= len(history) else None
