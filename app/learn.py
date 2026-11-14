"""Show me once: "watch me open my mail". The user does the task while Pointy watches their clicks, typing and key
presses, and saves it as a skill: each step by the name of the control used ("click the button named Compose"),
never by where it was on screen. Asking for it later ("open my mail") replays it without the model (skills.py).
Opening or switching to another app is saved as "open that app", so a routine can span several. What's typed
into a password box is never recorded. Esc (or asking something new) ends the watching."""
import logging
import queue
import re
import time
from pathlib import Path

from pynput import keyboard, mouse

from . import bus, hands, mouth, replies, skills, uia, win32

log = logging.getLogger("pointy")
WANTS = re.compile(r"^(?:watch me|watch and learn|let me show you|i(?:'ll| will| am going to|'m going to) show you|"
                   r"learn how (?:to|i)|learn my|record (?:how (?:to|i)|my))\b[\s,:]*(?:how (?:to|i)\s+)?(?P<name>.*)$", re.I)
LEAD = re.compile(r"^(?:(?:hey |ok |okay )?point\w*[,.!]?\s*|bro[,.!]?\s*|please\s+|now\s+|so\s+)+", re.I)
SHELL = {"explorer.exe", "searchhost.exe", "startmenuexperiencehost.exe", "shellexperiencehost.exe",
         "searchapp.exe", "textinputhost.exe", ""}  # the taskbar, Start and the desktop: how apps get opened
MAX_STEPS = 40
IDLE_FOR = 120.0  # seconds with nothing done before the watching ends by itself
MODS = {keyboard.Key.ctrl: "ctrl", keyboard.Key.ctrl_l: "ctrl", keyboard.Key.ctrl_r: "ctrl", keyboard.Key.alt: "alt",
        keyboard.Key.alt_l: "alt", keyboard.Key.alt_r: "alt", keyboard.Key.alt_gr: "alt", keyboard.Key.cmd: "win",
        keyboard.Key.cmd_l: "win", keyboard.Key.cmd_r: "win", keyboard.Key.shift: "shift",
        keyboard.Key.shift_l: "shift", keyboard.Key.shift_r: "shift"}
KEY_NAME = {v: k for k, v in hands.KEY_NAMES.items() if k not in ("return", "escape", "del", "control", "windows")}


def wants(question):
    """The name of the task the user is about to show ("open my mail" from "watch me open my mail"); "" when they
    didn't say one; None when this isn't a request to watch."""
    m = WANTS.match(LEAD.sub("", question.strip()).strip(" .!?"))
    return None if not m else m.group("name").strip(" .!?")


def listen():
    """The user's clicks and key presses, with what each landed on: (queue, stop function). Keys Pointy sends
    itself are left out."""
    events, held = queue.Queue(), set()

    def click(x, y, button, pressed):
        if pressed:
            events.put(("click", (x, y, "right_click" if button == mouse.Button.right else "click", time.monotonic())))

    def press(key, injected=False, *_):
        if injected:
            return
        if key in MODS:
            held.add(MODS[key])
        else:
            events.put(("key", (key, frozenset(held))))

    def release(key, injected=False, *_):
        held.discard(MODS.get(key))

    ml, kl = mouse.Listener(on_click=click), keyboard.Listener(on_press=press, on_release=release)
    ml.start()
    kl.start()
    return events, lambda: (ml.stop(), kl.stop())


def app_of(hwnd):
    """A name `hands.open_target` can open this window's app by, or None: "chrome" from chrome.exe, "Calculator"
    from the title of a Store app (their process is a shared host)."""
    stem = Path(win32.process_name(hwnd)).stem
    tail = win32.window_title(hwnd).rsplit(" - ", 1)[-1].strip()
    return next((n for n in (stem, tail) if n and hands.find_app(n)), None)


def key_text(key, mods):
    """A key press as "enter" or "ctrl+s"; None for a plain character (that's typing) or a key we can't replay."""
    name = KEY_NAME.get(key)
    if name is None:
        vk = getattr(key, "vk", None)
        if not (mods - {"shift"}) or vk is None or not (48 <= vk <= 57 or 65 <= vk <= 90):
            return None  # with Ctrl held a letter arrives as a control character: its key code says which
        name = chr(vk).lower()
    return "+".join([*sorted(mods - ({"shift"} if len(name) == 1 and not mods - {"shift"} else set())), name])


class Watcher:
    """Turns the user's events into skill steps."""

    def __init__(self, front, on_step=lambda text: None):
        self.steps, self.skipped, self.secret = [], 0, False
        self.typed, self.field, self.hidden = "", None, False  # text being typed, the field it goes in, a password box
        self.app = win32.process_name(front) if front else ""
        self.last_click = (None, 0.0)
        self.on_step = on_step

    def add(self, step):
        self.steps.append(step)
        self.on_step(replies.describe({"action": step["action"], "text": step.get("text", ""),
                                       "label": step.get("name", "")[:40]}))

    def flush(self):
        """What was typed since the last click or key, as one step: into the field that was clicked, or wherever
        the keyboard focus is."""
        if self.typed:
            where = self.field or {}
            if self.field and self.steps and self.steps[-1] is self.field_click:
                self.steps.pop()  # the click on the field and the typing are one "type into it" step
            self.add({"action": "type", "text": self.typed, **where})
        self.typed, self.field, self.hidden = "", None, False

    def moved_to(self, hwnd):
        """The app in front changed (opened from the taskbar or Start, or another window clicked): an "open" step."""
        proc = win32.process_name(hwnd) if hwnd else ""
        if proc in SHELL or proc == self.app or win32.window_pid(hwnd) in win32.OWN_PIDS:
            return
        self.flush()
        self.app = proc
        name = app_of(hwnd)
        if name:
            self.add({"action": "open", "text": name})
        else:
            self.skipped += 1

    def click(self, x, y, action, at, controls=None):
        target = win32.window_at(x, y)
        if target and win32.window_pid(target) in win32.OWN_PIDS:
            return
        self.flush()
        if win32.process_name(target) in SHELL:
            return  # the taskbar or Start: what matters is the app it brings up (moved_to)
        self.moved_to(target)
        found = next(((uia.KINDS[ctype], " ".join(name.split())) for _, name, ctype in
                      (uia.controls_at(x, y) if controls is None else controls) if name.strip() and ctype in uia.KINDS), None)
        if not found:
            self.skipped += 1  # nothing with a name there: it can't be found again
            return
        kind, name = found
        prev, when = self.last_click
        if action == "click" and prev == (kind, name) and at - when < 0.5 and self.steps and self.steps[-1].get("name") == name:
            self.steps[-1]["action"] = "double_click"
            return
        self.last_click = ((kind, name), at)
        self.add({"action": action, "kind": kind, "name": name, "text": ""})
        if kind == "field" and action == "click":
            self.field, self.field_click = {"kind": kind, "name": name}, self.steps[-1]

    def key(self, key, mods, front, is_password=uia.focused_is_password):
        if win32.process_name(front) in SHELL:
            return  # typing in Start's search: part of opening an app
        self.moved_to(front)
        combo = key_text(key, mods)
        if combo is None:
            char = getattr(key, "char", None)
            if not char or mods - {"shift"}:
                return
            if not self.typed:
                self.hidden = is_password()  # asked once per burst of typing, as it starts
            if self.hidden:
                self.secret = True
                return
            self.typed += char
        elif combo == "backspace" and self.typed:
            self.typed = self.typed[:-1]
        elif combo == "space" and (self.typed or not mods):
            self.typed += " "
        elif not self.hidden or combo != "backspace":
            self.flush()
            self.add({"action": "key", "text": combo})


def record(name):
    """Watch the user do `name` until Esc (or a new question), save it, and say what was learned."""
    if not name:
        say = "Tell me what to call it, like: watch me open my mail."
        mouth.speak(say)
        bus.ui.put(("reply", (say, None, None)))
        return
    bus.ui.put(("state", "teaching"))
    intro = f"I'm watching. Show me how to {name}, then press Escape."
    bus.ui.put(("notice", intro))
    mouth.speak(intro)
    done = []
    w = Watcher(win32.user32.GetForegroundWindow(), on_step=lambda text: (done.append(text),
                                                                         bus.ui.put(("notice_quiet", f"{len(done)}. {text}"))))
    events, stop = listen()
    last = time.monotonic()
    try:
        while not bus.cancel.is_set() and time.monotonic() - last < IDLE_FOR and len(w.steps) < MAX_STEPS:
            try:
                kind, data = events.get(timeout=0.3)
            except queue.Empty:
                w.moved_to(win32.user32.GetForegroundWindow())  # an app that just came up
                continue
            last = time.monotonic()
            if kind == "click":
                w.click(*data)
            elif data[0] != keyboard.Key.esc:
                w.key(data[0], set(data[1]), win32.user32.GetForegroundWindow())
    finally:
        stop()
    w.flush()
    if not w.steps:
        ending = "I didn't see anything I can repeat, so I didn't save it."
    else:
        skills.save(name, w.steps, taught=True)
        log.info("learned %r by watching: %d steps, %d skipped", name, len(w.steps), w.skipped)
        ending = f"Got it. Say \"{name}\" and I'll do it for you."
        if w.skipped:
            ending += (f" {w.skipped} click{'s were' if w.skipped != 1 else ' was'} on something without a name,"
                       " so I'll work that part out when I get there.")
        if w.secret:
            ending += " I didn't record what you typed in the password box."
    bus.remember_turn({"role": "user", "content": f"(Showed Pointy how to {name}.)"}, {"role": "assistant", "content": ending})
    mouth.speak(ending)
    bus.ui.put(("act_end", (ending, done)))
