"""Skills: tasks Pointy has done before, saved as steps by control name ("click the button named Compose"), so doing
the same task again needs no model at all. A saved step that no longer fits the screen hands over to the model,
and the model's new way of doing it replaces the old one."""
import json
import logging
import re
import threading
import time

from . import config
from . import screen
from . import uia

log = logging.getLogger("pointy")
FILE = config.HOME / "skills.json"
MAX_SKILLS = 200
FIND_TRIES, FIND_EVERY = 6, 1.0  # a control may take a moment to appear (a page loading): look again this often
# Words that don't change the task: "bro can you open my gmail in it please" is the same as "open my gmail".
FILLER = {"bro", "please", "pls", "can", "could", "would", "you", "hey", "pointy", "just", "now", "in", "it", "for",
          "me", "the", "a", "an", "and", "then", "ok", "okay", "do", "run", "my"}
CONTEXT = {"it", "this", "that", "these", "those", "here", "there", "them", "first", "second", "third", "last",
           "next", "previous", "above", "below"}
_lock = threading.Lock()


def key(task):
    return " ".join(w for w in re.findall(r"[a-z0-9]+", task.lower()) if w not in FILLER)


def _load():
    try:
        data = json.loads(FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def find(task):
    """The saved steps for this task, or None."""
    with _lock:
        skill = _load().get(key(task))
    return list(skill["steps"]) if skill and skill.get("steps") else None


def taught(task):
    """Whether this task is one the user showed Pointy (learn.py), rather than one worked out with the model."""
    with _lock:
        return bool((_load().get(key(task)) or {}).get("taught"))


def save(task, steps, taught=False):
    k = key(task)
    said = re.sub(r"\bin it\b", " ", task.lower())  # "open youtube in it" is a way of speaking, not a reference
    if not k or not steps or (not taught and CONTEXT & set(re.findall(r"[a-z]+", said))):
        return  # "click it", "play the first one": about what's on screen now, so not a task to repeat blindly
    with _lock:
        skills = _load()
        skills[k] = {"task": task, "steps": steps, "saved": time.strftime("%Y-%m-%d"), **({"taught": True} if taught else {})}
        while len(skills) > MAX_SKILLS:  # oldest first out
            skills.pop(next(iter(skills)))
        FILE.parent.mkdir(parents=True, exist_ok=True)
        FILE.write_text(json.dumps(skills, indent=1), encoding="utf-8")
    log.info("saved the skill %r (%d steps)", k, len(steps))


def forget(task):
    """Drop a saved skill that turned out not to work any more."""
    with _lock:
        skills = _load()
        if skills.pop(key(task), None) is not None:
            FILE.write_text(json.dumps(skills, indent=1), encoding="utf-8")
            log.info("forgot the skill %r: it no longer works", key(task))


def step_of(act):
    """A done action as a step that can be done again without the model, or None when it can't: a click or
    typing at a spot the model guessed (no named control) can't be found again reliably."""
    if act["action"] in ("open", "play", "key", "scroll_down", "scroll_up"):
        return {"action": act["action"], "text": act["text"]}
    if act.get("control"):
        kind, name = act["control"]
        return {"action": act["action"], "kind": kind, "name": name, "text": act["text"]}
    return None


def resolve(step, cancel=None):
    """The step as an action, with the box of its control on the screen now: (act, rect), or None when the control
    isn't there (the screen isn't what it was last time)."""
    act = {"action": step["action"], "text": step.get("text", ""), "label": step.get("name", "")[:40],
           "box": None, "say": ""}
    if not step.get("name"):
        return act, None
    for i in range(FIND_TRIES):
        if cancel is not None and cancel.is_set():
            return None
        geom = screen.mouse_monitor()
        if screen.private_app((geom[0], geom[1], geom[0] + geom[2], geom[1] + geom[3])):
            return None  # don't read a private app's controls: the model path says why
        for rect, kind, name in uia.on_screen(geom, limit=400):
            if name == step["name"] and kind == step["kind"]:
                act["control"] = (kind, name)
                return act, tuple(float(v) for v in rect)
        time.sleep(FIND_EVERY)
    log.info("the skill step %s %r isn't on screen", step["kind"], step["name"])
    return None
