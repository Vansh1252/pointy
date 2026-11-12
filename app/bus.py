"""Shared state between threads. Everything that should appear on screen goes through `ui`, which the bridge
in main.py turns into messages for the Electron windows. Questions run one at a time through `jobs`;
background tasks through `task_jobs`."""
import queue
import threading
ui = queue.Queue()      # (kind, payload) messages for the windows (main.handle)
jobs = queue.Queue()    # ("text"|"voice"|"clear", payload) for the worker thread
history = []            # text-only past turns; only the worker thread touches it
paused = threading.Event()
cancel = threading.Event()
working = threading.Event()  # the worker is busy with a question (the intro waits for the user's first one)


def rest_state():
    return "paused" if paused.is_set() else "idle"


def remember_turn(*messages):
    """Add to the conversation the model sees next time, keeping the last 6 exchanges (text only)."""
    history.extend(messages)
    del history[:-12]  # ponytail: a fixed window; summarise older turns if long conversations need them
awaiting = threading.Event()  # an action is waiting for Enter / Esc
approved = threading.Event()
task_jobs = queue.Queue()
task_stop = threading.Event()
task_running = threading.Event()
watching = {"until": "", "stop": threading.Event()}  # watch mode: what Pointy is looking out for, if anything
# After a spoken answer Pointy keeps listening briefly, so a follow-up needs no hotkey: "armed" until it has
# finished speaking, then open until "until".
follow_up = {"armed": False, "until": 0.0}
last_page = {}  # the last page Pointy made: {"title", "html", "at"}, so "fix it" or "fewer stars" can change it
