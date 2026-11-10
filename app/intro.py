"""The welcome tour. On the first start (and whenever it's asked for from Settings or the tray) the buddy shows
the user around: it flies to each thing, says what it does, and lets them try asking a real question.
Esc stops it at any point; it can always be replayed."""
import logging
import threading
import time

from . import brain
from . import bus
from . import config
from . import ears
from . import llm
from . import mouth
from . import style
from . import win32
from .config import cfg

log = logging.getLogger("pointy")
EXPLAIN_KEY = config.EXPLAIN_KEY
TRY_FOR = 40.0  # seconds to wait for the user to try asking
_running = {"stop": None}


def start():
    """Run the tour on its own thread, unless it's already running."""
    if _running["stop"] is not None:
        return
    _running["stop"] = threading.Event()
    threading.Thread(target=run, args=(_running["stop"],), daemon=True, name="intro").start()


def stop():
    """Esc: end the tour now."""
    if _running["stop"] is not None:
        _running["stop"].set()


def reachable(timeout=8.0):
    """Whether the model server answers at all, so the tour knows whether to show setting it up first."""
    box = {}
    def check():
        try:
            llm.list_models(brain.settings())
            box["ok"] = True
        except Exception as e:
            log.info("intro: the model server isn't reachable yet: %s", e)
    t = threading.Thread(target=check, daemon=True, name="intro-check")
    t.start()
    t.join(timeout)
    return box.get("ok", False)


def speak(text, stop):
    """Read a step out, until it's done or Esc."""
    mouth.speaker.wait(mouth.speak(text), stop)


def show(stop, text, label, target=None, mark=None, rect=None):
    """One step: the buddy goes there, the bubble says it, and Pointy reads it out. False if Esc stopped it."""
    if stop.is_set():
        return False
    bus.ui.put(("intro", {"text": text, "label": label, "target": target, "mark": mark, "rect": rect}))
    speak(text, stop)
    time.sleep(0.5)
    return not stop.is_set()


def wait_for_question(stop, timeout=TRY_FOR):
    """The "your turn" step: True once the user has asked something and heard the answer; False if they didn't
    try within `timeout`; None if Esc stopped the tour."""
    t0 = time.monotonic()
    while not ears.mic.recording.is_set() and not bus.working.is_set():
        if stop.is_set():
            return None
        if time.monotonic() - t0 > timeout:
            return False
        time.sleep(0.1)
    t0 = time.monotonic()
    time.sleep(1.0)
    while ears.mic.recording.is_set() or bus.working.is_set() or mouth.speaker.busy:  # until they've had the answer
        if time.monotonic() - t0 > 240:
            break
        time.sleep(0.2)
    time.sleep(1.5)  # a moment to take it in before the tour carries on
    return None if stop.is_set() else True


def run(stop, check=reachable, ask=wait_for_question):
    sw, sh = win32.user32.GetSystemMetrics(0), win32.user32.GetSystemMetrics(1)
    d = style.DPI
    centre = (sw / 2, sh * 0.42)
    pill = (sw / 2 - 160 * d, 6 * d, sw / 2 + 160 * d, 50 * d)
    example = (sw / 2 - 150 * d, sh * 0.48, sw / 2 + 150 * d, sh * 0.48 + 70 * d)
    ask_key, dictate_key = cfg["hotkey"], cfg["dictate_hotkey"]
    log.info("intro: starting the welcome tour")
    try:
        ok = check()
        # Each step: (text, where), where = {"target": point} or {"mark", "rect"} or {}; "try" and "setup" are special.
        steps = [
            ("Up here is my home. Click it any time to chat with me, see what I remember, or change my settings.",
             {"mark": "circle", "rect": pill}),
        ]
        if ok and ears.mic.ok and cfg["speech"]:
            steps.append(("try", {}))
        elif ok:
            steps.append(((("I can't find a microphone, but you" if cfg["speech"] else "You")
                           + f" can type to me: press {EXPLAIN_KEY} with nothing selected, and a box opens to type "
                           "your question."), {}))
        steps += [
            ("While you hold the keys, circle anything with your mouse, and I'll answer about just that bit.",
             {"mark": "circle", "rect": example}),
            (f"Select any text and press {EXPLAIN_KEY} to explain, summarise, translate or rewrite it, "
             "or press it with nothing selected to type a question. "
             f"And hold {dictate_key} to type anywhere with your voice.", {}),
            ("Ask me how to do something and I'll show you one step at a time, while you do it. "
             "Press Esc whenever you want me to stop." + (" Have fun!" if ok else ""), {}),
        ]
        if not ok:  # last, so Settings can stay open while they fill it in
            steps.append(("setup", {}))
        n = len(steps)
        went = show(stop, "Hi, I'm Pointy! I sit next to your mouse and help with anything on your screen. "
                          "Let me show you around. It takes a minute.", "Welcome to Pointy", target=centre)
        for i, (text, where) in enumerate(steps, 1):
            if not went:
                log.info("intro: stopped by the user")
                break
            label = f"{i} of {n}"
            if text == "try":
                went = show(stop, f"Now you try. Hold {ask_key}, ask me something like \"what's on my screen?\", "
                                  "then let go.", label + ": your turn")
                tried = ask(stop) if went else None
                went = tried is not None and show(stop, "Nice! That's all it takes." if tried else
                                                  "No rush. Whenever you want, just hold the keys and ask.", label)
            elif text == "setup":
                bus.ui.put(("intro_tab", "settings"))
                went = show(stop, "Last thing: I need a brain, the AI model that looks at your screen. I've opened "
                                  "Settings for you. Turn on Fast mode and paste a key, or point me at your own "
                                  "model, then press Save.", label + ": set me up")
            else:
                went = show(stop, text, label, **where)
    except Exception:
        log.exception("intro failed")
    finally:
        bus.ui.put(("intro_end", None))
        _running["stop"] = None
        if not cfg["intro_done"]:  # seen (or skipped): don't show it on every start
            cfg["intro_done"] = True
            try:
                config.save_config()
            except OSError:
                log.exception("couldn't save settings")
