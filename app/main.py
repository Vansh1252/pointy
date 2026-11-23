"""Pointy's engine: voice, hotkeys, the model and everything it does. The windows live in the Electron app
(ui/), which starts this process and talks to it over stdin/stdout, one JSON message per line:
events go out ({"t": kind, "d": data}), commands come in ({"cmd": name, ...})."""
import itertools
import json
import logging
import os
import queue
import signal
import sys
import threading
import time

import keyring
import numpy as np
from pynput import keyboard

from . import brain
from . import bus
from . import config
from . import conversation
from . import ears
from . import hands
from . import history
from . import hotkeys
from . import intro
from . import llm
from . import marks
from . import meeting
from . import memory
from . import mouth
from . import pagetext
from . import clips
from . import notes
from . import reminders
from . import replies
from . import sketches
from . import style
from . import win32
from .config import cfg

log = logging.getLogger("pointy")
EXPLAIN_KEY = config.EXPLAIN_KEY
_out, _out_lock = None, threading.Lock()
links = {}           # chat link id -> (what clicking it does, group)
meter = {"on": False}  # the Settings mic meter is showing: send the input level even when not recording
last_said = [""]     # the bubble's text, so an answer that repeats its early line doesn't pop up twice


def send(kind, data=None):
    line = json.dumps({"t": kind, "d": data}, default=lambda o: o.tolist() if hasattr(o, "tolist") else str(o))
    with _out_lock:
        try:
            _out.write(line + "\n")
            _out.flush()
        except (OSError, ValueError):  # the UI is gone
            os._exit(0)


# ---------- coordinates: the UI works in DIPs (desktop pixels / DPI) ----------
def dip(v):
    return round(float(v) / style.DPI, 1)


def dip_lines(lines, scale=None):
    scale = scale or style.DPI
    return [np.round(np.asarray(ln, float) / scale, 1) for ln in lines]


FONT_KEYS = {id(style.SK_TITLE): "title", id(style.SK_NODE): "node", id(style.SK_SMALL): "small"}


def hexrgb(c):
    return "#%02x%02x%02x" % tuple(c[:3])


def canvas_pieces(pieces, scale):
    """Sketch pieces (supersampled canvas px, PIL fonts) as plain data in DIPs."""
    out = []
    for p in pieces:
        q = {"id": p["id"], "dur": p["dur"], "lines": dip_lines(p["lines"], scale),
             "color": hexrgb(p.get("color", style.MARIGOLD)),
             "texts": [{"x": round(x / scale, 1), "y": round(y / scale, 1), "text": text,
                        "font": FONT_KEYS.get(id(f), "hand"), "size": round(f.size / scale, 1),
                        "color": hexrgb(color), "anchor": anchor, "outlined": bool(rest and rest[0])}
                       for x, y, text, f, color, anchor, *rest in p["texts"]]}
        if "fill" in p:
            q["fill"] = [round(v / scale, 1) for v in p["fill"]]
        if "wedge" in p:
            box, a0, a1 = p["wedge"]
            q["wedge"] = {"box": [round(v / scale, 1) for v in box], "a0": a0, "a1": a1}
        out.append(q)
    return out


def sketch_payload(spec):
    W, H, pieces = sketches.sketch_layout(spec, win32.user32.GetSystemMetrics(0))
    scale = style.DPI * style.SS
    return {"title": spec["title"][:1].upper() + spec["title"][1:60], "w": round(W / scale), "h": round(H / scale),
            "pieces": canvas_pieces(pieces, scale), "auto": spec["kind"] in sketches.DATA_KINDS}


def drawing_payload(shapes):
    W, H, pieces, (ox, oy) = sketches.drawing_layout(shapes)
    scale = style.DPI * style.SS
    return {"x": dip(ox), "y": dip(oy), "w": round(W / scale), "h": round(H / scale),
            "pieces": canvas_pieces(pieces, scale)}


# ---------- the bubble ----------
def say(text, label=None, target=None, sticky=False, ink=None):
    """Show `text` in the buddy's bubble. With a target, the arrow flies there first and draws `ink` (strokes)."""
    last_said[0] = text
    send("say", {"text": text, "label": label, "sticky": sticky,
                 "target": [dip(target[0]), dip(target[1])] if target is not None else None,
                 "ink": dip_lines(ink) if ink else None})


def mark_and_say(text, label, mark, rect):
    target, ink = None, None
    if rect is not None and mark == "point":
        target = ((rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2)
    elif rect is not None and mark != "none":
        ink = marks.ink_path(mark, rect)
        target = tuple(ink[0][0]) if ink else None  # where the pen starts
    say(text, label, target, sticky=True, ink=ink)


def chat(role, text):
    entry = {"role": role, "text": text, "time": time.strftime("%H:%M"), "day": time.strftime("%Y-%m-%d")}
    history.add(entry)
    send("chat", entry)


def link(text, action, group=""):
    key = str(next(_link_ids))
    links[key] = (action, group)
    send("link", {"id": key, "text": text})


_link_ids = itertools.count(1)


def expire_links(group):
    """Links that no longer make sense (Stop task, once the task has ended) stop working and grey out."""
    gone = [k for k, (_, g) in links.items() if g == group]
    for k in gone:
        del links[k]
    if gone:
        send("links_expired", gone)


def memory_lists():
    send("memory", {
        "reminders": [{"id": r["id"], "when": reminders.label(r), "text": r["text"]}
                      for r in sorted(reminders.load(), key=lambda r: r["due"])],
        "memories": [{"id": m["id"], "text": m["text"]} for m in reversed(memory.load_memories())],
        "notes": [{"id": n["id"], "when": n["when"], "text": n["text"]} for n in reversed(notes.load())]})


# ---------- events from the worker threads -> the UI ----------
def handle(kind, data):
    if kind == "state":
        send("state", data)
    elif kind == "reply":  # errors and other one-line replies
        send("clear", "fade")
        say(*data)
        send("state", bus.rest_state())
        chat("pointy", data[0])
    elif kind == "sources":
        chat("dim", "Sources:\n" + "\n".join(data))
    elif kind == "notice_quiet":  # chat only, no bubble
        chat("dim", data)
    elif kind == "stroke":  # released: keep a real circle until the answer comes, drop a scribble
        if data is None:
            send("trail", None)
    elif kind == "hearing":  # live words while the user is still speaking
        if ears.mic.recording.is_set():
            say(data, "Hearing", sticky=True)
    elif kind == "heard":
        say(data, "Heard", sticky=True)
    elif kind == "say_early":  # the answer's first line, while the model is still writing the rest
        say(data, sticky=True)
    elif kind == "creation":  # a page the model built: the UI opens it in its own locked-down window
        send("creation", data)
        chat("dim", f"Made: {data['title']}")
    elif kind == "creation_fixed":
        send("creation_fixed", data)
        if bus.last_page:
            bus.last_page["html"] = data["html"]
        chat("dim", "Fixed the page.")
    elif kind == "build":  # a page being written: the card shows it live
        send("build", data)
    elif kind == "explain_part":
        send("explain_part", data)
    elif kind == "sketch":
        send("sketch", sketch_payload(data))
    elif kind == "sketch_part":  # this box is drawn while its sentence is spoken
        send("reveal", {"canvas": "sketch", "id": data["id"]})
        say(data["say"] or data["label"], data["label"], sticky=True)
    elif kind == "sketch_done":
        send("linger", {"canvas": "sketch", "seconds": 20})
    elif kind == "drawing":
        send("drawing", drawing_payload(data))
    elif kind == "draw_part":
        piece_id, shape = data
        send("reveal", {"canvas": "doodle", "id": piece_id})
        if shape["say"]:
            say(shape["say"], sticky=True)
    elif kind == "confetti":
        send("confetti")
    elif kind == "drawing_done":
        send("linger", {"canvas": "doodle", "seconds": 20})
    elif kind == "task_start":
        job, folder = data
        chat("dim", f"Background task started: {job}")
        link("Stop task", lambda: (bus.task_stop.set(), chat("dim", "Stopping the task...")), group="task")
        send("hint", "Working on a task…")
    elif kind == "task_progress":
        chat("dim", f"Task: {data}")
    elif kind == "task_done":
        job, folder, result = data
        expire_links("task")
        chat("pointy", f"{'Task done' if result['ok'] else 'Task ended'}: {result['summary']}")
        if result["files"]:
            chat("dim", "Files: " + ", ".join(result["files"]))
        if folder:
            link("Open folder", lambda: os.startfile(folder))
        send("hint", "Task done: click to read" if result["ok"] else "Task ended: click to read")
        if not ears.mic.recording.is_set() and not mouth.speaker.busy:  # don't talk over the user or another answer
            mouth.speak("Your background task is done." if result["ok"] else "Your background task stopped.")
        say(("Task done: " if result["ok"] else "Task ended: ") + result["summary"])
    elif kind == "answer":
        send("clear", "now")
        send("state", bus.rest_state())
        chat("pointy", replies.answer_text(data))
        if data["details"]:  # a written explanation: on screen in a card, read out after the first line
            send("explain", {"say": data["say"], "details": data["details"],
                             "steps": [st["say"] for st in data["steps"] if st["say"]]})
        already = replies.same_line(last_said[0], data["say"])
        if data["say"] and not already:
            say(data["say"], sticky=bool(data["steps"]))
        elif already and not data["steps"] and not data.get("sketch"):
            send("finish", None)  # the early bubble now ends like a normal one
    elif kind == "intro":  # a step of the welcome tour
        send("pin", True)  # the pill stays out while the tour points at it
        if data["rect"] and data["mark"]:
            mark_and_say(data["text"], data["label"], data["mark"], data["rect"])
        else:
            say(data["text"], data["label"], data["target"], sticky=True)
    elif kind == "intro_tab":
        send("open_tab", data)
    elif kind == "intro_end":
        send("pin", False)
        send("clear", "ink")
        send("finish", None)
    elif kind == "quick_menu":  # selected text: show the menu of what to do with it
        send("quick_menu", data)
    elif kind == "translate":
        send("labels", [{"x": dip(r[0]), "y": dip(r[1]), "w": dip(r[2] - r[0]), "h": dip(r[3] - r[1]), "text": text}
                        for r, text in data])
        chat("dim", f"Translated {len(data)} piece{'s' if len(data) != 1 else ''} of text on your screen. Esc hides them.")
    elif kind == "step":
        i, n, st, rect = data
        label = st["label"] or None
        if n > 1:
            label = f"{i + 1}. {label}" if label else f"Step {i + 1}"
        mark_and_say(st["say"] or st["label"] or "Here.", label, st["mark"], rect)
    elif kind == "type":  # dictation: paste into whatever app has focus
        hands.type_text(data)
        send("state", bus.rest_state())
        chat("dim", f"Typed: {data}")
    elif kind == "done":
        send("finish", None)
    elif kind == "act_preview":
        act, rect, confirm = data
        send("clear", "ink")
        hint = ("Press Enter to do this, Esc to stop" if confirm else "Doing this now" if confirm is None
                else "Doing this now. Esc or a mouse move stops me")
        mark_and_say(act["say"] or replies.describe(act) + ".", hint, "box" if act["action"] == "type" else "circle", rect)
        send("state", "acting")
        chat("dim", f"Next: {replies.describe(act)}")
    elif kind == "teach_step":  # teach mode: show the step, then it's the user's turn
        n, step = data
        send("clear", "ink")
        mark_and_say(step["say"], f"Step {n}: your turn", step["mark"], step["rect"])
        send("state", "teaching")
        chat("dim", f"Step {n}: {step['say']}")
    elif kind == "teach_end":
        ending, done = data
        send("clear", "ink")
        send("state", bus.rest_state())
        if ending:
            say(ending)
            chat("pointy", ending + (f" ({len(done)} step{'s' if len(done) != 1 else ''} done)" if done else ""))
        else:
            send("finish", None)
    elif kind == "reminders":  # one was set or changed: the Memory & reminders tab shows it
        memory_lists()
    elif kind == "memory":
        added, removed = data
        memory_lists()
        for t in added:
            chat("dim", f"Remembered: {t}")
        for t in removed:
            chat("dim", f"Forgot: {t}")
    elif kind == "act_clear":
        send("clear", "ink")
    elif kind == "act_end":
        summary, done = data
        send("clear", "ink")
        send("state", bus.rest_state())
        say(summary)
        chat("pointy", summary + "".join(f"\n{i}. {d}" for i, d in enumerate(done, 1)))
    elif kind == "reminder":  # due (and spoken): stays up until dismissed
        say(data, "Reminder", sticky=True)
        chat("pointy", data)
        memory_lists()
    elif kind == "notice":  # app messages: bubble + chat, never spoken
        say(data)
        chat("dim", data)
    elif kind == "log":
        chat("you" if data[0] == "You" else "pointy", data[1])
    elif kind == "escape":
        intro.stop()
        bus.cancel.set()  # stops a question that's still thinking, or an answer being presented
        send("escape", None)
        mouth.stop_speaking()
    else:
        log.warning("unknown UI event %r", kind)


# ---------- commands from the UI ----------
def settings_form():
    return {**{k: cfg[k] for k in config.DEFAULTS}, "voice": mouth.voice_label(cfg["voice"]),
            "key": config.api_key(cfg["url"]), "privacy": config.privacy_note(cfg["url"]),
            "fast_key": config.api_key(cfg["fast_url"]), "fast_privacy": config.privacy_note(cfg["fast_url"])}


def draft(form):
    d = config.validate({**cfg, **form, "voice": mouth.voice_id(form.get("voice", ""))})  # keys the form lacks stay as they are
    return d, str(form.get("key", "")).strip(), str(form.get("fast_key", "")).strip()


def server(form, fast):
    """The server a Settings button is about: the main one, or the Fast mode one (with the key as typed)."""
    d, key, fast_key = draft(form)
    if fast:
        return {"url": d["fast_url"], "model": d["fast_model"], "key": fast_key}
    return {**d, "key": key}


def in_background(label, fn):
    send("note", label)
    def run():
        try:
            send("note", fn())
        except Exception as e:
            send("note", f"Failed: {e}")
    threading.Thread(target=run, daemon=True, name="settings").start()


def save_settings(form):
    d, key, fast_key = draft(form)
    try:
        keys = {}  # url -> key; one server used for both keeps whichever key was typed
        for url, k in ((d["url"], key), (d["fast_url"], fast_key)):
            keys[url] = k or keys.get(url, "")
        for url, k in keys.items():
            if k:
                keyring.set_password(config.APP, url, k)
            elif config.api_key(url):
                keyring.delete_password(config.APP, url)
    except Exception as e:
        log.exception("couldn't store API key")
        return send("note", f"Couldn't store the API key: {e}")
    speech_on = d["speech"] and (not cfg["speech"] or d["whisper"] != cfg["whisper"])  # or a new speech model
    cfg.update(d)
    if speech_on:  # just turned on: download and load the speech models now, not on the first question
        threading.Thread(target=ears.whisper, daemon=True, name="warmup").start()
    try:
        config.save_config()
    except OSError as e:
        log.exception("couldn't save settings")
        return send("note", f"Couldn't save settings: {e}")
    send("settings", settings_form())
    send("note", "Saved.")


def finish_setup(msg):
    """The first-start questions are answered: save them, then load (and download) only what was agreed to."""
    cfg.update(speech=bool(msg.get("speech")), autostart=bool(msg.get("autostart")), setup_done=True)
    if not msg.get("natural_voice") and mouth.is_natural(cfg["voice"]):  # Windows' own voice: nothing to download
        cfg["voice"] = next(iter(mouth.installed_voices()), "")
    if not msg.get("tour"):
        cfg["intro_done"] = True
    try:
        config.save_config()
    except OSError:
        log.exception("couldn't save settings")
    send("settings", settings_form())
    log.info("setup: speech %s, voice %r, start with Windows %s, tour %s",
             cfg["speech"], cfg["voice"], cfg["autostart"], not cfg["intro_done"])
    warm_up()
    if not cfg["intro_done"]:
        threading.Timer(1.0, intro.start).start()


def warm_up():
    """Load what can be loaded ahead of time, so the first question is quick. Only after the first-start setup,
    so nothing is downloaded before the user has agreed to it."""
    jobs = [(mouth.speaker.warm_up, "speech-warmup"), (hands.start_apps, "apps-warmup")]  # so "open" is instant
    if cfg["speech"]:
        jobs += [(ears.whisper, "warmup"), (ears.preview_model, "preview-warmup")]
    for target, name in jobs:
        threading.Thread(target=target, daemon=True, name=name).start()


def toggle_pause():
    if bus.paused.is_set():
        bus.paused.clear()
    else:
        bus.paused.set()
        if ears.mic.recording.is_set():  # drop a recording in progress
            ears.mic.stop()
    send("paused", bus.paused.is_set())
    send("state", bus.rest_state())


def command(msg):
    c = msg.get("cmd")
    if c == "ask":
        text = str(msg.get("text", "")).strip()
        if text:
            bus.jobs.put(("text", text))
    elif c == "clear":  # a fresh conversation, and the saved chat log is wiped
        bus.jobs.put(("clear", None))
        history.clear()
    elif c == "quick":  # a choice from the quick-actions menu on selected text
        bus.jobs.put(("quick", (str(msg.get("action", "")), str(msg.get("text", "")))))
    elif c == "save":
        save_settings(msg["form"])
    elif c == "url_info":
        url = str(msg.get("url", "")).strip()
        send("url_info", {"key": config.api_key(url), "privacy": config.privacy_note(url), "fast": bool(msg.get("fast"))})
    elif c == "models":
        s = server(msg["form"], msg.get("fast"))
        def fetch():
            ids = llm.list_models(s)
            send("models", {"ids": ids, "fast": bool(msg.get("fast"))})
            return f"Found {len(ids)} models."
        in_background("Loading models…", fetch)
    elif c == "test":
        s = server(msg["form"], msg.get("fast"))
        def test():
            t = time.perf_counter()
            reply = llm.chat({"model": s["model"], "max_tokens": 20,
                              "messages": [{"role": "user", "content": "Reply with just: hello!"}]}, s).strip()[:80]
            return f"Connected in {time.perf_counter() - t:.1f} s. {s['model']} says: {reply}"
        in_background("Testing…", test)
    elif c == "stop":  # the answer card was closed: stop reading it out, the same as Esc
        bus.ui.put(("escape", None))
    elif c == "fix_creation":  # a page Pointy built crashed on opening: the UI asks for one fix
        cid, html, error = str(msg.get("id", "")), str(msg.get("html", "")), str(msg.get("error", ""))
        def fix():
            bus.ui.put(("notice_quiet", "That page hit an error. Fixing it..."))
            try:
                fixed = brain.fix_page(html, error)
            except Exception as e:
                fixed = None
                log.info("couldn't fix the page: %s", e)
            if fixed:
                bus.ui.put(("creation_fixed", {"id": cid, "html": fixed}))
            else:
                bus.ui.put(("notice_quiet", "I couldn't fix that page. Try asking again, a bit more simply."))
        threading.Thread(target=fix, daemon=True, name="fix-page").start()
    elif c == "preview_voice":
        d, *_ = draft(msg["form"])
        mouth.speak(f"Hi, I'm {config.APP}. This is how I sound.", voice=d["voice"], rate=d["rate"])
    elif c == "forget":
        memory.remember([], [msg["id"]])
        memory_lists()
    elif c == "forget_all":
        memory.forget_all()
        memory_lists()
    elif c == "delete_note":
        notes.remove([msg["id"]])
        memory_lists()
    elif c == "cancel_reminder":
        reminders.cancel([msg["id"]])
        memory_lists()
    elif c == "memory":
        memory_lists()
    elif c == "link":
        action, _ = links.get(str(msg.get("id")), (None, ""))
        if action:
            action()
    elif c == "pause":
        toggle_pause()
    elif c == "meter":  # the Settings tab with the mic meter opened or closed
        meter["on"] = bool(msg.get("on"))
    elif c == "setup":  # the first-start window's answers
        finish_setup(msg)
    elif c == "intro":  # "Show the intro" in the tray or Settings
        intro.start()
    elif c == "quit":
        bus.ui.put(("quit", None))


def read_commands():
    for line in sys.stdin:
        try:
            command(json.loads(line))
        except Exception:
            log.exception("command failed: %s", line[:200])
    bus.ui.put(("quit", None))  # the UI closed


def hello():
    send("hello", {
        "settings": settings_form(), "hotkeys": list(config.HOTKEYS), "providers": config.PROVIDERS,
        "whisper": config.WHISPER_SIZES, "rate_range": config.RATE_RANGE, "explain_key": EXPLAIN_KEY,
        "paused": bus.paused.is_set(), "history": history.recent()})
    memory_lists()
    threading.Thread(target=lambda: send("voices", mouth.voice_choices()), daemon=True, name="voices").start()


# ---------- the loop ----------
def watch_mic():
    """Every few seconds: is the microphone still there (or one plugged in)? On its own thread, because a rescan
    re-opens the audio system and must not hold up the windows."""
    while True:
        time.sleep(3)
        try:
            ears.mic.ensure(can_rescan=not mouth.speaker.busy)  # a rescan would cut off speech
        except Exception:
            log.exception("microphone check failed")


def glance():
    """What the pill shows when idle: a watch, or the next reminder within 12 hours."""
    upcoming = sorted(reminders.load(), key=lambda r: r["due"])
    nxt = upcoming[0] if upcoming and upcoming[0]["due"] - time.time() < 12 * 3600 else None
    return {"watching": bus.watching["until"], "hotkey": cfg["hotkey"], "meeting": meeting.status(),
            "follow_up": time.monotonic() < bus.follow_up["until"],
            "reminder": {"when": reminders.clock(nxt["due"]), "text": nxt["text"]} if nxt else None}


def run():
    last = {"level": None, "glance": None, "full": None, "slow": 0.0}
    while True:
        try:
            kind, data = bus.ui.get(timeout=1 / 60)
            while True:
                if kind == "quit":
                    return
                try:
                    handle(kind, data)
                except Exception:
                    log.exception("handling %r failed", kind)
                kind, data = bus.ui.get_nowait()
        except queue.Empty:
            pass
        now = time.monotonic()
        if ears.mic.recording.is_set() and ears.mic.mode == "ask":  # the mouse path, for circle-to-ask
            p = win32.cursor_pos()
            s = hotkeys.stroke
            if not s or abs(p[0] - s[-1][0]) + abs(p[1] - s[-1][1]) > 3:
                s.append(p)
        # The level only matters while recording (the halo) or with the Settings meter showing; otherwise one
        # zero, then nothing, instead of up to 60 messages a second to every window.
        live = ears.mic.recording.is_set() or meter["on"]
        level = (round(ears.mic.level, 2), round(ears.mic.input_level, 2)) if live else (0.0, 0.0)
        if level != last["level"]:
            last["level"] = level
            send("level", level)
        if now - last["slow"] > 0.5:
            last["slow"] = now
            pagetext.note_foreground()
            full = win32.foreground_fullscreen()
            if full != last["full"]:  # hide over fullscreen games and videos
                last["full"] = full
                send("fullscreen", full)
            g = glance()
            if g != last["glance"]:
                last["glance"] = g
                send("glance", g)


def main():
    global _out
    config.setup_logging()
    # stdout carries the messages; anything else that prints goes to stderr instead
    _out = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr
    sys.stdin.reconfigure(encoding="utf-8")
    signal.signal(signal.SIGINT, lambda *_: bus.ui.put(("quit", None)))  # Ctrl+C in the terminal
    s = brain.settings()
    log.info("starting; brain %s at %s%s", s["model"], s["url"], " (fast mode)" if cfg["fast"] else "")
    hello()
    threading.Thread(target=read_commands, daemon=True, name="commands").start()
    listener = keyboard.Listener(on_press=hotkeys.on_press, on_release=hotkeys.on_release, daemon=True,
                                 win32_event_filter=lambda msg, data: hotkeys.key_filter(listener, msg, data))
    listener.start()
    conversation.start_worker()
    for target, name in ((reminders.loop, "reminders"), (clips.watch, "clipboard"), (hotkeys.wake_word, "wake-word"), (watch_mic, "mic")):
        threading.Thread(target=target, daemon=True, name=name).start()
    brain.prewarm(force=True)
    if cfg["setup_done"]:  # otherwise the first-start window asks first, and finish_setup() carries on
        warm_up()
        if not cfg["intro_done"]:  # the welcome tour, once the windows have settled
            threading.Timer(2.5, intro.start).start()
    try:
        run()
    finally:
        mouth.stop_speaking()
        log.info("quit")
        logging.shutdown()
        os._exit(0)  # don't wait on helper threads stuck in audio, keyboard-hook or network calls
