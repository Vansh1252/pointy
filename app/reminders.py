"""Reminders and timers: kept in reminders.json (so they survive a restart) and announced when they're due."""
import datetime as dt
import json
import logging
import os
import threading
import time

from . import bus
from . import config
from . import mouth

log = logging.getLogger("pointy")
FILE = config.HOME / "reminders.json"
_lock = threading.Lock()


def load():
    try:
        items = json.loads(FILE.read_text(encoding="utf-8"))
        return [r for r in items if isinstance(r, dict) and isinstance(r.get("due"), (int, float))
                and isinstance(r.get("text"), str) and isinstance(r.get("id"), int)]
    except (OSError, ValueError):
        return []


def _save(items):
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, FILE)


def when(minutes=0.0, at="", now=None):
    """When a reminder is due (epoch seconds): in `minutes`, or at the clock time `at` ("17:30", today or,
    if that's passed, tomorrow). None if neither makes sense."""
    now = now or dt.datetime.now()
    if at:
        try:
            h, m = (int(v) for v in at.strip().split(":")[:2])
            t = now.replace(hour=h, minute=m, second=0, microsecond=0)
        except ValueError:
            return None
        return (t if t > now else t + dt.timedelta(days=1)).timestamp()
    if 0 < minutes <= 7 * 24 * 60:
        return now.timestamp() + minutes * 60
    return None


def add(text, due):
    with _lock:
        items = load()
        rid = max((r["id"] for r in items), default=0) + 1
        items.append({"id": rid, "text": text, "due": due})
        _save(items)
    log.info("reminder %d set for %s: %r", rid, dt.datetime.fromtimestamp(due).strftime("%a %H:%M"), text)
    return rid


def cancel(ids):
    with _lock:
        items = load()
        gone = [r for r in items if r["id"] in ids]
        if gone:
            _save([r for r in items if r["id"] not in ids])
    return gone


def clock(due):
    """"at 17:30" today, or "Sun 09:00" further out."""
    d = dt.datetime.fromtimestamp(due)
    return d.strftime("%H:%M") if d.date() == dt.date.today() else d.strftime("%a %H:%M")


def prompt_note():
    """What the model is told about pending reminders, so "cancel my reminder" can name one."""
    items = sorted(load(), key=lambda r: r["due"])
    if not items:
        return ""
    return "\n\nThe user's pending reminders (id. when: what):\n" + "\n".join(
        f"{r['id']}. {clock(r['due'])}: {r['text']}" for r in items)


def due_now(now=None):
    """Take the reminders that are due off the list and return them."""
    now = now or time.time()
    with _lock:
        items = load()
        due = [r for r in items if r["due"] <= now]
        if due:
            _save([r for r in items if r["due"] > now])
    return due


def loop():
    """Announce reminders as they come due (checked every 2 s). A reminder missed while Pointy was off is
    announced as soon as it starts."""
    while True:
        try:
            for r in due_now():
                late = time.time() - r["due"] > 120
                say = f"Reminder: {r['text']}" + (" (this was due while I was off)" if late else "")
                log.info("reminder %d is due: %r", r["id"], r["text"])
                mouth.speak(say)
                bus.ui.put(("reminder", say))
        except Exception:
            log.exception("reminder check failed")
        time.sleep(2)
