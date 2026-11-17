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
from . import win32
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
hands_free = [False]  # the current recording was started by "Hey Pointy", not by holding keys
quiet = [False]       # ...and by a follow-up: if it turns out to be noise, drop it without a word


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
        # Esc always stops a recording, even one "Hey Pointy" started; other keys only stop a held-key one
        if key == keyboard.Key.esc or (not hands_free[0] and not in_combo(key, MODES[ears.mic.mode])):  # e.g. Ctrl+Shift+T: they're using a shortcut, not talking
            ears.mic.stop()
            bus.ui.put(("state", bus.rest_state()))
        return
    if bus.paused.is_set():
        return
    if not (cfg["speech"] and cfg["setup_done"]):  # voice is off: the keys stay the apps' own (Ctrl+Shift+T...)
        if not speech_hint[0] and any(combo_held(s) for s in MODES.values()):
            speech_hint[0] = True  # say once how to turn it on, then stay quiet; never stop an answer for it
            bus.ui.put(("notice", SPEECH_OFF))
        return
    for mode, setting in MODES.items():
        if combo_held(setting):
            start_listening(mode)
            return


speech_hint = [False]  # the "talking is off" notice was shown this session
SPEECH_OFF = ("Talking to me is off. Turn on \"Talk to Pointy\" in Settings (a one-time download of about 540 MB), "
              "or press Ctrl + Shift + Space to type a question.")


def start_listening(mode, heard=(), follow_up=False):
    """Start recording a question (or dictation). `heard`: audio already captured, e.g. "Hey Pointy, ...".
    Returns False if there's no microphone."""
    bus.cancel.set()     # stop presenting the previous answer
    mouth.stop_speaking()  # otherwise the mic hears Pointy's own voice
    if not (cfg["speech"] and cfg["setup_done"]):  # the speech models are only downloaded with permission
        bus.ui.put(("notice", SPEECH_OFF))
        return False
    if not ears.mic.ok:
        bus.ui.put(("notice", ears.NO_MIC))
        return False
    stroke.clear()
    bus.follow_up.update(armed=False, until=0.0)
    quiet[0] = follow_up
    ears.mic.start(mode)
    ears.mic.chunks[:0] = list(heard)  # "Hey Pointy, ..." goes first, before anything recorded since
    hands_free[0] = bool(heard)  # started by voice: typing meanwhile doesn't cancel it
    bus.ui.put(("state", LISTEN_STATE[mode]))
    threading.Thread(target=ears.live_preview, args=(lambda text: bus.ui.put(("hearing", text)),),
                     daemon=True, name="live-preview").start()
    if mode == "ask":
        brain.prewarm()  # the model gets ready while they're still speaking
    return True


def finish_listening():
    """Stop recording and send what was said to the worker (a too-short tap is dropped)."""
    mode, audio = ears.mic.mode, ears.mic.stop()
    if audio and time.monotonic() - ears.mic.started >= config.MIN_TALK:
        if mode == "ask":
            region = screen.circled_region(list(stroke))
            bus.ui.put(("stroke", region))
            bus.jobs.put(("voice", {"audio": audio, "region": region, "quiet": quiet[0]}))
        else:
            bus.jobs.put(("dictate", audio))
    else:
        bus.ui.put(("state", bus.rest_state()))


@guarded
def on_release(key, injected=False, *_):
    if injected:
        return
    held.discard(key)
    mods = {keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r, keyboard.Key.shift, keyboard.Key.shift_l,
            keyboard.Key.shift_r}
    if explain_pending[0] and not held & mods:  # Ctrl and Shift are up: now copying is safe
        explain_pending[0] = False
        bus.cancel.set()
        mouth.stop_speaking()
        bus.jobs.put(("explain", None))
        return
    if ears.mic.recording.is_set() and in_combo(key, MODES[ears.mic.mode]) and not combo_held(MODES[ears.mic.mode]):
        finish_listening()


WAKE_SILENCE, WAKE_MAX = 1.3, 15.0  # after "Hey Pointy": stop at this much quiet, or after this long
LISTEN_AFTER_ANSWER = 6.0  # after an answer: how long Pointy keeps listening for a follow-up


def wake_word():
    """Listen for "Hey Pointy" while the setting is on, and for a follow-up right after an answer; then record
    until the user stops talking. Runs on its own thread for the whole session; cheap while there's no speech.
    An error in one round is logged and the next round carries on, so the feature never silently dies."""
    while True:
        time.sleep(0.2)
        try:
            _wake_round()
        except Exception:
            log.exception("wake word / follow-up listening failed; carrying on")
            time.sleep(2)


spoke = [False]  # the mic was kept on while Pointy spoke (to hear an interruption)


def _wake_round():
    f = bus.follow_up
    if f["armed"] and not mouth.speaker.busy and not ears.mic.recording.is_set():
        f.update(armed=False, until=time.monotonic() + LISTEN_AFTER_ANSWER)  # it has finished speaking: your turn
        ears.mic.recent.clear()
        return
    following = time.monotonic() < f["until"]
    if (mouth.speaker.busy and cfg["interrupt"] and cfg["speech"] and cfg["setup_done"] and not bus.paused.is_set()
            and not ears.mic.recording.is_set()):  # talking over an answer stops it, and the new words are the question
        heard = ears.interrupt_check(ears.preview_model(), mouth.recent_words())
        spoke[0] = True
        if heard is not None and start_listening("ask", heard):
            log.info("interrupted: listening to the new question")
            record_until_quiet()
        return
    if spoke[0]:  # it has just stopped speaking: what the mic kept meanwhile is its own voice
        spoke[0] = False
        ears.mic.recent.clear()
        return
    if not (cfg["wake_word"] or following) or not cfg["speech"] or bus.paused.is_set() or ears.mic.recording.is_set() or mouth.speaker.busy:
        ears.mic.recent.clear()  # never react to Pointy's own voice, or to speech from before it was allowed
        return
    heard = ears.speech_started() if following else ears.wake_check(ears.preview_model())
    if heard is None or ears.mic.recording.is_set() or not start_listening("ask", heard, follow_up=following):
        return
    log.info("heard a follow-up" if following else "heard the wake word")
    record_until_quiet()


def record_until_quiet():
    """Started by voice, with no keys held: the question ends when the user stops talking."""
    t0 = time.monotonic()
    while ears.mic.recording.is_set() and ears.mic.mode == "ask":
        time.sleep(0.1)
        now = time.monotonic()
        if (now - ears.mic.last_loud > WAKE_SILENCE and now - t0 > 1.0) or now - t0 > WAKE_MAX:
            finish_listening()
            break


explain_pending = [False]  # Ctrl+Shift+Space was pressed; explain the selection once the keys are let go


def _down(vk):
    return bool(win32.user32.GetAsyncKeyState(vk) & 0x8000)


def key_filter(listener, msg, data):
    """While an action waits for approval, Enter and Esc belong to Pointy and don't reach the app.
    Ctrl+Shift+Space (explain the selection) is Pointy's too."""
    if data.vkCode == 0x20 and _down(0x11) and _down(0x10) and not _down(0x12):  # Space with Ctrl+Shift, no Alt
        if bus.paused.is_set():  # paused: the shortcut belongs to the app again
            return True
        if msg in (0x100, 0x104):
            explain_pending[0] = True
            if ears.mic.recording.is_set():  # holding Ctrl+Shift started a question; this isn't one
                ears.mic.stop()
            bus.ui.put(("state", "thinking"))
        listener.suppress_event()
    if bus.awaiting.is_set() and data.vkCode in (0x0D, 0x1B):  # VK_RETURN, VK_ESCAPE
        if msg in (0x100, 0x104):  # WM_KEYDOWN, WM_SYSKEYDOWN
            if data.vkCode == 0x0D:
                bus.approved.set()
            else:
                bus.cancel.set()
                bus.ui.put(("escape", None))
        listener.suppress_event()
    return True
