"""Doing things on the PC: clicks, typing, key presses, scrolling, opening sites and apps, and pasting dictation."""
import os
import re
import subprocess
import threading
import time
import urllib.parse
import webbrowser

from pynput import keyboard

from . import win32
KEY_NAMES = {"enter": keyboard.Key.enter, "return": keyboard.Key.enter, "tab": keyboard.Key.tab, "esc": keyboard.Key.esc, "escape": keyboard.Key.esc,
             "backspace": keyboard.Key.backspace, "delete": keyboard.Key.delete, "del": keyboard.Key.delete, "space": keyboard.Key.space,
             "up": keyboard.Key.up, "down": keyboard.Key.down, "left": keyboard.Key.left, "right": keyboard.Key.right, "home": keyboard.Key.home, "end": keyboard.Key.end,
             "pageup": keyboard.Key.page_up, "pagedown": keyboard.Key.page_down, "ctrl": keyboard.Key.ctrl, "control": keyboard.Key.ctrl,
             "shift": keyboard.Key.shift, "alt": keyboard.Key.alt, "win": keyboard.Key.cmd, "windows": keyboard.Key.cmd,
             "playpause": keyboard.Key.media_play_pause, "nexttrack": keyboard.Key.media_next,
             "prevtrack": keyboard.Key.media_previous,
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
        from . import uia
        if uia.focused_is_password():  # enforced here, not just asked of the model
            raise RuntimeError("That's a password box, so I won't type in it. Please type it yourself.")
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
    elif a == "open":
        open_target(act["text"])
    elif a == "play":
        return play(act["text"])
    elif a == "setting":  # only ever from direct.py: the model has no such action
        from . import settings
        return settings.apply(act["text"])
    elif a == "file":
        from . import files
        files.apply(act["text"])
    elif a == "window":
        from . import desk
        return desk.apply(act["text"])
    elif a == "paste":  # something from the clipboard history
        from . import uia
        if uia.focused_is_password():
            raise RuntimeError("That's a password box, so I won't paste in it. Please type it yourself.")
        type_text(act["text"])


def play(what):
    """Play a song or video: open its top YouTube result, which starts playing, instead of a results page.
    Returns the video's title, or None when only the results page could be opened."""
    from . import web
    found = web.first_video(what)
    webbrowser.open(found[0] if found else "https://www.youtube.com/results?" + urllib.parse.urlencode({"search_query": what}))
    return found and found[1]


SITE = re.compile(r"^(https?://)?[\w-]+(\.[\w-]+)+(/\S*)?$", re.I)  # "youtube.com", "https://x.org/a"
_apps = {}  # Start-menu app name -> its AppID, read once


def start_apps():
    """Every app in the Start menu, including built-in ones like Calculator, as {name: AppID}."""
    if not _apps:
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "Get-StartApps | ForEach-Object { $_.Name + [char]9 + $_.AppID }"],
                             capture_output=True, text=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW).stdout
        _apps.update(ln.split("\t", 1) for ln in out.splitlines() if ln.count("\t") == 1)
    return _apps


# Never opened by name: anything that runs commands or changes the system. The user can still open them.
BLOCKED_APPS = re.compile(r"uninstall|powershell|command prompt|\bcmd\b|terminal|registry|regedit|console|"
                          r"\bbash\b|\bwsl\b|ubuntu|debian|script host|group policy|services|task scheduler", re.I)


def find_app(name, apps=None):
    """The AppID of the Start-menu app best matching a name ("calculator" -> Calculator), or None.
    Only apps the Start menu already lists, so the model can never run an arbitrary program or command."""
    apps = start_apps() if apps is None else apps
    want = name.casefold().removesuffix(".exe").strip()
    found = [n for n in apps if want in n.casefold() and not BLOCKED_APPS.search(n)]
    best = min(found, key=lambda n: (n.casefold() != want, not n.casefold().startswith(want), len(n)), default=None)
    return apps[best] if best else None


def open_target(text):
    """Open a website or an app in one step: a web address goes to the browser, an app name to its Start-menu
    shortcut, and anything else ("YouTube") to the top web result for it."""
    text = text.strip()
    if not text:
        raise RuntimeError("I wasn't told what to open.")
    url = text.replace(" ", "+")  # "google.com/search?q=best laptops": spaces in a search address
    if SITE.match(url):
        webbrowser.open(url if url.lower().startswith(("http://", "https://")) else "https://" + url)
        return
    app = find_app(text)
    if app:
        os.startfile("shell:AppsFolder\\" + app)
        return
    webbrowser.open("https://duckduckgo.com/?q=" + urllib.parse.quote("! " + text))  # "!" jumps to the top result
_typer = None


def type_text(text):
    """Paste text into the focused app via the clipboard, then put the user's clipboard back.
    Pasting works in nearly every app and handles any language; typing key by key doesn't."""
    global _typer
    _typer = _typer or keyboard.Controller()
    if win32.clipboard_holds_other():  # an image or files: pasting would lose them, so type it key by key
        _typer.type(text)
        return
    with _clip["lock"]:
        if _clip["pending"]:  # dictated again before the last restore: the user's clipboard is the one saved then
            old = _clip["old"]
        else:
            old = win32.clipboard_text()  # None when empty: nothing to restore
        win32.set_clipboard_text(text)
        with _typer.pressed(keyboard.Key.ctrl):
            _typer.press("v")
            _typer.release("v")
        # give the app a moment to read the clipboard before restoring it; only the newest paste restores
        _clip.update(old=old, pending=True, gen=_clip["gen"] + 1)
        threading.Timer(0.7, _restore_clipboard, (_clip["gen"],)).start()


_clip = {"lock": threading.Lock(), "old": None, "pending": False, "gen": 0}


def _restore_clipboard(gen):
    with _clip["lock"]:
        if gen != _clip["gen"]:  # another paste came after this one: its own timer restores
            return
        if _clip["old"] is not None:
            win32.set_clipboard_text(_clip["old"])
        _clip.update(old=None, pending=False)
