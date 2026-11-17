"""Media keys, windows and browser tabs by name, without the model: "pause", "next song", "minimise everything",
"put Chrome on the left and VS Code on the right", "switch to WhatsApp", "close this window", "new tab".
Media and tab commands are key presses ("key" actions); windows are moved through Windows itself ("window")."""
import ctypes
import ctypes.wintypes as wt
import re
from pathlib import Path

from . import win32

MEDIA = [(r"pause|pause (?:it|this|the (?:music|song|video|track))|resume|resume (?:it|the (?:music|song|video))|"
          r"play|unpause|continue playing|stop the (?:music|song|video)|play (?:the )?(?:music|song|video) again", "playpause", ""),
         (r"(?:play the )?next (?:song|track|video)|skip(?: this)?(?: (?:song|track|video))?|skip it", "nexttrack", ""),
         (r"(?:play the )?(?:previous|last) (?:song|track|video)|go back a (?:song|track)", "prevtrack", "")]
TABS = [(r"(?:open )?(?:a )?new tab", "ctrl+t"), (r"close (?:this |the |that )?tab", "ctrl+w"),
        (r"(?:re-?open|bring back|restore) (?:the |my )?(?:last |closed |last closed )?tab", "ctrl+shift+t"),
        (r"(?:go to (?:the )?)?next tab", "ctrl+tab"), (r"(?:go to (?:the )?)?previous tab", "ctrl+shift+tab"),
        (r"(?:minimi[sz]e (?:everything|all(?: windows)?|all the windows)|show (?:me )?(?:the )?desktop)", "win+d")]
THIS = r"(?:this|it|the|this window|the window|that window|the current window)"
SIDE = r"(?:on|to) the (left|right)(?: side)?(?: of the screen)?"
WINDOW = [
    (rf"^(?:put|move|snap) (?P<a>.+?) {SIDE} and (?P<b>.+?) {SIDE}$", "split"),
    (rf"^(?:put|show|open) (?P<a>.+?) and (?P<b>.+?) side by side$", "split"),
    (rf"^(?:put|move|snap) (?P<a>.+?) {SIDE}$", "side"),
    (rf"^(?P<how>minimi[sz]e|maximi[sz]e|restore) (?P<a>.+?)$", "show"),
    (rf"^make (?P<a>.+?) (?:full ?screen|bigger|full size)$", "max"),
    (r"^(?:switch|go back|change) to (?P<a>.+?)(?: window)?$", "front"),
    (r"^(?:force (?:close|quit)|kill|end task(?: on| for)?) (?P<a>.+?)(?: window| app)?$", "kill"),
    (r"^close (?P<a>.+?)(?: window| app)?$", "close"),
]
FROZEN = re.compile(r"^(?:close|kill|force (?:close|quit)|end|fix|unfreeze) (?:the |this |that )?(?:frozen|hung|stuck|"
                    r"not responding|unresponsive) (?:app|window|program)$|^(?:my |the )?(?:app|window|pc|computer) is "
                    r"(?:frozen|stuck|not responding|hanging)$", re.I)
NEVER_KILL = {"explorer", "dwm", "csrss", "winlogon", "lsass", "services", "svchost", "smss", "wininit",
              "searchhost", "startmenuexperiencehost", "shellexperiencehost", "textinputhost"}  # Windows itself
# Window names people say -> the program's name, when its titles don't say it.
ALIAS = {"vs code": "code", "vscode": "code", "visual studio code": "code", "file explorer": "explorer",
         "explorer": "explorer", "word": "winword", "excel": "excel", "powerpoint": "powerpnt", "edge": "msedge",
         "terminal": "windowsterminal", "teams": "ms-teams", "outlook": "outlook", "notepad": "notepad"}
SW_MINIMIZE, SW_MAXIMIZE, SW_RESTORE = 6, 3, 9


def windows():
    """The windows a user would call open, front first: [(hwnd, title, program)]. Pointy's own are left out."""
    found = []

    def visit(hwnd, _):
        title = win32.window_title(hwnd)
        if (title and win32.user32.IsWindowVisible(hwnd) and not win32._cloaked(hwnd)
                and win32.window_pid(hwnd) not in win32.OWN_PIDS and not win32.user32.GetWindow(hwnd, 4)):  # no owner
            found.append((hwnd, title, Path(win32.process_name(hwnd)).stem.lower()))
        return True

    win32.user32.EnumWindows(win32._EnumProc(visit), 0)
    return [w for w in found if w[2] != "textinputhost" and w[1] not in ("Program Manager", "Task Switching")]


def find(name, among=None):
    """The window a name means: "this" or "it" is the one in front; else by program or title. None if none."""
    among = windows() if among is None else among
    name = re.sub(r"^(?:the|my) ", "", name.lower().strip())
    if re.fullmatch(THIS, name) or name in ("this", "it", "window"):
        return among[0][0] if among else None
    name = re.sub(r" (?:window|app)$", "", name)
    program = ALIAS.get(name, name.replace(" ", ""))
    for hwnd, title, prog in among:
        if prog == program or re.search(rf"\b{re.escape(name)}\b", title, re.I):
            return hwnd
    return None


def label(hwnd):
    title = win32.window_title(hwnd)
    return title.rsplit(" - ", 1)[-1].strip() or title


def frozen(among=None):
    """The windows that aren't responding (Windows' own "Not responding"), front first."""
    return [w[0] for w in (windows() if among is None else among) if win32.user32.IsHungAppWindow(wt.HWND(w[0]))]


def parse(q):
    """("key", keys, say) for a media or tab key; ("window", command, say) for a window; None otherwise."""
    q = " ".join(q.lower().split()).strip(" .!?")
    if FROZEN.match(q):
        hung = frozen()
        return ("window", f"kill {int(hung[0])}", "") if hung else None
    for pat, key, say in MEDIA:
        if re.fullmatch(pat, q):
            return "key", key, say
    for pat, keys in TABS:
        if re.fullmatch(pat, q):
            return "key", keys, ""
    for pat, kind in WINDOW:
        m = re.match(pat, q)
        if not m:
            continue
        among = windows()
        a = find(m.group("a"), among)
        if not a:
            return None  # "close the door", "switch to dark mode": not a window that's open
        if kind == "split":
            b = find(m.group("b"), among)
            if not b or b == a:
                return None
            left, right = (a, b) if m.groups()[1] != "right" else (b, a)
            return "window", f"split {int(left)} {int(right)}", ""
        if kind == "side":
            return "window", f"{m.group(2)} {int(a)}", ""
        if kind == "kill" and Path(win32.process_name(a)).stem.lower() in NEVER_KILL:
            return None  # "end task explorer" takes the taskbar with it: leave Windows' own programs alone
        if kind == "show":
            return "window", f"{ {'mi': 'min', 'ma': 'max', 're': 'restore'}[m.group('how')[:2]]} {int(a)}", ""
        return "window", f"{kind} {int(a)}", ""
    return None


def describe(cmd):
    kind, *ids = cmd.split()
    names = [label(int(i)) for i in ids]
    return {"split": f"Put {names[0]} on the left and {names[-1]} on the right", "left": f"Put {names[0]} on the left",
            "right": f"Put {names[0]} on the right", "min": f"Minimise {names[0]}", "max": f"Maximise {names[0]}",
            "restore": f"Restore {names[0]}", "front": f"Switch to {names[0]}", "close": f"Close {names[0]}",
            "kill": f"Force close {names[0]} (anything unsaved in it is lost)"}[kind]


def place(hwnd, side):
    """Fill the left or right half of the window's screen (its work area, so not under the taskbar)."""
    info = win32._MONITORINFO()
    info.cbSize = ctypes.sizeof(info)
    win32.user32.GetMonitorInfoW(win32.user32.MonitorFromWindow(hwnd, 2), ctypes.byref(info))
    work = info.rcWork
    w, h = (work.right - work.left) // 2, work.bottom - work.top
    x = work.left if side == "left" else work.left + w
    win32.user32.ShowWindow(hwnd, SW_RESTORE)
    # Windows 10 and 11 windows have an invisible border: measure it, so the visible edges meet in the middle
    outer, frame = win32._RECT(), win32._RECT()
    win32.user32.GetWindowRect(hwnd, ctypes.byref(outer))
    if ctypes.windll.dwmapi.DwmGetWindowAttribute(wt.HWND(hwnd), 9, ctypes.byref(frame), ctypes.sizeof(frame)):
        frame = outer
    dl, dt, dr, db = frame.left - outer.left, frame.top - outer.top, outer.right - frame.right, outer.bottom - frame.bottom
    win32.user32.SetWindowPos(wt.HWND(hwnd), None, x - dl, work.top - dt, w + dl + dr, h + dt + db, 0x0014)


def apply(cmd):
    """Do a window command from `parse`; returns what to say, or "" for "Done."."""
    kind, *ids = cmd.split()
    hwnds = [int(i) for i in ids]
    if not all(win32.user32.IsWindow(wt.HWND(h)) for h in hwnds):
        raise RuntimeError("That window has closed.")
    if kind == "split":
        place(hwnds[0], "left")
        place(hwnds[1], "right")
        return f"{label(hwnds[0])} on the left, {label(hwnds[1])} on the right."
    if kind in ("left", "right"):
        place(hwnds[0], kind)
        win32.bring_to_front(hwnds[0])
        return f"{label(hwnds[0])} is on the {kind}."
    elif kind in ("min", "max", "restore"):
        win32.user32.ShowWindow(hwnds[0], {"min": SW_MINIMIZE, "max": SW_MAXIMIZE, "restore": SW_RESTORE}[kind])
    elif kind == "front":
        win32.bring_to_front(hwnds[0])
    elif kind == "close":
        win32.user32.PostMessageW(wt.HWND(hwnds[0]), 0x0010, 0, 0)  # WM_CLOSE: the app can still ask to save
    elif kind == "kill":  # the whole program, as Task Manager's End task does
        pid, name = win32.window_pid(hwnds[0]), label(hwnds[0])
        h = ctypes.windll.kernel32.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
        if not h or not ctypes.windll.kernel32.TerminateProcess(h, 1):
            raise RuntimeError(f"Windows didn't let me close {name}.")
        ctypes.windll.kernel32.CloseHandle(h)
        return f"Closed {name}."
    return ""
