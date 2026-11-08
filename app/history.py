"""The chat log kept on disk (%APPDATA%\\Pointy\\history.jsonl, one message per line), so past conversations
are still in the panel after a restart and can be searched there. The model doesn't see it: each run starts
a fresh conversation."""
import json
import logging
import threading

from . import config

log = logging.getLogger("pointy")
FILE = config.HOME / "history.jsonl"
KEEP = 3000   # messages kept on disk; older ones are dropped when Pointy starts
SHOW = 400    # messages shown in the panel at start
_lock = threading.Lock()


def add(entry):
    """Append one chat message: {"role", "text", "time", "day"}."""
    with _lock:
        try:
            config.HOME.mkdir(parents=True, exist_ok=True)
            with open(FILE, "a+b") as f:
                end = f.seek(0, 2)
                cut_short = end > 0 and (f.seek(end - 1), f.read(1))[1] != b"\n"  # a crash stopped mid-line
                f.write((b"\n" if cut_short else b"") + (json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8"))
        except OSError:
            log.exception("couldn't save the chat history")


def recent(n=SHOW):
    """The last n messages, oldest first. Trims the file to KEEP messages while it's at it."""
    with _lock:
        try:
            lines = FILE.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return []
        except OSError:
            log.exception("couldn't read the chat history")
            return []
        if len(lines) > KEEP:
            lines = lines[-KEEP:]
            tmp = FILE.with_suffix(".tmp")
            tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            tmp.replace(FILE)
    out = []
    for line in lines[-n:]:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:  # a line cut short by a crash: skip it
            continue
    return out


def clear():
    with _lock:
        FILE.unlink(missing_ok=True)
