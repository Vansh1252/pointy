"""Global keyboard handling: push-to-talk, dictation, Esc, and Enter/Esc approval of actions."""
import logging
import threading
import time

from pynput import keyboard

from . import brain
from . import bus
from . import config
from . import ears
from . import mouth
from . import screen
from .config import cfg

log = logging.getLogger("pointy")


def guarded(fn):
    """pynput stops its listener for good if a callback raises; log instead."""
    def wrapper(*a):
        try:
            fn(*a)
        except Exception:
            log.exception("keyboard handler failed")
    return wrapper
held = set()  # keys currently down, as pynput reports them
stroke = []   # mouse path while asking, for circle-to-ask (appended by the UI thread)
MODES = {"ask": "hotkey", "dictate": "dictate_hotkey"}  # recording mode -> its setting
LISTEN_STATE = {"ask": "listening", "dictate": "dictating"}


def combo_held(setting):
    return all(held & group for group in config.HOTKEYS[cfg[setting]])


def in_combo(key, setting):
    return any(key in group for group in config.HOTKEYS[cfg[setting]])


@guarded
def on_press(key, injected=False, *_):  # pynput 1.8 passes an "injected" flag
    if injected:  # keys Pointy itself sends (Ctrl+V when dictating) aren't the user's
        return
    held.add(key)
    if key == keyboard.Key.esc:
        bus.ui.put(("escape", None))
    if ears.mic.recording.is_set():
        if not in_combo(key, MODES[ears.mic.mode]):  # e.g. Ctrl+Shift+T: they're using a shortcut, not talking
            ears.mic.stop()
            bus.ui.put(("state", bus.rest_state()))
        return
    if bus.paused.is_set():
        return
    for mode, setting in MODES.items():
        if combo_held(setting):
            bus.cancel.set()     # stop presenting the previous answer
            mouth.stop_speaking()  # otherwise the mic hears Pointy's own voice
            if not ears.mic.ok:
                bus.ui.put(("notice", ears.NO_MIC))
                return
            stroke.clear()
            ears.mic.start(mode)
            bus.ui.put(("state", LISTEN_STATE[mode]))
            threading.Thread(target=ears.live_preview, args=(lambda text: bus.ui.put(("hearing", text)),),
                             daemon=True, name="live-preview").start()
            if mode == "ask":
                brain.prewarm()  # the model gets ready while they're still speaking
            return


@guarded
def on_release(key, injected=False, *_):
    if injected:
        return
    held.discard(key)
    if ears.mic.recording.is_set() and in_combo(key, MODES[ears.mic.mode]) and not combo_held(MODES[ears.mic.mode]):
        mode, audio = ears.mic.mode, ears.mic.stop()
        if audio and time.monotonic() - ears.mic.started >= config.MIN_TALK:
            if mode == "ask":
                region = screen.circled_region(list(stroke))
                bus.ui.put(("stroke", region))
                bus.jobs.put(("voice", {"audio": audio, "region": region}))
            else:
                bus.jobs.put(("dictate", audio))
        else:
            bus.ui.put(("state", bus.rest_state()))


def key_filter(listener, msg, data):
    """While an action waits for approval, Enter and Esc belong to Pointy and don't reach the app."""
    if bus.awaiting.is_set() and data.vkCode in (0x0D, 0x1B):  # VK_RETURN, VK_ESCAPE
        if msg in (0x100, 0x104):  # WM_KEYDOWN, WM_SYSKEYDOWN
            if data.vkCode == 0x0D:
                bus.approved.set()
            else:
                bus.cancel.set()
                bus.ui.put(("escape", None))
        listener.suppress_event()
    return True
