"""Shared state between threads. The UI thread owns the screen; everything else talks to it through `ui`.
Questions run one at a time through `jobs`; background tasks through `task_jobs`."""
import queue
import threading
ui = queue.Queue()      # (kind, payload) messages for the Tk thread
jobs = queue.Queue()    # ("text"|"voice"|"clear", payload) for the worker thread
history = []            # text-only past turns; only the worker thread touches it
paused = threading.Event()
cancel = threading.Event()


def rest_state():
    return "paused" if paused.is_set() else "idle"
awaiting = threading.Event()  # an action is waiting for Enter / Esc
approved = threading.Event()
task_jobs = queue.Queue()
task_stop = threading.Event()
task_running = threading.Event()
watching = {"until": "", "stop": threading.Event()}
# After a spoken answer Pointy keeps listening briefly, so a follow-up needs no hotkey: "armed" until it has
# finished speaking, then open until "until".
follow_up = {"armed": False, "until": 0.0}  # watch mode: what Pointy is looking out for, if anything
