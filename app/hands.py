"""Doing things on the PC: clicks, typing, key presses, scrolling, and pasting dictation."""
import time
import tkinter as tk

from pynput import keyboard
KEY_NAMES = {"enter": keyboard.Key.enter, "return": keyboard.Key.enter, "tab": keyboard.Key.tab, "esc": keyboard.Key.esc, "escape": keyboard.Key.esc,
             "backspace": keyboard.Key.backspace, "delete": keyboard.Key.delete, "del": keyboard.Key.delete, "space": keyboard.Key.space,
             "up": keyboard.Key.up, "down": keyboard.Key.down, "left": keyboard.Key.left, "right": keyboard.Key.right, "home": keyboard.Key.home, "end": keyboard.Key.end,
             "pageup": keyboard.Key.page_up, "pagedown": keyboard.Key.page_down, "ctrl": keyboard.Key.ctrl, "control": keyboard.Key.ctrl,
             "shift": keyboard.Key.shift, "alt": keyboard.Key.alt, "win": keyboard.Key.cmd, "windows": keyboard.Key.cmd,
             **{f"f{i}": getattr(keyboard.Key, f"f{i}") for i in range(1, 13)}}


def parse_keys(text):
    """"ctrl+s" -> [Key.ctrl, KeyCode('s')]; None if any part isn't a key we know."""
    parts = [p for p in text.lower().replace(" ", "").split("+") if p]
    keys = [KEY_NAMES.get(p) or (keyboard.KeyCode.from_char(p) if len(p) == 1 else None) for p in parts]
    return keys if keys and all(keys) else None


def perform(act, rect):
    from pynput import mouse
    m, kb, a = mouse.Controller(), keyboard.Controller(), act["action"]
    if rect:
        m.position = (round((rect[0] + rect[2]) / 2), round((rect[1] + rect[3]) / 2))
        time.sleep(0.08)
    if a == "click":
        m.click(mouse.Button.left)
    elif a == "double_click":
        m.click(mouse.Button.left, 2)
    elif a == "right_click":
        m.click(mouse.Button.right)
    elif a == "type":
        if rect:
            m.click(mouse.Button.left)
            time.sleep(0.15)
        kb.type(act["text"])
    elif a == "key":
        keys = parse_keys(act["text"])
        if not keys:
            raise RuntimeError(f"I don't know how to press {act['text']!r}.")
        for k in keys[:-1]:
            kb.press(k)
        kb.press(keys[-1])
        kb.release(keys[-1])
        for k in reversed(keys[:-1]):
            kb.release(k)
    elif a in ("scroll_down", "scroll_up"):
        m.scroll(0, -5 if a == "scroll_down" else 5)
_typer = None


def type_text(root, text):
    """Paste text into the focused app via the clipboard, then put the user's clipboard back.
    Pasting works in nearly every app and handles any language; typing key by key doesn't."""
    global _typer
    _typer = _typer or keyboard.Controller()
    try:
        old = root.clipboard_get()
    except tk.TclError:  # empty, or not text (an image): nothing we can restore
        old = None
    root.clipboard_clear()
    root.clipboard_append(text)
    root.update()
    with _typer.pressed(keyboard.Key.ctrl):
        _typer.press("v")
        _typer.release("v")
    if old is not None:  # give the app a moment to read the clipboard before restoring it
        root.after(700, lambda: (root.clipboard_clear(), root.clipboard_append(old)))
