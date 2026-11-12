"""Teach mode: for "how do I...?" Pointy shows one step, waits for you to do it yourself, then looks at the
screen again and shows the next step, until the task is done. You learn by doing; Pointy never clicks."""
import logging
import queue
import re
import time

from pynput import keyboard, mouse

from . import brain
from . import bus
from . import mouth
from . import prompts
from . import replies
from . import screen
from . import style
from . import uia

log = logging.getLogger("pointy")
TEACH_WORDS = re.compile(r"\b(how (do|can|would|should) (i|you|we)|how to|teach me|walk me through|show me how|"
                         r"guide me|step by step|help me (to )?(set up|setup|make|create|change|turn|find|add|install))\b", re.I)
MAX_STEPS = 15
WAIT_FOR = 150.0  # seconds to wait for the user to do a step before stopping
IDLE = {"type": 2.2, "key": 1.0, "scroll_down": 1.0, "scroll_up": 1.0}  # how long a pause after input means "done"
POINTER = ("click", "double_click", "right_click")


def wants(question, reply):
    """A "how do I...?" question that came back as steps: teach it instead of just reading the steps out."""
    return bool(TEACH_WORDS.search(question)) and bool(reply["steps"]) and not reply.get("sketch")


def first_step(st, geom):
    """The answer's first step as a teaching step (later ones come from looking at the screen again)."""
    rect = uia.locate(st["box"], geom, st["label"])
    return {"action": "click" if rect else "none", "say": st["say"] or st["label"], "label": st["label"],
            "rect": rect, "mark": st["mark"] if st["mark"] not in ("none", "point") else "circle", "done": f"Click {st['label']}"}


def next_step(act, geom):
    rect = (act.get("rect") or uia.locate(act["box"], geom, act["label"])) if act["action"] in prompts.POINTER_ACTIONS else None
    return {"action": act["action"], "say": act["say"] or replies.describe(act) + ".", "label": act["label"],
            "rect": rect, "mark": "box" if act["action"] == "type" else "circle", "done": replies.describe(act)}


def listen():
    """Mouse clicks, scrolls and key presses while a step waits: (queue of events, stop function)."""
    events = queue.Queue()
    ml = mouse.Listener(on_click=lambda x, y, _b, pressed: pressed and events.put(("click", (x, y))),
                        on_scroll=lambda *_: events.put(("scroll", None)))
    kl = keyboard.Listener(on_press=lambda key, *_: events.put(("key", key)))
    ml.start()
    kl.start()
    return events, lambda: (ml.stop(), kl.stop())


def inside(rect, point, pad):
    return rect[0] - pad <= point[0] <= rect[2] + pad and rect[1] - pad <= point[1] <= rect[3] + pad


def wait_for_user(step, before, events, changed=None, timeout=WAIT_FOR, on_miss=None):
    """Wait until the user has done the step: "done", "cancel" or "timeout".
    Done means: they clicked the thing; or, for typing, keys and scrolling, they did it and then paused;
    or they did something some other way and the screen changed. A click elsewhere that changes nothing
    gets one gentle hint (on_miss)."""
    def screen_changed():
        try:
            return not screen.same_screen(before, screen.screenshot()[0])
        except screen.Private:  # they switched to a private app: no looking, so no change seen
            return False
    changed = changed or screen_changed
    t0, last_input, stray, hinted, checked = time.monotonic(), None, False, False, 0.0
    pad = 14 * style.DPI
    while True:
        if bus.cancel.is_set():
            return "cancel"
        now = time.monotonic()
        if now - t0 > timeout:
            return "timeout"
        try:
            kind, data = events.get(timeout=0.15)
        except queue.Empty:
            kind = None
        if kind == "click":
            if step["rect"] and step["action"] in POINTER and inside(step["rect"], data, pad):
                time.sleep(0.6)  # let the app react before looking again
                return "done"
            stray = bool(step["rect"]) and step["action"] in POINTER
            last_input = now
        elif kind in ("key", "scroll"):
            if kind == "key" and data in (keyboard.Key.enter, keyboard.Key.tab) and step["action"] == "type":
                time.sleep(0.4)
                return "done"
            last_input = now
        if last_input is None:
            continue
        quiet = now - last_input
        if quiet > IDLE.get(step["action"], 99):  # typed, pressed or scrolled, then paused
            return "done"
        if quiet > 1.2 and now - checked > 0.7:  # they paused: did what they did change the screen?
            checked = now
            if changed():
                return "done"
            if stray and not hinted and on_miss:
                hinted = True
                on_miss()


def run(goal, reply, geom, say_first, ask_next=None, wait=None):
    """Teach `goal`, starting from the answer's first step. say_first speaks the answer's intro."""
    ask_next = ask_next or (lambda done: brain.ask_next(goal, done, prompts.TEACH_SYSTEM))
    wait = wait or _wait_live
    bus.ui.put(("answer", reply))
    say_first(reply["say"])
    step, done, ending = first_step(reply["steps"][0], geom), [], None
    for n in range(1, MAX_STEPS + 1):
        if bus.cancel.is_set():
            break
        bus.ui.put(("teach_step", (n, step)))
        mouth.speak(step["say"])
        result = wait(step, lambda s=step, n=n: (bus.ui.put(("teach_step", (n, {**s, "say": "Not quite. " + s["say"]}))),
                                                 mouth.speak("Not quite. " + s["say"])))
        if result != "done":
            ending = None if result == "cancel" else "I'll stop here. Ask me again whenever you're ready."
            break
        done.append(step["done"])
        log.info("teach: the user did step %d: %s", n, step["done"])
        bus.ui.put(("state", "thinking"))
        try:
            act, geom = ask_next(done)
        except Exception as e:
            log.exception("teach: couldn't work out the next step")
            ending = f"I couldn't work out the next step: {e}"
            break
        if bus.cancel.is_set():
            break
        if act["action"] == "done":
            ending = act["say"] or "That's it, you've done it!"
            break
        if act["action"] in ("stuck", "none"):
            ending = act["say"] or "I'm not sure what comes next from here. Tell me what you see and I'll help."
            break
        step = next_step(act, geom)
    else:
        ending = "That's a lot of steps, so I'll stop here. Ask me to carry on if you need more."
    bus.remember_turn({"role": "assistant", "content": "Taught step by step: " + "; ".join(done) + ". " + (ending or "Stopped.")})
    if ending:
        mouth.speak(ending)
    bus.ui.put(("teach_end", (ending, done)))


def _wait_live(step, on_miss):
    before = screen.screenshot()[0]
    events, stop = listen()
    try:
        return wait_for_user(step, before, events, on_miss=on_miss)
    finally:
        stop()
