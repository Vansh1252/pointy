"""Starting Pointy: builds the windows, routes UI events, and runs the 60 fps frame loop."""
import logging
import os
import signal
import threading
import time
import tkinter as tk

from pynput import keyboard

from . import brain
from . import buddy
from . import bus
from . import config
from . import conversation
from . import ears
from . import hands
from . import hotkeys
from . import marks
from . import mouth
from . import notch
from . import pagetext
from . import replies
from . import sketches
from . import trayicon
from . import win32
from .config import cfg

log = logging.getLogger("pointy")
fullscreen = [False]


def main():
    config.setup_logging()
    if not win32.claim_single_instance():
        log.info("Pointy is already running; asked it to open its notch")
        return
    log.info("starting; brain %s at %s", cfg["model"], cfg["url"])
    root = tk.Tk()
    # Ctrl+C in the terminal: Tk swallows KeyboardInterrupt inside its callbacks, so ask the UI loop to quit instead.
    signal.signal(signal.SIGINT, lambda *_: bus.ui.put(("quit", None)))
    root.report_callback_exception = lambda *exc: (bus.ui.put(("quit", None)) if issubclass(exc[0], KeyboardInterrupt)
                                                   else log.error("UI callback failed", exc_info=exc))
    panel = notch.Notch(root)
    bud = buddy.Buddy(root, mic_level=lambda: ears.mic.level, show_idle=lambda: cfg["buddy"] and not fullscreen[0])
    ink = marks.Ink(root)
    stroke_ink = marks.Ink(root)  # the user's own circle while they ask
    sketch = sketches.Sketch(root)     # diagrams and charts Pointy draws to explain
    doodle = sketches.Sketch(root)     # freehand shapes and notes drawn straight on the screen
    canvases = (sketch, doodle)
    tray = trayicon.tray_icon()
    step_errors = [0]

    def mark_and_say(text, label, mark, rect):
        """Show `text` in the bubble. With a place on screen, fly there first and draw `mark` around it."""
        target = None
        if rect is not None and mark == "point":
            target = ((rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2)
        elif rect is not None and mark != "none":
            target = tuple(marks.ink_path(mark, rect)[0][0])  # where the pen starts
        bud.say(text, label, target, rate=cfg["rate"], paused=bus.paused.is_set(), sticky=True)
        if target is not None and mark not in ("point", "none"):
            ink.add(mark, rect, delay=bud.flight[4] if bud.flight else 0.0)  # draw once the arrow lands

    def handle(kind, data):
        if kind == "state":
            bud.set_state(data)
            panel.set_status(data)
            if data in ("idle", "paused"):
                stroke_ink.clear()
            if data in ("listening", "dictating"):
                for c in canvases:
                    c.fade()  # a new question clears the last drawings
            if data == "listening" and panel.passive:
                panel.collapse()
        elif kind == "reply":  # errors and other one-line replies
            ink.clear()
            stroke_ink.clear()
            for c in canvases:
                c.fade()
            bud.say(*data, rate=cfg["rate"], paused=bus.paused.is_set())
            panel.set_status(bus.rest_state())
            panel.write(config.APP, data[0] + "\n\n")
        elif kind == "sources":
            panel.write("dim", "Sources:\n" + "".join(f"  {line}\n" for line in data))
        elif kind == "notice_quiet":  # chat only, no bubble
            panel.write("dim", data + "\n")
        elif kind == "stroke":  # released: keep a real circle until the answer comes, drop a scribble
            if data is None:
                stroke_ink.clear()
        elif kind == "hearing":  # live words while the user is still speaking
            if ears.mic.recording.is_set():
                bud.say(data, "Hearing", rate=cfg["rate"], paused=bus.paused.is_set(), sticky=True)
        elif kind == "heard":  # the final words, until the answer replaces them
            bud.say(data, "Heard", rate=cfg["rate"], paused=bus.paused.is_set(), sticky=True)
        elif kind == "say_early":  # the answer's first line, while the model is still writing the rest
            bud.say(data, rate=cfg["rate"], paused=bus.paused.is_set(), sticky=True)
        elif kind == "sketch":
            sketch.start(data)
        elif kind == "sketch_part":  # this box is drawn while its sentence is spoken; the arrow holds the pen
            sketch.reveal(data["id"])
            bud.say(data["say"] or data["label"], data["label"], rate=cfg["rate"], paused=bus.paused.is_set(), sticky=True)
        elif kind == "task_start":
            job, folder = data
            panel.write("dim", f"Background task started: {job}\n")
            panel.write_link("Stop task", lambda: (bus.task_stop.set(), panel.write("dim", "Stopping the task...\n")))
            panel.set_pill_hint("Working on a task...")
        elif kind == "task_progress":
            panel.write("dim", f"  Task: {data}\n")
        elif kind == "task_done":
            job, folder, result = data
            panel.write(config.APP, f"{'Task done' if result['ok'] else 'Task ended'}: {result['summary']}\n")
            if result["files"]:
                panel.write("dim", "Files: " + ", ".join(result["files"]) + "\n")
            if folder:
                panel.write_link("Open folder", lambda: os.startfile(folder))
            panel.write("dim", "\n")
            panel.set_pill_hint("Task done: click to read" if result["ok"] else "Task ended: click to read")
            if not ears.mic.recording.is_set() and not mouth.speaker.busy:  # don't talk over the user or another answer
                mouth.speak("Your background task is done." if result["ok"] else "Your background task stopped.")
            bud.say(("Task done: " if result["ok"] else "Task ended: ") + result["summary"], paused=bus.paused.is_set())
        elif kind == "drawing":
            doodle.start_drawing(data)
        elif kind == "draw_part":  # one shape is drawn (with its sentence, if any); the arrow holds the pen
            piece_id, shape = data
            doodle.reveal(piece_id)
            if shape["say"]:
                bud.say(shape["say"], rate=cfg["rate"], paused=bus.paused.is_set(), sticky=True)
        elif kind == "drawing_done":
            doodle.linger(20)
        elif kind == "sketch_done":
            sketch.linger(20)
        elif kind == "answer":
            stroke_ink.clear()
            ink.clear()
            for c in canvases:
                c.clear()
            panel.set_status(bus.rest_state())
            panel.write(config.APP, replies.answer_text(data) + "\n\n")
            if len(data["details"]) > 280:  # a real written explanation: say it's there, don't pop it open
                panel.flag_unread()
            already = bud.bubble is not None and replies.same_line(bud.bubble.text, data["say"])
            if data["say"] and not already:
                bud.say(data["say"], rate=cfg["rate"], paused=bus.paused.is_set(), sticky=bool(data["steps"]))
            elif already and not data["steps"] and not data.get("sketch"):
                bud.finish()  # the early bubble now ends like a normal one
        elif kind == "step":
            i, n, st, rect = data
            label = st["label"] or None
            if n > 1:
                label = f"{i + 1}. {label}" if label else f"Step {i + 1}"
            mark_and_say(st["say"] or st["label"] or "Here.", label, st["mark"], rect)
        elif kind == "type":  # dictation: paste into whatever app has focus
            hands.type_text(root, data)
            panel.set_status(bus.rest_state())
            bud.set_state(bus.rest_state())
            panel.write("dim", f"Typed: {data}\n")
        elif kind == "done":
            bud.finish()
        elif kind == "act_preview":
            act, rect, confirm = data
            ink.clear()
            hint = "Press Enter to do this, Esc to stop" if confirm else "Doing this now. Esc or a mouse move stops me"
            mark_and_say(act["say"] or replies.describe(act) + ".", hint,
                         "box" if act["action"] == "type" else "circle", rect)
            bud.set_state("acting")
            panel.set_status("acting")
            panel.write("dim", f"Next: {replies.describe(act)}\n")
        elif kind == "memory":
            added, removed = data
            panel.refresh_memory()
            for t in added:
                panel.write("dim", f"Remembered: {t}\n")
            for t in removed:
                panel.write("dim", f"Forgot: {t}\n")
        elif kind == "act_clear":
            ink.clear()
        elif kind == "act_end":
            summary, done = data
            ink.clear()
            panel.set_status(bus.rest_state())
            bud.say(summary, rate=cfg["rate"], paused=bus.paused.is_set())
            panel.write(config.APP, summary + "\n" + "".join(f"  {i}. {d}\n" for i, d in enumerate(done, 1)) + "\n")
        elif kind == "notice":  # app messages: bubble + chat, never spoken
            bud.say(data, paused=bus.paused.is_set())
            panel.write("dim", data + "\n")
        elif kind == "log":
            panel.write(data[0], data[1] + "\n\n")
        elif kind == "escape":
            bus.cancel.set()  # stops a question that's still thinking, or an answer being presented
            bud.dismiss()
            ink.fade()
            for c in canvases:
                c.fade()
            mouth.stop_speaking()
            if panel.passive:
                panel.collapse()
        elif kind == "note":
            panel.note.config(text=data)
        elif kind == "models":
            panel.models.config(values=data)
        elif kind == "voices":
            panel.voices.config(values=data)
            if not cfg["voice"] and data:
                panel.v["voice"].set(data[0])
        elif kind == "open":
            panel.expand()

    def pump():
        while not bus.ui.empty():
            kind, data = bus.ui.get_nowait()
            if kind == "quit":
                root.destroy()
                return
            try:
                handle(kind, data)
            except Exception:
                log.exception("handling %r failed", kind)
        try:
            if ears.mic.recording.is_set() and ears.mic.mode == "ask":
                p = win32.cursor_pos()
                if not hotkeys.stroke or abs(p[0] - hotkeys.stroke[-1][0]) + abs(p[1] - hotkeys.stroke[-1][1]) > 3:
                    hotkeys.stroke.append(p)
                    if len(hotkeys.stroke) > 4:
                        stroke_ink.show_stroke(hotkeys.stroke)
            stroke_ink.step()
            if int(time.perf_counter() * 4) % 2 == 0:
                pagetext.note_foreground()
                full = win32.foreground_fullscreen()
                if full != fullscreen[0]:  # hide the notch over fullscreen games and videos
                    fullscreen[0] = full
                    root.withdraw() if full else root.deiconify()
            if win32.open_requested():  # someone launched Pointy again
                log.info("Pointy was launched again: opening the notch")
                if fullscreen[0]:
                    root.deiconify()
                panel.expand()
            pen = ink.pen() or next((p for c in canvases if (p := c.pen()) is not None), None)
            if pen is not None and bud.flight is None:
                bud.ride(pen)  # the arrow holds the pen while a mark is drawn
            if bud.bubble is None and ink.marks:
                ink.fade()     # the drawing leaves with the answer
            bud.step()
            ink.step()
            for c in canvases:
                c.step()
            panel.tick(time.perf_counter())
        except Exception:
            step_errors[0] += 1
            if step_errors[0] <= 5:  # don't flood the log at 60 fps
                log.exception("buddy frame failed")
        root.after(16, pump)

    def watch_mic():
        ears.mic.ensure()
        root.after(3000, watch_mic)

    watch_mic()
    listener = keyboard.Listener(on_press=hotkeys.on_press, on_release=hotkeys.on_release, daemon=True,
                                 win32_event_filter=lambda msg, data: hotkeys.key_filter(listener, msg, data))
    listener.start()
    conversation.start_worker()
    threading.Thread(target=ears.whisper, daemon=True, name="warmup").start()
    threading.Thread(target=ears.preview_model, daemon=True, name="preview-warmup").start()
    threading.Thread(target=mouth.speaker.warm_up, daemon=True, name="speech-warmup").start()
    brain.prewarm(force=True)
    pump()
    root.mainloop()
    tray.stop()
    mouth.stop_speaking()
    log.info("quit")
    logging.shutdown()
    os._exit(0)  # don't wait on helper threads stuck in audio, keyboard-hook or network calls
