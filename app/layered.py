"""A click-through, always-on-top window whose pixels come from an RGBA image."""
import ctypes
import ctypes.wintypes as wt
import tkinter as tk

import numpy as np

from . import win32


class LayeredWindow:
    """A click-through, always-on-top window whose pixels come from an RGBA image."""

    def __init__(self, root):
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.geometry("1x1+-100+-100")
        self.win.update()
        self.hwnd = win32.user32.GetParent(self.win.winfo_id())
        ex = 0x80000 | 0x20 | 0x80 | 0x8000000  # LAYERED|TRANSPARENT|TOOLWINDOW|NOACTIVATE
        win32.user32.SetWindowLongW(self.hwnd, -20, win32.user32.GetWindowLongW(self.hwnd, -20) | ex)
        # leave the buddy, bubbles and ink out of screenshots, so the model only sees the user's screen
        win32.user32.SetWindowDisplayAffinity(self.hwnd, 0x11)  # WDA_EXCLUDEFROMCAPTURE (Windows 10 2004+)
        self.screen_dc = win32.user32.GetDC(None)
        self.mem_dc = win32.gdi32.CreateCompatibleDC(self.screen_dc)
        self.size, self.bits = None, ctypes.c_void_p()
        self.blend = win32.BLENDFUNCTION(0, 0, 255, 1)  # AC_SRC_OVER, per-pixel alpha

    def _ensure(self, w, h):
        if self.size == (w, h):
            return
        bmi = win32.BITMAPINFOHEADER(ctypes.sizeof(win32.BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        bmp = win32.gdi32.CreateDIBSection(self.mem_dc, ctypes.byref(bmi), 0, ctypes.byref(self.bits), None, 0)
        old = win32.gdi32.SelectObject(self.mem_dc, bmp)
        if self.size:
            win32.gdi32.DeleteObject(old)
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
        win32.user32.UpdateLayeredWindow(self.hwnd, self.screen_dc, ctypes.byref(wt.POINT(round(x), round(y))),
                                   ctypes.byref(wt.SIZE(w, h)), self.mem_dc, ctypes.byref(wt.POINT(0, 0)),
                                   0, ctypes.byref(self.blend), 2)
