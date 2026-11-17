"""Quick notes: "note: buy milk", "take a note that the meeting is at 4", "read my notes", "clear my notes". Kept in
notes.json on this PC, listed in the Memory & reminders tab, and sent to the model with each question (like what
Pointy remembers), so "when was that meeting I noted?" works."""
import json
import os
import re
import threading
import time

from . import config

FILE = config.HOME / "notes.json"
ADD = re.compile(r"^(?:(?:take|make|add|save) (?:a |this )?note|note(?: (?:this|it))? down|note|write(?: this)? down|"
                 r"jot(?: this)? down)(?: (?:that|of|saying))?\s*[:,-]?\s+(?P<text>.+)$", re.I)
READ = re.compile(r"^(?:(?:read|show|list|tell)(?: me)?|what are|what's in|open) (?:all )?my notes$|^my notes$", re.I)
CLEAR = re.compile(r"^(?:clear|delete|remove|erase|forget) (?:all )?(?:of )?my notes$", re.I)
_lock = threading.Lock()


def load():
    try:
        items = json.loads(FILE.read_text(encoding="utf-8"))
        return [n for n in items if isinstance(n, dict) and isinstance(n.get("id"), int) and isinstance(n.get("text"), str)]
    except (OSError, ValueError):
        return []


def _save(items):
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, FILE)


def add(text):
    with _lock:
        items = load()
        items.append({"id": max((n["id"] for n in items), default=0) + 1, "text": text, "when": time.strftime("%d %b %H:%M")})
        _save(items)


def remove(ids=None):
    """Delete these notes, or all of them."""
    with _lock:
        _save([n for n in load() if ids is not None and n["id"] not in ids])


def prompt_note():
    items = load()
    if not items:
        return ""
    return "\n\nThe user's notes (when: what):\n" + "\n".join(f"{n['when']}: {n['text']}" for n in items[-30:])


def reply(q):
    """(what to say, the whole list or "") for a notes command, or None."""
    m = ADD.match(q)
    if m and not m.group("text").lower().startswith(("how ", "what ", "why ")):
        text = m.group("text").strip(" .")
        add(text[:1].upper() + text[1:])
        return "Noted.", ""
    if READ.match(q):
        items = load()
        if not items:
            return "You have no notes. Say \"note\" and what to write down.", ""
        if len(items) <= 3:
            return " ".join(n["text"].rstrip(".") + "." for n in items), ""
        return f"You have {len(items)} notes.", "\n".join(f"- {n['text']} ({n['when']})" for n in items)
    if CLEAR.match(q):
        n = len(load())
        remove()
        return (f"Deleted your {n} notes." if n != 1 else "Deleted your note.") if n else "You have no notes.", ""
    return None
