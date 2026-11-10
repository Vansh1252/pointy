"""Reading the whole page the user is looking at (select-all + copy in allowlisted apps)."""
import logging
import time

from pynput import keyboard

from . import screen
from . import win32

log = logging.getLogger("pointy")


# Apps where select-all + copy is safe and gives the document's text. Never terminals (Ctrl+C stops
# programs there) and never unknown apps.
COPY_APPS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe",
             "notepad.exe", "winword.exe", "wordpad.exe", "acrobat.exe", "acrord32.exe", "sumatrapdf.exe"}
PAGE_WORDS = ("summar", "explain", "understand", "page", "article", "document", "pdf", "email", "read",
              "whole", "entire", "full ", "everything", "tl;dr", "tldr", "below", "rest of", "key points",
              "what does this say", "what is this about")
MAX_PAGE_CHARS = 12000


def wants_page(text):
    t = text.lower()
    return any(w in t for w in PAGE_WORDS)
target_window = [None]  # the last window the user worked in that isn't Pointy


def note_foreground():
    h = win32.user32.GetForegroundWindow()
    if h and win32.window_pid(h) not in win32.OWN_PIDS:
        target_window[0] = h


def read_page():
    """The full text of the window the user is working in, via select-all + copy, with their
    clipboard put back. None when the app isn't on the safe list or the window can't be brought forward."""
    hwnd = target_window[0]
    if not hwnd or not win32.user32.IsWindow(hwnd):
        return None
    app = win32.process_name(hwnd)
    if screen.is_private(app):
        log.info("not reading the page: %s is on the private list", app)
        return None
    if app not in COPY_APPS:
        log.info("not reading the page: %s isn't on the copy allowlist", app or "unknown app")
        return None
    if win32.user32.GetForegroundWindow() != hwnd:
        win32.user32.SetForegroundWindow(hwnd)
        time.sleep(0.25)
    if win32.user32.GetForegroundWindow() != hwnd:  # never send keys to a window we didn't mean
        log.info("not reading the page: couldn't bring %s to the front", app)
        return None
    text = _copy(select_all=True)
    if not text or len(text.strip()) < 200:  # a text box or the address bar was focused, not the page
        log.info("page copy from %s gave %d chars; using the screenshot only", app, len(text or ""))
        return None
    text = "\n".join(line.rstrip() for line in text.strip().splitlines() if line.strip())
    log.info("read the page from %s: %d chars", app, len(text))
    return text


def _copy(select_all=False, shift=False):
    """Copy from the focused window (optionally Ctrl+A first) and return the text, putting the user's
    clipboard back afterwards. None if nothing was copied within 1.5 s."""
    old = win32.clipboard_text()
    seq = win32.user32.GetClipboardSequenceNumber()
    kb = keyboard.Controller()
    with kb.pressed(keyboard.Key.ctrl):
        if select_all:
            kb.press("a"); kb.release("a")
            time.sleep(0.05)
        if shift:
            with kb.pressed(keyboard.Key.shift):
                kb.press("c"); kb.release("c")
        else:
            kb.press("c"); kb.release("c")
    deadline = time.monotonic() + 1.5
    while win32.user32.GetClipboardSequenceNumber() == seq and time.monotonic() < deadline:
        time.sleep(0.03)
    text = win32.clipboard_text() if win32.user32.GetClipboardSequenceNumber() != seq else None
    if old is not None:
        win32.set_clipboard_text(old)
    return text


# In terminals Ctrl+C stops the running program, so copy with Ctrl+Shift+C there.
TERMINALS = {"windowsterminal.exe", "wt.exe", "cmd.exe", "powershell.exe", "pwsh.exe", "conhost.exe",
             "mintty.exe", "alacritty.exe", "wezterm-gui.exe", "putty.exe"}


def read_selection():
    """The text the user has selected in the window they're working in, or None if nothing is selected."""
    hwnd = win32.user32.GetForegroundWindow()
    if not hwnd or win32.window_pid(hwnd) in win32.OWN_PIDS:
        return None
    app = win32.process_name(hwnd) or ""
    if screen.is_private(app):  # a password manager's selection never gets copied
        log.info("not copying the selection: %s is on the private list", app)
        return None
    text = _copy(shift=app in TERMINALS)
    text = (text or "").strip()
    log.info("copied the selection from %s: %d chars", app or "unknown app", len(text))
    return text or None


def page_note(text):
    cut = len(text) > MAX_PAGE_CHARS
    return (f"\n\nFull text of the window they're looking at, including parts scrolled out of view"
            f"{' (cut short, it is longer)' if cut else ''}:\n\"\"\"\n{text[:MAX_PAGE_CHARS]}\n\"\"\"")
