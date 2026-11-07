"""Every direct Windows API call in one place: DPI, layered windows, clipboard, processes, cursor,
fullscreen detection and the single-instance lock."""
import ctypes
import ctypes.wintypes as wt
import os
import time
from pathlib import Path

ctypes.windll.shcore.SetProcessDpiAwareness(2)  # every window and screenshot in physical pixels

user32, gdi32, kernel32 = ctypes.windll.user32, ctypes.windll.gdi32, ctypes.windll.kernel32
CF_UNICODETEXT = 13


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
                ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]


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


# windows and the layered overlay
_sig(user32.GetForegroundWindow, wt.HWND)
_sig(user32.GetParent, wt.HWND, [wt.HWND])
_sig(user32.SetForegroundWindow, None, [wt.HWND])
_sig(user32.IsWindow, None, [wt.HWND])
_sig(user32.GetWindowThreadProcessId, None, [wt.HWND, ctypes.POINTER(wt.DWORD)])
_sig(user32.GetClassNameW, None, [wt.HWND, wt.LPWSTR, ctypes.c_int])
_sig(user32.GetWindowRect, None, [wt.HWND, ctypes.POINTER(_RECT)])
_sig(user32.MonitorFromWindow, wt.HANDLE, [wt.HWND, wt.DWORD])
_sig(user32.GetMonitorInfoW, None, [wt.HANDLE, ctypes.POINTER(_MONITORINFO)])
_sig(user32.GetDC, wt.HDC, [wt.HWND])
_sig(user32.UpdateLayeredWindow, None, [wt.HWND, wt.HDC, ctypes.POINTER(wt.POINT), ctypes.POINTER(wt.SIZE), wt.HDC,
                                        ctypes.POINTER(wt.POINT), wt.COLORREF, ctypes.POINTER(BLENDFUNCTION), wt.DWORD])
_sig(gdi32.CreateCompatibleDC, wt.HDC, [wt.HDC])
_sig(gdi32.CreateDIBSection, wt.HBITMAP, [wt.HDC, ctypes.c_void_p, wt.UINT, ctypes.POINTER(ctypes.c_void_p),
                                          wt.HANDLE, wt.DWORD])
_sig(gdi32.SelectObject, wt.HGDIOBJ, [wt.HDC, wt.HGDIOBJ])
_sig(gdi32.DeleteObject, None, [wt.HGDIOBJ])
# clipboard
_sig(user32.OpenClipboard, None, [wt.HWND])
_sig(user32.GetClipboardData, wt.HANDLE, [wt.UINT])
_sig(user32.SetClipboardData, wt.HANDLE, [wt.UINT, wt.HANDLE])
_sig(kernel32.GlobalLock, ctypes.c_void_p, [wt.HGLOBAL])
_sig(kernel32.GlobalUnlock, None, [wt.HGLOBAL])
_sig(kernel32.GlobalAlloc, wt.HGLOBAL, [wt.UINT, ctypes.c_size_t])
# processes and the single-instance lock
_sig(kernel32.OpenProcess, wt.HANDLE)
_sig(kernel32.QueryFullProcessImageNameW, None, [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)])
_sig(kernel32.CreateMutexW, wt.HANDLE)
_sig(kernel32.CreateEventW, wt.HANDLE)
_sig(kernel32.OpenEventW, wt.HANDLE)
_sig(kernel32.WaitForSingleObject, None, [wt.HANDLE, wt.DWORD])
_sig(kernel32.SetEvent, None, [wt.HANDLE])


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
    if not h or window_pid(h) == os.getpid():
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


# ---------- one Pointy at a time ----------
_instance = {}


def claim_single_instance():
    """True if this is the only Pointy. Otherwise wake the running one (it opens its notch) and return False."""
    mutex = kernel32.CreateMutexW(None, False, "Local\\PointyApp.single")
    if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS (read right away, before anything resets it)
        ev = kernel32.OpenEventW(0x0002, False, "Local\\PointyApp.open")  # EVENT_MODIFY_STATE
        if ev:
            kernel32.SetEvent(ev)
        return False
    _instance["mutex"] = mutex  # held for the life of the process
    _instance["open"] = kernel32.CreateEventW(None, False, False, "Local\\PointyApp.open")
    return True


def open_requested():
    ev = _instance.get("open")
    return bool(ev) and kernel32.WaitForSingleObject(ev, 0) == 0  # WAIT_OBJECT_0; auto-resets
