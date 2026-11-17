"""Reminders, timers and routines: kept in reminders.json (so they survive a restart) and announced when they're due.
Plain ones are understood without the model: "remind me in 20 minutes to call Ravi", "set a timer for 5 minutes",
"remind me tomorrow at 9 to send the report", "every weekday at 9 open my mail". A routine (a command with a time)
is asked when it's due, exactly as if the user had said it then; one missed while Pointy was off isn't run late."""
import datetime as dt
import json
import logging
import os
import re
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


def add(text, due, **more):
    """more: "repeat" ("day", "weekday" or a weekday 0-6) with "at" ("09:00"), and "do" (a routine's command)."""
    with _lock:
        items = load()
        rid = max((r["id"] for r in items), default=0) + 1
        items.append({"id": rid, "text": text, "due": due, **more})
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


def label(r):
    """When, as the lists show it: "18:30", "Sun 09:00", "every weekday 09:00"."""
    rep = r.get("repeat")
    if rep is None:
        return clock(r["due"])
    return f"every {DAYS[rep].title() if isinstance(rep, int) else rep} {r['at']}"


def prompt_note():
    """What the model is told about pending reminders, so "cancel my reminder" can name one."""
    items = sorted(load(), key=lambda r: r["due"])
    if not items:
        return ""
    return "\n\nThe user's pending reminders (id. when: what):\n" + "\n".join(
        f"{r['id']}. {label(r)}: {r['text']}" for r in items)


def due_now(now=None):
    """Take the reminders that are due off the list and return them. One that repeats stays, due next time."""
    now = now or time.time()
    with _lock:
        items = load()
        due = [dict(r) for r in items if r["due"] <= now]
        if due:
            for r in items:
                if r["due"] <= now and r.get("repeat") is not None:
                    r["due"] = next_time(r["repeat"], r["at"], dt.datetime.fromtimestamp(now))
            _save([r for r in items if r["due"] > now])
    return due


def announce(r):
    """Say a reminder that's due, or start a routine: asked as if the user said it now."""
    late = time.time() - r["due"] > 120
    if r.get("do") and late:  # doing things on the screen hours late would surprise the user
        say = f"Your routine \"{r['text']}\" was due while I was off, so I didn't run it."
    elif r.get("do"):
        say = f"Routine: {r['text']}"
        bus.jobs.put(("routine", r["do"]))
    else:
        say = f"Reminder: {r['text']}" + (" (this was due while I was off)" if late else "")
    log.info("reminder %d is due: %r", r["id"], r["text"])
    mouth.speak(say)
    bus.ui.put(("reminder", say))


def loop():
    """Announce reminders as they come due (checked every 2 s). A reminder missed while Pointy was off is
    announced as soon as it starts."""
    while True:
        try:
            for r in due_now():
                announce(r)
        except Exception:
            log.exception("reminder check failed")
        time.sleep(2)


# Understanding them without the model.
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
         "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "forty-five": 45, "fifty": 50,
         "sixty": 60, "ninety": 90, "half an": 0.5, "half a": 0.5}
UNIT = {"s": 1 / 60, "m": 1, "h": 60}
NUM = r"(?:\d+(?:\.\d+)?|" + "|".join(sorted(WORDS, key=len, reverse=True)) + ")"
UNITS = r"(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|h|m)\b"
PART = rf"{NUM}\s*{UNITS}"
DUR = rf"{PART}(?:(?:\s*,|\s+and)?\s+{PART})*"
CLOCK = r"(?:\d{1,2}(?:[:.]\d{2})?(?:\s*[ap]\.?\s?m\b\.?)?|noon|midnight)(?:\s+o'?clock)?"
DAY = "|".join(DAYS)
WHEN = re.compile(
    rf"(?P<every>(?:every|each) (?P<rep>day|morning|evening|night|weekday|{DAY})|daily)(?: at (?P<rat>{CLOCK}))?"
    rf"|(?:in|after) (?P<dur>{DUR})"
    rf"|(?P<day>today|tonight|tomorrow|(?:on )?(?:{DAY}))(?: (?:at|by) (?P<dat>{CLOCK}))?"
    rf"|(?:at|by) (?P<at>{CLOCK})(?: (?P<day2>today|tonight|tomorrow|(?:on )?(?:{DAY})))?", re.I)
TIMER = re.compile(rf"^(?:(?:set|start|put)(?: me)? )?(?:an? )?(?:(?P<d1>{DUR}) (?P<k1>timer|alarm)|(?P<k2>timer|alarm)"
                   rf"(?: for)? (?P<d2>{DUR}))(?: (?:to|for) (?P<what>.+))?$", re.I)
REMIND = re.compile(r"^(?:remind me|set an? reminder|reminder)(?: (?:to|about|that|of)\b)?\s*(?P<text>.*)$", re.I)
DOES = re.compile(r"^(?:open|launch|start|play|search|google|show me|message|send|text|turn|switch|mute|unmute|lock|"
                  r"check|read|summari[sz]e|tell me|give me|go to|take me to|volume|find|put on)\b", re.I)
EVERY = {"morning": "9:00", "evening": "18:00", "night": "21:00"}  # "every morning", with no time said
FOCUS = re.compile(rf"^(?:(?:start|begin) )?(?:a )?(?:focus(?: mode| session| time)?|pomodoro|i (?:need|want) to focus)"
                   rf"(?: (?:for|of) (?P<dur>{DUR}))?$", re.I)


def minutes_in(text):
    total = 0.0
    for n, unit in re.findall(rf"({NUM})\s*({UNITS})", text, re.I):
        total += (WORDS.get(n.lower()) or float(n)) * UNIT[unit[0].lower()]
    return total


def human(minutes):
    """20 -> "20 minutes", 90 -> "1 hour 30 minutes", 0.5 -> "30 seconds"."""
    h, m, sec = int(minutes // 60), int(minutes % 60), round(minutes * 60 % 60)
    parts = [(h, "hour"), (m, "minute"), (sec, "second")]
    return " ".join(f"{n} {w}{'s' if n != 1 else ''}" for n, w in parts if n) or "a moment"


def spoken(due, now):
    """ "at 18:00", "tomorrow at 09:00", "on Friday at 17:00"."""
    t = dt.datetime.fromtimestamp(due)
    days = (t.date() - now.date()).days
    return f"{'' if days == 0 else 'tomorrow ' if days == 1 else 'on ' + t.strftime('%A') + ' '}at {t:%H:%M}"


def hour_minute(text):
    """(hour, minute) for "6 pm", "6:30", "18.00", "noon"; with no am/pm, 1-6 is taken as the afternoon."""
    t = re.sub(r"o'?clock", "", text.lower()).replace(".", ":").strip(" :")
    if t in ("noon", "midnight"):
        return (12 if t == "noon" else 0), 0
    m = re.match(r"(\d{1,2})(?::(\d{2}))?\s*([ap])?", t)
    h, mi = int(m.group(1)), int(m.group(2) or 0)
    if m.group(3):
        h = h % 12 + (12 if m.group(3) == "p" else 0)
    elif 1 <= h <= 6:
        h += 12
    return (h, mi) if h < 24 and mi < 60 else None


def next_time(repeat, at, after):
    """When one that repeats is next due after `after` (a datetime): epoch seconds."""
    h, mi = (int(v) for v in at.split(":"))
    for i in range(8):
        t = (after + dt.timedelta(days=i)).replace(hour=h, minute=mi, second=0, microsecond=0)
        if t > after and (repeat == "day" or (repeat == "weekday" and t.weekday() < 5) or repeat == t.weekday()):
            return t.timestamp()


def days_to(day, now):
    """How many days from today "tomorrow" or "friday" is (today's own weekday means next week's)."""
    day = day.lower().removeprefix("on ")
    if day in ("today", "tonight"):
        return 0
    if day == "tomorrow":
        return 1
    return (DAYS.index(day) - now.weekday() - 1) % 7 + 1


def _when(q):
    """The time part, at the start or the end of the sentence, and the rest: (match, rest) or (None, q)."""
    for w in WHEN.finditer(q):
        if w.start() == 0 and q[w.end():w.end() + 1] in (" ", ","):
            return w, q[w.end():].strip(" ,")
        if w.end() == len(q) and w.start() > 0:
            return w, q[:w.start()].strip(" ,")
    return None, q


def parse(q, now=None):
    """A reminder, timer or routine in plain words: {"text", "due", "say"}, plus "do" for a routine and "repeat"
    and "at" for one that repeats. None when it isn't one, or no time is said (the model asks)."""
    now = now or dt.datetime.now()
    q = " ".join(q.split()).strip(" .!?")
    m = TIMER.match(q)
    if m:
        dur, kind = m.group("d1") or m.group("d2"), (m.group("k1") or m.group("k2")).lower()
        minutes, what = minutes_in(dur), (m.group("what") or "").strip()
        if not 0 < minutes <= 7 * 24 * 60:
            return None
        return {"text": what[:1].upper() + what[1:] if what else f"{kind.title()} done ({human(minutes)})",
                "say": f"{kind.title()} set for {human(minutes)}.", "due": now.timestamp() + minutes * 60}
    m = FOCUS.match(q)
    if m:  # a focus timer: "focus for 25 minutes", "start a pomodoro"
        minutes = minutes_in(m.group("dur")) if m.group("dur") else 25
        if not 0 < minutes <= 4 * 60:
            return None
        return {"text": "Focus time is over. Take a short break.", "due": now.timestamp() + minutes * 60,
                "say": f"Focus time: {human(minutes)}. I'll tell you when it's over."}
    r = REMIND.match(q)
    if r:  # "remind me at 6 pm to leave", "remind me to call Ravi in 20 minutes"
        w, text = _when(r.group("text"))
        does, text = None, re.sub(r"^(?:to|about|that|of)\s+", "", text, flags=re.I).strip(" ,")
    else:  # a routine: "every weekday at 9 open my mail", "turn on dark mode at 7 pm"
        w, text = _when(q)
        does = text
        if not w or not DOES.match(text) or not (w.group("every") or w.group("dur") or w.group("at") or w.group("dat")):
            return None  # "search for flights tomorrow" is a search about tomorrow, not one to do tomorrow
    if not w or not text:
        return None
    got = {"text": (text[:1].upper() + text[1:])[:120], **({"do": does} if does else {})}
    doing = f"I'll {does}" if does else f"I'll remind you to {text}"
    if w.group("every"):
        name = (w.group("rep") or "day").lower()
        repeat = DAYS.index(name) if name in DAYS else "weekday" if name == "weekday" else "day"
        hm = hour_minute(w.group("rat") or EVERY.get(name, "")) if (w.group("rat") or name in EVERY) else None
        if not hm:
            return None  # "every day open my mail": at what time?
        at = f"{hm[0]:02d}:{hm[1]:02d}"
        every = DAYS[repeat].title() if isinstance(repeat, int) else repeat
        return {**got, "repeat": repeat, "at": at, "due": next_time(repeat, at, now),
                "say": f"OK. Every {every} at {at}, {doing}."}
    if w.group("dur"):
        minutes = minutes_in(w.group("dur"))
        if not 0 < minutes <= 7 * 24 * 60:
            return None
        return {**got, "due": now.timestamp() + minutes * 60, "say": f"OK. In {human(minutes)}, {doing}."}
    day, at = w.group("day") or w.group("day2"), w.group("dat") or w.group("at")
    if not at and (not day or day.lower() in ("today", "tonight")):
        return None  # "remind me today to ...": at what time?
    hm = hour_minute(at or "9:00")  # "remind me tomorrow to call the bank": in the morning
    if not hm:
        return None
    if day:
        if day.lower() == "tonight" and hm[0] < 12:
            hm = hm[0] + 12, hm[1]
        t = (now + dt.timedelta(days=days_to(day, now))).replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)
        if t <= now:
            return None
    else:  # "at 8": the next 8 o'clock, morning or evening, whichever comes first
        hours = [hm[0]] + ([hm[0] + 12] if hm[0] < 12 and not re.search(r"[ap]\.?\s?m|noon|midnight", at, re.I) else [])
        base = [now.replace(hour=h, minute=hm[1], second=0, microsecond=0) for h in hours]
        t = min(b + dt.timedelta(days=d) for b in base for d in (0, 1) if b + dt.timedelta(days=d) > now)
    return {**got, "due": t.timestamp(), "say": f"OK. {spoken(t.timestamp(), now)[:1].upper()}{spoken(t.timestamp(), now)[1:]}, {doing}."}
