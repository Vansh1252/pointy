"""Every direct Windows API call in one place: DPI, clipboard, processes, cursor and fullscreen detection."""
import ctypes
import ctypes.wintypes as wt
import os
import re
import time
from pathlib import Path

ctypes.windll.shcore.SetProcessDpiAwareness(2)  # every window and screenshot in physical pixels
# Pointy's windows belong to the Electron app that started this process, not to Python.
OWN_PIDS = {os.getpid(), int(os.environ.get("POINTY_UI_PID") or 0)}

user32, gdi32, kernel32 = ctypes.windll.user32, ctypes.windll.gdi32, ctypes.windll.kernel32
CF_UNICODETEXT = 13


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", _RECT), ("rcWork", _RECT), ("dwFlags", wt.DWORD)]


def _sig(fn, restype=None, argtypes=None):
    """Declare a Windows function's types. Without this, 64-bit handles get cut to 32 bits."""
    if restype is not None:
        fn.restype = restype
    if argtypes is not None:
        fn.argtypes = argtypes


# windows
_sig(user32.GetForegroundWindow, wt.HWND)
_sig(user32.GetParent, wt.HWND, [wt.HWND])
_sig(user32.SetForegroundWindow, None, [wt.HWND])
_sig(user32.IsWindow, None, [wt.HWND])
_sig(user32.GetWindowThreadProcessId, None, [wt.HWND, ctypes.POINTER(wt.DWORD)])
_sig(user32.GetClassNameW, None, [wt.HWND, wt.LPWSTR, ctypes.c_int])
_sig(user32.GetWindowRect, None, [wt.HWND, ctypes.POINTER(_RECT)])
_sig(user32.MonitorFromWindow, wt.HANDLE, [wt.HWND, wt.DWORD])
_sig(user32.GetMonitorInfoW, None, [wt.HANDLE, ctypes.POINTER(_MONITORINFO)])
# clipboard
_sig(user32.OpenClipboard, None, [wt.HWND])
_sig(user32.GetClipboardData, wt.HANDLE, [wt.UINT])
_sig(user32.SetClipboardData, wt.HANDLE, [wt.UINT, wt.HANDLE])
_sig(kernel32.GlobalLock, ctypes.c_void_p, [wt.HGLOBAL])
_sig(kernel32.GlobalUnlock, None, [wt.HGLOBAL])
_sig(kernel32.GlobalAlloc, wt.HGLOBAL, [wt.UINT, ctypes.c_size_t])
# processes
_sig(kernel32.OpenProcess, wt.HANDLE)
_sig(kernel32.QueryFullProcessImageNameW, None, [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)])


# ---------- clipboard ----------
def _with_clipboard(fn):
    for _ in range(20):  # another app may hold the clipboard for a moment
        if user32.OpenClipboard(None):
            try:
                return fn()
            finally:
                user32.CloseClipboard()
        time.sleep(0.02)
    return None


def clipboard_text():
    def read():
        h = user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return None
        p = kernel32.GlobalLock(h)
        try:
            return ctypes.wstring_at(p) if p else None
        finally:
            kernel32.GlobalUnlock(h)
    return _with_clipboard(read)


def set_clipboard_text(text):
    data = text.encode("utf-16-le") + b"\0\0"
    h = kernel32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE; the clipboard owns it after SetClipboardData
    p = kernel32.GlobalLock(h)
    ctypes.memmove(p, data, len(data))
    kernel32.GlobalUnlock(h)

    def write():
        user32.EmptyClipboard()
        return bool(user32.SetClipboardData(CF_UNICODETEXT, h))
    return _with_clipboard(write)


# ---------- windows, processes, cursor ----------
def window_pid(hwnd):
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def process_name(hwnd):
    h = kernel32.OpenProcess(0x1000, False, window_pid(hwnd))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf, size = ctypes.create_unicode_buffer(520), wt.DWORD(520)
        ok = kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
        return Path(buf.value).name.lower() if ok else ""
    finally:
        kernel32.CloseHandle(h)


def cursor_pos():
    p = wt.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def foreground_fullscreen():
    """True when a game, video or slideshow fills the whole screen (not just a maximised window)."""
    h = user32.GetForegroundWindow()
    if not h or window_pid(h) in OWN_PIDS:
        return False
    cls = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(h, cls, 64)
    if cls.value in ("Progman", "WorkerW", "Shell_TrayWnd"):  # the desktop and taskbar
        return False
    r, mi = _RECT(), _MONITORINFO()
    mi.cbSize = ctypes.sizeof(_MONITORINFO)
    if not user32.GetWindowRect(h, ctypes.byref(r)) or not user32.GetMonitorInfoW(user32.MonitorFromWindow(h, 2), ctypes.byref(mi)):
        return False
    m = mi.rcMonitor
    style = user32.GetWindowLongW(h, -16) & 0xFFFFFFFF  # GWL_STYLE
    return is_fullscreen((r.left, r.top, r.right, r.bottom), (m.left, m.top, m.right, m.bottom), style)


def is_fullscreen(rect, monitor, style):
    """Covers the whole monitor AND has no title bar or resize frame. The second part matters: with an
    auto-hiding taskbar, an ordinary maximised window also covers the whole monitor."""
    covers = rect[0] <= monitor[0] and rect[1] <= monitor[1] and rect[2] >= monitor[2] and rect[3] >= monitor[3]
    framed = bool(style & 0x00C00000) or bool(style & 0x00040000)  # WS_CAPTION, WS_THICKFRAME
    return covers and not framed


_EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
_sig(user32.IsWindowVisible, wt.BOOL, [wt.HWND])
_sig(user32.IsIconic, wt.BOOL, [wt.HWND])


def _cloaked(hwnd):
    """Hidden by Windows itself (another virtual desktop, a suspended Store app) although marked visible."""
    val = ctypes.c_int(0)
    try:
        ctypes.windll.dwmapi.DwmGetWindowAttribute(wt.HWND(hwnd), 14, ctypes.byref(val), ctypes.sizeof(val))
    except OSError:
        return False
    return bool(val.value)


def windows_on(area):
    """Process names of the windows that can be seen on `area` (left, top, right, bottom, desktop px):
    visible, not minimised, not cloaked, overlapping it. Pointy's own windows are left out."""
    names = set()

    def visit(hwnd, _):
        r = _RECT()
        if (user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd) and not _cloaked(hwnd)
                and window_pid(hwnd) not in OWN_PIDS and user32.GetWindowRect(hwnd, ctypes.byref(r))
                and r.right > area[0] and r.left < area[2] and r.bottom > area[1] and r.top < area[3]
                and r.right - r.left > 1 and r.bottom - r.top > 1):
            names.add(process_name(hwnd))
        return True

    user32.EnumWindows(_EnumProc(visit), 0)
    names.discard("")
    return names


_sig(user32.GetWindowTextW, ctypes.c_int, [wt.HWND, wt.LPWSTR, ctypes.c_int])
_sig(user32.ShowWindow, wt.BOOL, [wt.HWND, ctypes.c_int])


def window_title(hwnd):
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def find_window(word):
    """A top-level window (not Pointy's) whose title has `word` in it ("WhatsApp" finds "(2) WhatsApp - Google
    Chrome"), or None. A browser only shows its active tab's title, so a tab in the background isn't found."""
    found = []
    pat = re.compile(rf"\b{re.escape(word)}\b", re.I)

    def visit(hwnd, _):
        if user32.IsWindowVisible(hwnd) and window_pid(hwnd) not in OWN_PIDS and pat.search(window_title(hwnd)):
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(_EnumProc(visit), 0)
    return found[0] if found else None


_sig(user32.WindowFromPoint, wt.HWND, [wt.POINT])
_sig(user32.GetAncestor, wt.HWND, [wt.HWND, wt.UINT])


def window_at(x, y):
    """The top-level window under a screen point (Pointy's click-through overlay doesn't count)."""
    hwnd = user32.WindowFromPoint(wt.POINT(int(x), int(y)))
    return user32.GetAncestor(hwnd, 2) if hwnd else None  # GA_ROOT


def bring_to_front(hwnd):
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    user32.SetForegroundWindow(hwnd)


_sig(user32.IsClipboardFormatAvailable, wt.BOOL, [wt.UINT])
_sig(user32.CountClipboardFormats, ctypes.c_int)


def clipboard_holds_other():
    """The clipboard has something that isn't text (an image, files): restoring only text would lose it.
    ponytail: text copied with formatting (HTML, RTF) still comes back as plain text."""
    return user32.CountClipboardFormats() > 0 and not user32.IsClipboardFormatAvailable(CF_UNICODETEXT)
