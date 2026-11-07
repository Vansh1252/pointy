"""The worker thread: turns a question into an answer and presents it (speech, steps, sketches),
runs act-for-you loops, and runs background tasks."""
from pathlib import Path
from urllib.parse import urlparse
import logging
import threading
import time

import numpy as np

from . import brain
from . import bus
from . import config
from . import ears
from . import hands
from . import llm
from . import memory
from . import mouth
from . import prompts
from . import replies
from . import tasks
from . import web
from . import win32
from .config import cfg

log = logging.getLogger("pointy")
MAX_ACTIONS = 12  # per task, so a confused model can't click around forever
early = {"text": None, "handle": None}  # the spoken line, if speaking already started while streaming


def say_early(text):
    """Called mid-stream: start speaking the answer's first line right away."""
    if bus.cancel.is_set():
        return
    early["text"], early["handle"] = text, mouth.speak(text)
    bus.ui.put(("say_early", text))


def say_once(text):
    """Speak a line and wait, unless it's the line that streaming already started speaking."""
    if early["text"] and replies.same_line(early["text"], text):
        handle = early["handle"]
        early["text"] = early["handle"] = None
        mouth.speaker.wait(handle, bus.cancel)
        return
    mouth.speak_wait(text)


def wait_for_go(cursor_at):
    """Ask mode: wait for Enter (go) or Esc (stop). Auto mode: a 1.5 s window to stop it,
    by pressing Esc or simply moving the mouse."""
    if cfg["confirm_actions"]:
        bus.approved.clear()
        bus.awaiting.set()
        try:
            while not bus.approved.is_set():
                if bus.cancel.is_set():
                    return False
                time.sleep(0.05)
            return True
        finally:
            bus.awaiting.clear()
    t0 = time.monotonic()
    while time.monotonic() - t0 < 1.5:
        x, y = win32.cursor_pos()
        if bus.cancel.is_set() or abs(x - cursor_at[0]) + abs(y - cursor_at[1]) > 40:
            bus.cancel.set()
            return False
        time.sleep(0.05)
    return True


def act_loop(task, reply, geom):
    """Do a task one action at a time: show it, wait for approval, do it, look again."""
    act, done = reply["act"], []
    bus.ui.put(("state", "acting"))
    if reply["say"] and not replies.same_line(early["text"], reply["say"]):
        mouth.speak(reply["say"])
    ending = None
    for _ in range(MAX_ACTIONS):
        if bus.cancel.is_set():
            ending = "Stopped."
            break
        if act["action"] in ("done", "stuck", "none"):
            ending = act["say"] or ("Done." if act["action"] == "done" else
                                    "I'm not sure how to go on from here. Can you take it from here?")
            break
        if done and replies.describe(act) == done[-1]:  # same action again: the last one changed nothing
            ending = f"I already did \"{done[-1]}\" and nothing changed, so I stopped there."
            break
        rect = replies.to_rect(act["box"], geom) if act["box"] else None
        if act["action"] in prompts.POINTER_ACTIONS and rect is None:
            ending = f"I can't see where to {replies.describe(act).lower()}."
            break
        bus.ui.put(("act_preview", (act, rect, cfg["confirm_actions"])))
        if act["say"]:
            mouth.speak(act["say"])
        if not wait_for_go(win32.cursor_pos()):
            ending = "Stopped."
            break
        bus.ui.put(("act_clear", None))
        time.sleep(0.15)
        hands.perform(act, rect)
        done.append(replies.describe(act))
        log.info("did: %s", done[-1])
        time.sleep(1.5)  # let the app react before looking again
        result = run_cancellable(lambda: brain.ask_next(task, done))
        if result is None:
            ending = "Stopped."
            break
        act, geom = result
        log.info("next action: %s %r", act["action"], act["label"] or act["text"])
    else:
        ending = f"I stopped after {MAX_ACTIONS} actions. Tell me if you want me to keep going."
    summary = ending + (f" ({len(done)} action{'s' if len(done) != 1 else ''})" if done else "")
    bus.history.append({"role": "assistant", "content": "Actions: " + "; ".join(done) + ". " + ending})
    del bus.history[:-12]
    mouth.speak(ending)
    bus.ui.put(("act_end", (summary, done)))


def run_cancellable(fn):
    """Run fn on a helper thread; return None as soon as Esc cancels (the helper's late result is dropped)."""
    box = {}
    def run():
        try:
            box["ok"] = fn()
        except Exception as e:
            box["err"] = e
    t = threading.Thread(target=run, daemon=True, name="request")
    t.start()
    while t.is_alive():
        t.join(0.1)
        if bus.cancel.is_set():
            log.info("question cancelled")
            return None
    if "err" in box:
        raise box["err"]
    return box["ok"]


def answer(text, region=None):
    bus.ui.put(("log", ("You", text)))
    bus.ui.put(("state", "thinking"))
    if region:
        log.info("asked about a circled area %s", tuple(round(v) for v in region))
    early["text"] = early["handle"] = None
    result = run_cancellable(lambda: brain.ask(text, list(bus.history), region, on_say=say_early))
    if result is None:
        bus.ui.put(("state", bus.rest_state()))
        return
    reply, geom = result
    if reply.get("search") and cfg["web_search"]:
        query = reply["search"]
        log.info("searching the web for %r", query)
        bus.ui.put(("state", "searching"))
        bus.ui.put(("notice_quiet", f"Searching the web for \"{query}\"..."))
        try:
            found = run_cancellable(lambda: web.search_context(query))
        except Exception as e:
            log.exception("web search failed")
            found = None
            bus.ui.put(("notice_quiet", f"Web search didn't work: {e}"))
        if bus.cancel.is_set():
            bus.ui.put(("state", bus.rest_state()))
            return
        if found:
            bus.ui.put(("state", "thinking"))
            note = found["note"] + "\n" + "(You already searched; set \"search\" to \"\" now.)"
            early["text"] = early["handle"] = None
            result = run_cancellable(lambda: brain.ask(text, list(bus.history), region, extra=note, reuse_page=True,
                                                       on_say=say_early))
            if result is None:
                bus.ui.put(("state", bus.rest_state()))
                return
            reply, geom = result
            reply["search"] = ""
            sources = [f"{i}. {r['title']} ({urlparse(r['url']).netloc})" for i, r in enumerate(found["results"][:3], 1)]
            bus.ui.put(("sources", sources))
    if reply.get("remember") or reply.get("forget"):
        added, removed = memory.remember(reply.get("remember", []), reply.get("forget", []))
        if added or removed:
            log.info("memory: added %s, removed %s", added, removed)
            bus.ui.put(("memory", (added, removed)))
    bus.history.extend([{"role": "user", "content": text}, {"role": "assistant", "content": replies.answer_text(reply)}])
    del bus.history[:-12]  # ponytail: last 6 exchanges, text only; add summaries if you want long memory
    if reply.get("task"):
        bus.task_jobs.put(reply["task"])
        if bus.task_running.is_set():
            bus.ui.put(("notice_quiet", "Another background task is running; this one starts when it's done."))
    if (reply.get("act") or {}).get("action") in prompts.ACTIONS:
        act_loop(text, reply, geom)
    else:
        present(reply, geom)


def picture(sk, intro):
    """Ask for the drawing while the intro is spoken, then show it. The sketch spec with its strokes, or None."""
    box = {}
    def fetch():
        try:
            box["ok"] = brain.draw_picture(sk["title"])
        except Exception as e:
            log.exception("couldn't draw %r", sk["title"])
            box["err"] = e
    t = threading.Thread(target=fetch, daemon=True, name="picture")
    t.start()
    say_once(intro)
    if t.is_alive():
        bus.ui.put(("state", "thinking"))
        bus.ui.put(("notice_quiet", f"Drawing {sk['title']}..."))
    run_cancellable(t.join)
    if bus.cancel.is_set():
        return None
    if "ok" not in box:
        bus.ui.put(("notice_quiet", f"I couldn't draw {sk['title']} this time. Try asking again."))
        return None
    sk = {**sk, "picture": box["ok"]}
    bus.ui.put(("sketch", sk))
    return sk


def present(reply, geom):
    """Speak the intro, then show and speak each step in turn. The UI thread does the drawing."""
    steps = reply["steps"]
    bus.ui.put(("answer", reply))
    sk = reply.get("sketch")
    if sk and sk["kind"] == "picture":
        sk = picture(sk, reply["say"])  # speaks the intro while the drawing is made
    else:
        if sk:
            bus.ui.put(("sketch", sk))
        say_once(reply["say"])
    if sk and sk["kind"] in ("flow", "timeline", "mindmap"):
        for n in sk["nodes"]:
            if bus.cancel.is_set():
                return
            bus.ui.put(("sketch_part", n))
            say_once(n["say"])
            if not n["say"]:
                time.sleep(0.9)  # let a box without a sentence finish drawing
    if sk:
        bus.ui.put(("sketch_done", None))
    shapes = [{**s, "rect": replies.to_rect(s["box"], geom)} for s in reply.get("draw") or []]
    if shapes:
        bus.ui.put(("drawing", shapes))
        for i, s in enumerate(shapes):
            if bus.cancel.is_set():
                return
            bus.ui.put(("draw_part", (f"shape{i}", s)))
            say_once(s["say"])
            if not s["say"]:
                time.sleep(0.6)  # let a silent shape finish drawing
        bus.ui.put(("drawing_done", None))
    for i, st in enumerate(steps):
        if bus.cancel.is_set():
            return
        rect = replies.to_rect(st["box"], geom) if st["box"] else None
        bus.ui.put(("step", (i, len(steps), st, rect)))
        say_once(st["say"])
        if not st["say"]:
            time.sleep(1.2)  # give a silent mark a moment on screen
    if not bus.cancel.is_set():
        bus.ui.put(("done", None))


def worker():
    while True:
        kind, data = bus.jobs.get()
        try:
            if kind == "note":  # something to keep in the conversation (e.g. a finished background task)
                bus.history.append({"role": "assistant", "content": data})
                del bus.history[:-12]
                continue
            if kind == "clear":
                bus.history.clear()
                continue
            bus.cancel.clear()
            text, region = data, None
            if kind in ("voice", "dictate"):
                if isinstance(data, dict):
                    data, region = data["audio"], data.get("region")
                bus.ui.put(("state", "thinking"))
                audio = np.concatenate(data).flatten()
                t = time.perf_counter()
                text = ears.transcribe(audio)
                log.info("heard %.1fs of audio in %.1fs (%s, %s): %r", len(audio) / ears.RATE,
                         time.perf_counter() - t, cfg["whisper"], kind, text)
                if not text or bus.cancel.is_set():
                    bus.ui.put(("state", bus.rest_state()))
                    continue
                bus.ui.put(("heard", text))
                if kind == "dictate":
                    bus.ui.put(("type", text))
                    continue
            answer(text, region)
        except Exception as e:
            log.exception("question failed")
            bus.ui.put(("reply", (str(e) if isinstance(e, RuntimeError) else f"Something went wrong: {e}", None, None)))


def task_worker():
    while True:
        job = bus.task_jobs.get()
        bus.task_stop.clear()
        bus.task_running.set()
        folder = None
        try:
            folder = tasks.task_folder(config.TASKS_ROOT, job)
            log.info("background task started in %s: %r", folder, job)
            bus.ui.put(("task_start", (job, str(folder))))
            result = tasks.run_task(job, folder, llm.chat, web.web_search, web.page_text_from, replies.repair_json,
                                    lambda line: bus.ui.put(("task_progress", line)), bus.task_stop, cfg["model"])
        except Exception as e:
            log.exception("background task failed")
            result = {"ok": False, "summary": f"The task stopped with an error: {e}",
                      "files": [p.name for p in Path(folder).iterdir()] if folder else [], "turns": 0}
        finally:
            bus.task_running.clear()
        log.info("background task ended after %d turns: %s", result["turns"], result["summary"])
        bus.jobs.put(("note", f"(Background task \"{job}\" finished: {result['summary']} "
                          f"Files: {', '.join(result['files']) or 'none'}.)"))
        bus.ui.put(("task_done", (job, str(folder) if folder else "", result)))


def start_worker():
    threading.Thread(target=worker, daemon=True, name="worker").start()
    threading.Thread(target=task_worker, daemon=True, name="tasks").start()
