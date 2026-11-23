"""The worker thread: turns a question into an answer and presents it (speech, steps, sketches),
runs act-for-you loops, and runs background tasks."""
from pathlib import Path
from urllib.parse import urlparse
import logging
import re
import threading
import time

import numpy as np

from . import brain
from . import bus
from . import chat
from . import config
from . import direct
from . import ears
from . import hands
from . import learn
from . import llm
from . import meeting
from . import memory
from . import mouth
from . import ocr
from . import pagetext
from . import prompts
from . import reminders
from . import replies
from . import screen
from . import skills
from . import tasks
from . import teach
from . import uia
from . import web
from . import win32
from .config import cfg

log = logging.getLogger("pointy")
MAX_ACTIONS = 12  # per task, so a confused model can't click around forever
LOAD_WAITS = 3  # a "stuck" right after an action is often a page still loading: look again this many times
WATCH_EVERY, WATCH_FOR = 8.0, 2 * 3600  # watch mode: seconds between looks, and when to give up
watching = bus.watching
early = {"text": None, "handle": None}  # the spoken line, if speaking already started while streaming
question = {"id": 0}  # which question is being answered: a cancelled one's late first line is dropped


def say_early(text, qid=None):
    """Called mid-stream: start speaking the answer's first line right away."""
    if bus.cancel.is_set() or (qid is not None and qid != question["id"]):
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


APPROVE_FOR = 60.0  # seconds to wait for Enter before giving up: meanwhile Enter and Esc belong to Pointy


def wait_for_go(cursor_at, confirm=True):
    """Ask mode (`confirm`): wait for Enter (go) or Esc (stop), for up to a minute. Auto mode: a 1.5 s window
    to stop it, by pressing Esc or simply moving the mouse."""
    if confirm:
        bus.approved.clear()
        bus.awaiting.set()
        t0 = time.monotonic()
        try:
            while not bus.approved.is_set():
                if bus.cancel.is_set() or time.monotonic() - t0 > APPROVE_FOR:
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


def needs_enter(act, first):
    """True: wait for Enter. False: auto mode's short chance to stop it. None: go straight ahead.
    Opening what the user just asked for ("open YouTube") goes straight ahead. Anything the model chose later,
    from what's on the screen (which a web page can try to steer), waits for Enter when it could do harm, even in
    auto mode: opening something, or typing and pressing keys in a terminal."""
    if act["action"] == "window" and act["text"].startswith("kill"):
        return True  # force closing loses unsaved work: always ask, even in auto mode
    if act["action"] in ("play", "setting", "file", "window"):  # a YouTube video, or the setting, file or window just named
        return None
    if act["action"] == "open":
        return None if first or act.get("from_skill") else True  # a saved step is one the user did or approved
    if act["action"] in ("type", "key", "paste") and win32.process_name(win32.user32.GetForegroundWindow()) in pagetext.TERMINALS:
        return True
    return bool(cfg["confirm_actions"])


def act_loop(task, reply, geom, plan=None, taught=False):
    """Do a task one action at a time: show it, wait for approval, do it, look again. `plan`: a saved skill's steps,
    done without the model while each step's control is on screen; the model takes over when one isn't."""
    done, steps, learned = [], [], True  # steps: what was done, as a skill; learned: every step can be done again
    plan = list(plan or [])

    def next_act():
        nonlocal plan
        if plan:
            got = skills.resolve(plan[0], bus.cancel)
            if got:
                plan.pop(0)
                act, rect = got
                act["rect"], act["from_skill"] = rect, True
                return act, geom
            plan = []  # the screen isn't what it was: the model works out the rest
        return run_cancellable(lambda: brain.ask_next(task, done))

    if plan:
        result = next_act()
        if result is None:
            bus.ui.put(("act_end", ("Stopped.", [])))
            return
        act, geom = result
    else:
        act = reply["act"]
    replies.play_not_search(act, task)
    bus.ui.put(("state", "acting"))
    if reply["say"] and not replies.same_line(early["text"], reply["say"]):
        mouth.speak(reply["say"])
    ending, waits, success, checks, acted = None, 0, False, 0, False  # acted: did more than open or play something
    for _ in range(MAX_ACTIONS):
        if bus.cancel.is_set():
            ending = "Stopped."
            break
        if act["action"] == "stuck" and done and waits < LOAD_WAITS:  # often just a page still loading: look again
            waits += 1
            time.sleep(2)
            result = run_cancellable(lambda: brain.ask_next(task, done))
            if result is None:
                ending = "Stopped."
                break
            act, geom = result
            log.info("next action, after waiting: %s %r", act["action"], act["label"] or act["text"])
            continue
        chat.fix(act, task)  # the person and words from the user's own sentence, not a small model's guess
        chat.enter_to_send(act, win32.window_title(win32.user32.GetForegroundWindow()))
        if act["action"] == "message":  # a fixed recipe, checked at every step, sent only on Enter
            ending, success = message(task, act)
            done.append(replies.describe(act))
            break
        if act["action"] == "done" and acted and checks < CHECKS:  # check it on screen before saying it's done
            checks += 1
            ok, said = finished(task, done)
            if bus.cancel.is_set():
                ending = "Stopped."
                break
            if not ok and checks < CHECKS:  # not done yet: carry on, knowing what's missing
                done.append(f"Checked the screen: not finished yet. {said}")
                result = next_act()
                if result is None:
                    ending = "Stopped."
                    break
                act, geom = result
                continue
            if not ok:
                ending = f"I don't think that worked. {said}".strip()
                break
            act["say"] = act["say"] or said
        if act["action"] in ("done", "stuck", "none"):
            ending = act["say"] or ("Done." if act["action"] == "done" else
                                    "I'm not sure how to go on from here. Can you take it from here?")
            success = act["action"] == "done"
            break
        if done and done[-1].startswith(replies.describe(act)) and not act.get("from_skill"):  # same action again: the last one changed nothing
            ending = f"I already did \"{done[-1]}\" and nothing changed, so I stopped there."
            break
        rect = act.get("rect") or uia.locate(act["box"], geom, act["label"])  # picked from the list: exact
        if act["action"] in prompts.POINTER_ACTIONS and rect is None:
            ending = f"I can't see where to {replies.describe(act).lower()}."
            break
        confirm = needs_enter(act, first=not done)
        bus.ui.put(("act_preview", (act, rect, confirm)))
        line = act["say"] + (" Press Enter to go ahead." if confirm else "")  # the hint on screen is easy to miss
        if line.strip():
            mouth.speak(line.strip())
        if confirm is not None and not wait_for_go(win32.cursor_pos(), confirm):
            ending = "Stopped."
            break
        bus.ui.put(("act_clear", None))
        time.sleep(0.15)
        before = look() if act["action"] in prompts.POINTER_ACTIONS else None
        try:
            played = hands.perform(act, rect)
        except RuntimeError as e:  # e.g. a password box, or nothing to open: end the task properly, saying why
            ending = str(e)
            break
        done.append(replies.describe(act))
        log.info("did: %s", done[-1] if act["action"] != "type" else f"type {len(act['text'])} characters")
        step = skills.step_of(act)
        learned = learned and step is not None
        steps.append(step)
        acted = acted or act["action"] not in ("open", "play")
        if act["action"] == "play":  # the video opens playing: nothing left to do, and no slow look at the screen
            ending = f"Playing {played}." if played else f"I couldn't find \"{act['text']}\", so I opened YouTube's results for it."
            success = bool(played)
            break
        if act.get("direct"):  # a plain command, done: nothing to look at or work out next
            ending, success, learned = played or "Done.", True, False  # a setting says what it is now
            break
        if act.get("from_skill") and not plan:  # the saved skill's last step is done: did it still work?
            time.sleep(1.5)
            ok, said = finished(task, done) if acted and not taught else (True, "")  # their own routine: no second-guessing
            if ok:
                ending, success = "Done, the same way as last time.", True
                break
            skills.forget(task)  # the app has changed: work it out again, and save the new way
            done.append(f"Checked the screen: not finished yet. {said}")
        else:
            time.sleep(1.5)  # let the app react before looking again
        if before is not None and not done[-1].startswith("Checked") and screen.same_screen(before, look() or ""):
            # the click did nothing visible: the model sees that, instead of assuming it worked
            done[-1] += " (the screen looked the same afterwards)"
        result = next_act()
        if result is None:
            ending = "Stopped."
            break
        act, geom = result
        log.info("next action: %s %r", act["action"], act["label"] or act["text"])
    else:
        ending = f"I stopped after {MAX_ACTIONS} actions. Tell me if you want me to keep going."
    if success and learned and steps and not taught:  # what they showed Pointy is never replaced by a guess
        skills.save(task, steps)  # next time: no model, unless the screen has changed
    n = sum(not d.startswith("Checked") for d in done)
    summary = ending + (f" ({n} action{'s' if n != 1 else ''})" if n else "")
    bus.remember_turn({"role": "assistant", "content": "Actions: " + "; ".join(done) + ". " + ending})
    mouth.speak(ending)
    bus.ui.put(("act_end", (summary, done)))


def message(task, act):
    """Send act["text"] to the person act["label"] in a chat app. Returns (what to say, whether it was sent)."""
    person, text = act["label"].strip(), act["text"].strip()
    if not person or not text:
        return "Who should I send it to, and what should it say?", False
    app = chat.app_for(task, person, win32.window_title(win32.user32.GetForegroundWindow()))
    if not app:
        return f"Which app should I use to message {person}? Say \"on WhatsApp\", for example.", False
    name = chat.APPS[app][0]
    mouth.speak(f"Opening {person}'s chat on {name}.")

    def confirm(shown):  # the name as the app shows it: a misheard name may have matched someone similar
        bus.ui.put(("notice", f"Press Enter to send it to {shown}, or Esc to leave it unsent."))
        mouth.speak(f"Press Enter to send it to {shown}.")
        return wait_for_go(win32.cursor_pos(), confirm=True)  # always: a message to a person can't be taken back
    try:
        return chat.send(app, person, text, confirm, bus.cancel)
    except RuntimeError as e:
        return str(e), False


CHECKS = 2  # looks at the screen to confirm a task is done: one more go after the first "not yet"


def finished(task, done):
    """Does the screen show the task is done? (yes, what the model sees). Can't check (a private app in front, the
    model unreachable): yes, so it ends as before rather than failing a task that worked."""
    try:
        return run_cancellable(lambda: brain.verify(task, done)) or (True, "")
    except Exception as e:
        log.warning("couldn't check the task was done: %s", e)
        return True, ""


def look():
    """A screenshot to compare with after an action, or None (a private app is in front)."""
    try:
        return screen.screenshot()[0]
    except Exception:
        return None


def run_cancellable(fn, stop=None):
    """Run fn on a helper thread; return None as soon as Esc cancels (the helper's late result is dropped).
    `stop` is set on cancel, so a streaming request can hang up and the model server stops writing."""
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
            if stop is not None:
                stop.set()
            return None
    if "err" in box:
        raise box["err"]
    return box["ok"]


def answer(text, region=None, extra="", read_page=True, may_act=True):
    """Answer a question about the screen. read_page=False when the text to work on is already given
    (selected text), so words like "summarise" don't also copy the whole page."""
    bus.ui.put(("log", ("You", text)))
    bus.ui.put(("state", "thinking"))
    if region:
        log.info("asked about a circled area %s", tuple(round(v) for v in region))
    early["text"] = early["handle"] = None
    question["id"] += 1
    qid, stop = question["id"], threading.Event()
    plain = may_act and not region and not extra  # the user's own words, about nothing in particular on screen
    showing = learn.wants(text) if plain else None
    if showing is not None:  # "watch me open my mail": the user does it, Pointy learns it
        learn.record(showing)
        return
    taught = plain and skills.taught(text)  # something they showed Pointy wins over a plain command of the same words
    got = direct.reply(text) if plain and not taught else None
    if may_act and not extra and not taught and ocr.WANTS.match(direct.clean(text)):  # "copy the text from this image"
        bus.ui.put(("state", "thinking"))
        got = {"say": ocr.copy(region)}
    if got:  # the time, a sum, a note, a reminder or a routine: no need to ask the model
        log.info("answered %r directly, without the model", text)
        reminder = got.get("remind")
        if reminder:
            reminders.add(reminder["text"], reminder["due"], **{k: reminder[k] for k in ("repeat", "at", "do") if k in reminder})
        if reminder or got.get("lists"):
            bus.ui.put(("reminders", None))  # the Memory & reminders tab shows it
        reply = replies.plain(got["say"], got.get("details", ""))
        bus.remember_turn({"role": "user", "content": text}, {"role": "assistant", "content": replies.answer_text(reply)})
        present(reply, None)
        return
    now = direct.act(text) if plain and not taught else None
    if now:  # a plain command: no need to ask the model
        log.info("doing %r directly, without the model: %s", text, replies.describe(now))
        bus.remember_turn({"role": "user", "content": text})
        act_loop(text, {"say": "", "act": now}, screen.mouse_monitor())
        return
    plan = skills.find(text) if plain else None
    if plan:  # done this before: do it again the same way, without asking the model
        log.info("doing %r from a saved skill (%d steps), without the model", text, len(plan))
        bus.remember_turn({"role": "user", "content": text})
        act_loop(text, {"say": "On it, the way you showed me." if taught else "On it, the same way as last time.",
                        "act": None}, None, plan=plan, taught=taught)
        return
    on_say = lambda line: say_early(line, qid)  # noqa: E731
    extra += meeting.note_for(text)  # "summarise the meeting", "what are my action items"
    result = run_cancellable(lambda: brain.ask(text, list(bus.history), region, extra=extra, on_say=on_say, stop=stop,
                                                  read_page=read_page), stop)
    if result is None:
        bus.ui.put(("state", bus.rest_state()))
        return
    reply, geom = result
    replies.only_what_was_asked(reply, text, may_act)  # before searching: an action rules out a web lookup
    if reply.get("search"):
        query, found = reply["search"], None
        if cfg["web_search"]:
            log.info("searching the web for %r", query)
            bus.ui.put(("state", "searching"))
            bus.ui.put(("notice_quiet", f"Searching the web for \"{query}\"..."))
            try:
                found = run_cancellable(lambda: web.search_context(query))
            except Exception as e:
                log.exception("web search failed")
                bus.ui.put(("notice_quiet", f"Web search didn't work: {e}"))
        if bus.cancel.is_set():
            bus.ui.put(("state", bus.rest_state()))
            return
        # Ask again: with the results, or (search off, failed or empty) told to answer without them, so the
        # user never gets just "Let me look that up."
        bus.ui.put(("state", "thinking"))
        note = (found["note"] + "\n(You already searched; set \"search\" to \"\" now.)" if found else
                "\n\n(A web search isn't possible right now. Answer from what you know and what's on the screen, "
                "say if it might be out of date, and set \"search\" to \"\".)")
        early["text"] = early["handle"] = None
        result = run_cancellable(lambda: brain.ask(text, list(bus.history), region, extra=extra + note, reuse_page=True,
                                                   on_say=on_say, stop=stop), stop)
        if result is None:
            bus.ui.put(("state", bus.rest_state()))
            return
        reply, geom = result
        reply["search"] = ""
        replies.only_what_was_asked(reply, text, may_act)
        if found:
            sources = [f"{i}. {r['title']} ({urlparse(r['url']).netloc})" for i, r in enumerate(found["results"][:3], 1)]
            bus.ui.put(("sources", sources))
    if reply.get("remember") or reply.get("forget"):
        added, removed = memory.remember(reply.get("remember", []), reply.get("forget", []))
        if added or removed:
            log.info("memory: added %s, removed %s", added, removed)
            bus.ui.put(("memory", (added, removed)))
    bus.remember_turn({"role": "user", "content": text}, {"role": "assistant", "content": replies.answer_text(reply)})
    if reply.get("watch"):
        watch(reply["watch"])
    reminders_and_clipboard(reply)
    if reply.get("task"):
        bus.task_jobs.put(reply["task"])
        if bus.task_running.is_set():
            bus.ui.put(("notice_quiet", "Another background task is running; this one starts when it's done."))
    replies.sketch_asked(reply, text)  # asked for a chart or a picture, got circles with words in them
    if may_act and replies.wants_page_change(text, reply, bus.last_page, time.monotonic()):
        log.info("changing the page just made (%r) as asked", bus.last_page.get("title"))
        reply.update(make=text, edit=True, steps=[], act=replies.parse_act(None))
    elif may_act and replies.wants_make(text, reply):  # asked to make it, but the reply was cut off or refused
        log.info("asked to make something but the reply makes nothing: making it anyway")
        reply.update(make=text, say="Here it comes.", steps=[], sketch=None)
    if may_act and replies.wants_action(text, reply):  # asked to do it, but the reply only pointed or talked
        log.info("asked to do something but the reply does nothing: asking for the action itself")
        bus.ui.put(("state", "thinking"))
        result = run_cancellable(lambda: brain.ask_next(text, []))
        if result is None:
            bus.ui.put(("state", bus.rest_state()))
            return
        act, now = result
        if act["action"] in prompts.ACTIONS:
            reply["act"], reply["steps"], geom = act, [], now
    if (reply.get("act") or {}).get("action") in prompts.ACTIONS:
        act_loop(text, reply, geom)
    elif teach.wants(text, reply):
        teach.run(text, reply, geom, say_once)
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
    bus.ui.put(("state", bus.rest_state()))  # the wait is over: no "thinking" on screen after it
    if bus.cancel.is_set():
        return None
    if "ok" not in box:
        bus.ui.put(("notice_quiet", f"I couldn't draw {sk['title']} this time. Try asking again."))
        return None
    sk = {**sk, "picture": box["ok"]}
    bus.ui.put(("sketch", sk))
    return sk


def make_title(what):
    """A short name from the model's description: "I'll create a 3D solar system where..." -> "3D solar system"."""
    t = re.split(r"[.:;,]| where | that | with | which ", what, maxsplit=1)[0]
    t = re.sub(r"^(i'?ll|i will|let me|let's|here'?s|here is)?\s*(create|build|make|show|draw)?\s*(you\s+)?(an?|the)\s+",
               "", t.strip(), flags=re.I)
    return (t[:1].upper() + t[1:])[:60] or "Something new"


# A step's name counts once its line is finished, so a half-written "// Step: The" never shows.
BUILD_STEP = re.compile(r"(?://|/\*)\s*Step\s*\d*\s*[:.-]\s*([^\n*]{2,50}?)\s*(?:\*/|\n)", re.I)
PAGE_START = re.compile(r"<!doctype html|<html", re.I)
BUILD_EVERY = 0.25  # seconds between progress updates: enough to look live, few enough not to flood the UI


def build_progress(title, text, done=False):
    """A page being written: its steps so far (for the card) and the page so far (the UI runs each step as soon
    as it's complete, so the user watches it appear)."""
    steps = [m.strip(" -:") for m in BUILD_STEP.findall(text)]
    start = PAGE_START.search(text)  # models often open with ```html or a sentence: that isn't the page
    return {"title": title, "steps": steps, "html": text[start.start():] if start else "", "chars": len(text), "done": done}


def make(what, intro, page=None):
    """Build the page while the intro is spoken, then open it in its own window (see ui/main.js).
    The answer card shows it being written: its steps ticking off and the code going in.
    page: the last page Pointy made, to change as `what` asks ("fewer stars"); the new one replaces its window."""
    box, title, last = {}, (page or {}).get("title") or make_title(what), [0.0]
    extra = {"replace": True} if page else {}
    def progress(text):
        if time.monotonic() - last[0] >= BUILD_EVERY and not bus.cancel.is_set():
            last[0] = time.monotonic()
            bus.ui.put(("build", {**build_progress(title, text), **extra}))
    def fetch():
        try:
            box["ok"] = (brain.edit_page(page["html"], what, stop=bus.cancel, on_text=progress) if page else
                         brain.make_page(what, stop=bus.cancel, on_text=progress))
        except Exception:
            log.exception("couldn't make %r", what[:60])
    bus.ui.put(("build", {**build_progress(title, ""), **extra}))
    t = threading.Thread(target=fetch, daemon=True, name="make")
    t.start()
    say_once(intro)
    if t.is_alive():
        bus.ui.put(("state", "thinking"))
        bus.ui.put(("notice_quiet", "Building it..." if cfg["fast"] else
                    "Building it... (3D scenes come out much better with Fast mode on)"))
    run_cancellable(t.join)
    bus.ui.put(("state", bus.rest_state()))  # the wait is over: no "thinking" on screen after it
    if bus.cancel.is_set():
        return
    if not box.get("ok"):
        bus.ui.put(("build", {**build_progress(title, ""), "failed": True}))
        bus.ui.put(("notice_quiet", "I couldn't build that this time. Try asking again, a bit more simply."))
        return
    bus.ui.put(("build", {**build_progress(title, box["ok"], done=True), **extra}))
    bus.ui.put(("creation", {"title": title, "html": box["ok"], **extra}))
    bus.last_page.update(title=title, html=box["ok"], at=time.monotonic())


def present(reply, geom):
    """Speak the intro, then show and speak each step in turn. The UI thread does the drawing."""
    steps = reply["steps"]
    bus.ui.put(("answer", reply))
    if reply.get("confetti"):
        bus.ui.put(("confetti", None))
    if reply.get("translate"):  # laid over the original text, until Esc or the next question
        bus.ui.put(("translate", [(replies.to_rect(t["box"], geom), t["text"]) for t in reply["translate"]]))
    sk = reply.get("sketch")
    if reply.get("make"):
        make(reply["make"], reply["say"], bus.last_page if reply.get("edit") else None)  # speaks the intro meanwhile
        sk = None  # the live page replaces any sketch
    elif sk and sk["kind"] == "picture":
        sk = picture(sk, reply["say"])  # speaks the intro while the drawing is made
    else:
        if sk:
            bus.ui.put(("sketch", sk))
        say_once(reply["say"])
    if sk and sk["kind"] in prompts.NODE_KINDS:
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
    for i, part in enumerate(replies.spoken_parts(reply.get("details") or "")):  # the whole written answer, read out
        if bus.cancel.is_set():
            return
        bus.ui.put(("explain_part", i))  # the card highlights the paragraph being read
        say_once(part)
    for i, st in enumerate(steps):
        if bus.cancel.is_set():
            return
        rect = uia.locate(st["box"], geom, st["label"]) if st["mark"] != "none" else None
        bus.ui.put(("step", (i, len(steps), st, rect)))
        say_once(st["say"])
        if not st["say"]:
            time.sleep(1.2)  # give a silent mark a moment on screen
    if not bus.cancel.is_set():
        bus.ui.put(("done", None))


def reminders_and_clipboard(reply):
    """Set or cancel reminders, and put finished text on the clipboard, as the answer asks."""
    r = reply.get("remind")
    if r:
        due = reminders.when(r["minutes"], r["at"])
        if due:
            reminders.add(r["text"], due)
            bus.ui.put(("notice_quiet", f"Reminder set for {reminders.clock(due)}: {r['text']}"))
    if reply.get("cancel_reminders"):
        for gone in reminders.cancel(reply["cancel_reminders"]):
            bus.ui.put(("notice_quiet", f"Cancelled the reminder: {gone['text']}"))
    if reply.get("clipboard"):
        win32.set_clipboard_text(reply["clipboard"])
        bus.ui.put(("notice_quiet", f"Copied to your clipboard ({len(reply['clipboard'])} characters). Paste it with Ctrl+V."))


NOTHING_HEARD = ("I didn't hear anything. Speak while you hold the keys, and check the microphone meter "
                 "in Settings moves when you talk.")
NOT_UNDERSTOOD = "I heard you but couldn't make out the words. Try again a little closer to the microphone."


NOISE = {"thank you", "thanks for watching", "thank you for watching", "you", "bye", "okay", "ok", "hmm", "so"}


def is_follow_up(text):
    """Whether what was heard right after an answer is a real follow-up, not the room: Whisper turns noise into
    "Thank you." and the like, and a real question has at least two words."""
    t = text.lower().strip(" .!?,")
    return len(t.split()) >= 2 and t not in NOISE


selection = {"text": "", "at": 0.0}  # what was selected when the quick-actions key was pressed
SELECTION_KEEP = 600  # seconds the quick menu can still act on it
# Quick actions on selected text: what each one asks. Written so the question's own words pick the right
# answer fields (the clipboard ones mention the clipboard), with no page words, so the page isn't read too.
QUICK = {
    "explain": "What does the selected text mean?",
    "summarise": "Summarise the selected text: the gist out loud, the key points written down.",
    "translate": "Translate the selected text into English (if it's already English, explain it simply instead).",
    "rewrite": "Rewrite the selected text so it reads clearly and naturally, same meaning and language, "
               "and put the new version on my clipboard.",
    "reply": "Write a short, friendly reply to the selected message, ready to send, and put it on my clipboard.",
}


def explain_selection():
    """The quick-actions key: copy what's selected and offer what to do with it (the menu sends a "quick" job)."""
    bus.ui.put(("state", "thinking"))
    text = pagetext.read_selection()
    bus.ui.put(("state", bus.rest_state()))
    if not text:  # nothing selected: a box to type a question in (for quiet places, or no microphone)
        bus.ui.put(("quick_menu", {"preview": "", "words": 0}))
        return
    selection.update(text=text, at=time.monotonic())
    bus.ui.put(("quick_menu", {"preview": " ".join(text.split())[:180], "words": len(text.split())}))


def quick(action, question=""):
    """Do a quick action on the text selected a moment ago: one of QUICK, or the user's own question about it."""
    text = selection["text"] if time.monotonic() - selection["at"] < SELECTION_KEEP else ""
    if not text:
        bus.ui.put(("notice", "Select the text again, then press Ctrl + Shift + Space."))
        return
    if action == "explain":
        answer(QUICK["explain"], extra=prompts.SELECTION_NOTE.format(text=text[:8000]), read_page=False, may_act=False)
    elif action in QUICK or question.strip():
        answer(QUICK.get(action) or question.strip(), extra=prompts.QUICK_NOTE.format(text=text[:8000]), read_page=False,
               may_act=action not in QUICK)  # a canned action never acts; the user's own question may


def worker():
    while True:
        kind, data = bus.jobs.get()
        bus.working.set()
        try:
            if kind == "note":  # something to keep in the conversation (e.g. a finished background task)
                bus.remember_turn({"role": "assistant", "content": data})
                continue
            if kind == "clear":
                bus.history.clear()
                continue
            bus.cancel.clear()
            if kind == "explain":
                explain_selection()
                continue
            if kind == "quick":
                quick(*data)
                continue
            text, region, quiet = data, None, False
            if kind in ("voice", "dictate"):
                if isinstance(data, dict):
                    data, region, quiet = data["audio"], data.get("region"), data.get("quiet", False)
                bus.ui.put(("state", "thinking"))
                audio = np.concatenate(data).flatten()
                t = time.perf_counter()
                text = ears.transcribe(audio)
                n = ears.RATE // 10
                blocks = audio[:len(audio) // n * n].reshape(-1, n)  # 0.1 s pieces: how loud the loudest moment was
                loudest = float(np.sqrt((blocks ** 2).mean(axis=1)).max()) if len(blocks) else 0.0
                log.info("heard %.1fs of audio (loudest %.3f) in %.1fs (%s, %s): %r", len(audio) / ears.RATE, loudest,
                         time.perf_counter() - t, cfg["whisper"], kind,
                         text if kind != "dictate" else f"<{len(text)} characters>")  # dictation can be private
                if quiet and not is_follow_up(text):  # noise in the room after an answer: not a question
                    text = ""
                if not text or bus.cancel.is_set():
                    bus.ui.put(("state", bus.rest_state()))
                    if not text and not bus.cancel.is_set() and not quiet:  # say so, instead of quietly going back to Ready
                        bus.ui.put(("notice", NOTHING_HEARD if loudest < 0.02 else NOT_UNDERSTOOD))
                    continue
                bus.ui.put(("heard", text))
                if kind == "dictate":
                    bus.ui.put(("type", text))
                    continue
            if kind != "voice":  # typed: a follow-up window left open by an earlier spoken question closes
                bus.follow_up.update(armed=False, until=0.0)
            answer(text, region)
            # one follow-up after a spoken question, not a chain: room noise kept it listening after every answer
            if kind == "voice" and not quiet and cfg["follow_up"] and not bus.cancel.is_set():
                bus.follow_up["armed"] = True  # listen for a follow-up once the answer has been spoken
        except Exception as e:
            log.exception("question failed")
            bus.ui.put(("reply", (str(e) if isinstance(e, RuntimeError) else f"Something went wrong: {e}", None, None)))
        finally:
            bus.working.clear()


def watch(until):
    """Start watching the screen for `until` ("stop" stops). One watch at a time: a new one replaces the old."""
    watching["stop"].set()
    if until.lower().strip(" .!") == "stop":
        if watching["until"]:
            bus.ui.put(("notice_quiet", f"Stopped watching for: {watching['until']}"))
        watching["until"] = ""
        return
    stop = threading.Event()
    watching.update(until=until, stop=stop)
    bus.ui.put(("notice_quiet", f"Watching for: {until} (say \"stop watching\" to stop)"))
    threading.Thread(target=watch_loop, args=(until, stop), daemon=True, name="watch").start()


def watch_loop(until, stop):
    """Look at the screen every few seconds until it shows `until`, then say so. The model only looks again
    when the screen has changed, and never while a private app is in front."""
    t0, misses, last = time.monotonic(), 0, None
    while not stop.wait(WATCH_EVERY):
        if time.monotonic() - t0 > WATCH_FOR:
            bus.ui.put(("notice", f"I stopped watching for \"{until}\" after 2 hours."))
            break
        if bus.paused.is_set():
            continue
        try:
            b64, _ = screen.screenshot()
            if last is not None and screen.same_screen(last, b64):
                continue
            happened, say = brain.check_watch(until, b64)
            last, misses = b64, 0
        except screen.Private:
            continue
        except Exception as e:
            misses += 1
            log.warning("watch check failed: %s", e)
            if misses >= 5:
                bus.ui.put(("notice", f"I stopped watching for \"{until}\": I can't reach the model ({e})."))
                break
            continue
        if stop.is_set():
            return
        if happened:
            say = say or f"It's happened: {until}"
            log.info("watched-for thing happened: %r", until)
            mouth.speak(say)
            bus.ui.put(("notice", say))
            bus.jobs.put(("note", f"(While watching for \"{until}\", Pointy saw it happen and told the user: {say})"))
            break
    if watching["stop"] is stop:
        watching["until"] = ""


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
            s = brain.settings()
            result = tasks.run_task(job, folder, lambda body: llm.chat(body, s), web.web_search, web.page_text_from,
                                    replies.repair_json, lambda line: bus.ui.put(("task_progress", line)), bus.task_stop,
                                    s["model"])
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
