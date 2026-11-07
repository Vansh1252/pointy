"""Lasting facts about the user, stored in memory.json and added to every request."""
import json
import logging
import os
import re
import threading
import time

from . import config

log = logging.getLogger("pointy")
MEMORY_FILE = config.HOME / "memory.json"
MAX_MEMORIES = 100
_memory_lock = threading.Lock()
# Small models keep saving the current request as a "fact"; lasting wishes come as "Prefers ..." instead.
# ponytail: a word-pattern guess; "User wants answers in Hindi" is dropped too and has to be said as a preference.
REQUEST = re.compile(r"^\s*(the )?user (just |has )?(asked|wants|requested|is asking|would like|needs)\b", re.I)


def load_memories():
    try:
        items = json.loads(MEMORY_FILE.read_text(encoding="utf-8"))
        return [m for m in items if isinstance(m, dict) and isinstance(m.get("id"), int) and isinstance(m.get("text"), str)]
    except FileNotFoundError:
        return []
    except (OSError, json.JSONDecodeError, TypeError):
        log.exception("memory file unreadable; starting empty")
        return []


def _save_memories(items):
    config.HOME.mkdir(parents=True, exist_ok=True)
    tmp = MEMORY_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, MEMORY_FILE)


def remember(texts, forget_ids=()):
    """Add new facts (skipping duplicates) and drop forgotten ones. Returns (added, removed) texts."""
    with _memory_lock:
        items = load_memories()
        removed = [m["text"] for m in items if m["id"] in set(forget_ids)]
        items = [m for m in items if m["id"] not in set(forget_ids)]
        known = {m["text"].casefold().rstrip(".") for m in items}
        next_id = max((m["id"] for m in items), default=0) + 1
        added = []
        for t in texts:
            t = " ".join(t.split())[:200]
            if REQUEST.match(t):  # "User asked for art on screen": what they just asked, not a fact about them
                continue
            if t and t.casefold().rstrip(".") not in known:
                items.append({"id": next_id, "text": t, "added": time.strftime("%Y-%m-%d")})
                known.add(t.casefold().rstrip("."))
                added.append(t)
                next_id += 1
        items = items[-MAX_MEMORIES:]  # ponytail: oldest drop off at 100; summarise them if that's ever too few
        if added or removed:
            _save_memories(items)
        return added, removed


def forget_all():
    with _memory_lock:
        _save_memories([])


def memory_prompt():
    items = load_memories()
    if not items:
        return ""
    facts = "\n".join(f"[{m['id']}] {m['text']}" for m in items)
    return ("\n" + "\n" + "What you remember about the user (use it when it helps; refer to these by id to forget them):"
            + "\n" + facts)
