"""Asking the model about the screen: building requests (screenshot, page text, search results,
memories), trimming to fit small context windows, and warming the server up."""
import logging
import threading
import time

from . import bus
from . import llm
from . import memory
from . import pagetext
from . import prompts
from . import notes
from . import reminders
from . import replies
from . import screen
from . import sketches
from . import uia
from . import win32
from .config import cfg

log = logging.getLogger("pointy")
last_page = [None]  # the page text read for this question, reused by the follow-up after a search
CONTINUE_FOR = 300  # a question on an unchanged screen within this time continues the last request
last_turn = {}        # the last request's messages, answer and screenshot, so a follow-up can continue it
_warm = {"at": 0.0, "busy": False}


def settings():
    """Where questions go: the fast online model when Fast mode is on, otherwise the main model."""
    return {"url": cfg["fast_url"], "model": cfg["fast_model"]} if cfg["fast"] else cfg


def prewarm(force=False):
    """Load the model and cache the instructions on the server while the user is still talking.
    Ollama (like llama.cpp) reuses its KV cache when a request starts the same way as the last one, and every
    Pointy request starts with the same system prompt, so a tiny request now makes the real one faster.
    At most once a minute, in the background, and quietly: a failure here just means no head start."""
    if cfg["fast"] or _warm["busy"] or (not force and time.monotonic() - _warm["at"] < 60):  # online: always ready
        return
    _warm["busy"], _warm["at"] = True, time.monotonic()
    def run():
        t = time.perf_counter()
        try:
            llm.chat({"model": settings()["model"], "max_tokens": 1, "stream": False,
                  "messages": [{"role": "system", "content": prompts.SYSTEM + memory.memory_prompt()},
                               {"role": "user", "content": "Ready?"}]})
            log.info("model warmed up in %.1fs", time.perf_counter() - t)
        except Exception as e:
            log.info("warm-up skipped: %s", e)
        finally:
            _warm["busy"] = False
    threading.Thread(target=run, daemon=True, name="prewarm").start()


def system_prompt():
    """The instructions, the user's remembered facts, and what Pointy is watching for (if anything)."""
    until = bus.watching["until"]
    return (prompts.SYSTEM + memory.memory_prompt() + reminders.prompt_note() + notes.prompt_note()
            + (prompts.WATCHING_NOTE.format(until=until) if until else "")
            + (prompts.EASY_NOTE if cfg["easy"] else ""))


def follow_up(question, past, image, plain):
    """The last request's messages if this question continues it: same screen, soon after, nothing in between.
    Sending them again unchanged lets the server reuse its cache of the screenshot instead of reading it again."""
    t = last_turn
    if not (plain and t and time.monotonic() - t["at"] < CONTINUE_FOR and len(t["msgs"]) < 14):
        return None
    if len(past) < 2 or past[-2]["content"] != t["question"]:  # history was cleared, or a task note came in
        return None
    if not screen.same_screen(image, t["image"]):
        return None
    return [*t["msgs"], {"role": "assistant", "content": t["raw"]}]


def ask(text, past, region=None, extra="", reuse_page=False, on_say=None, stop=None, read_page=True):
    question = text
    if region:
        img, geom = screen.grab_screen()
        full, crop = screen.region_images(img, geom, region)
        # Measured on a 1080p screen: the model read 9 px text fine without the zoom, and the extra image
        # cost ~11 s. So zoom only when the screenshot is shrunk a lot (4K-class screens), where text is lost.
        zoom = max(img.size) / screen.MAX_EDGE > 1.6
        images = [screen.encode(full), screen.encode(crop, 1024)] if zoom else [screen.encode(full)]
        text += prompts.CIRCLE_NOTE if zoom else prompts.CIRCLE_NOTE.replace(" and shown zoomed in in the second image", "")
    else:
        b64, geom = screen.screenshot()
        images = [b64]
    mx, my = win32.cursor_pos()
    left, top, w, h = geom
    if 0 <= mx - left < w and 0 <= my - top < h:  # so "draw it here" means where the mouse is
        text += prompts.MOUSE_NOTE.format(x=round((mx - left) / w * 1000), y=round((my - top) / h * 1000))
    context = ""  # page text and search results: the part we can trim if the model's context is small
    if reuse_page:
        if last_page[0]:
            context += pagetext.page_note(last_page[0])
    elif read_page and pagetext.wants_page(text):  # after the screenshot, so the select-all highlight never shows in it
        last_page[0] = page = pagetext.read_page()
        if page:
            context += pagetext.page_note(page)
            bus.ui.put(("notice_quiet", f"Read the whole page ({len(page.split())} words)."))
    else:
        last_page[0] = None
    text += prompts.TIME_NOTE.format(now=time.strftime("%H:%M on %A %d %B"))  # for "remind me at 6"
    if replies.CLIP_WORDS.search(question):  # "rewrite what I copied": only then does the clipboard go along
        clip = (win32.clipboard_text() or "").strip()
        if clip:
            context += prompts.CLIPBOARD_NOTE.format(text=clip[:6000])
    context += extra
    t = time.perf_counter()
    earlier = follow_up(question, past, images[0], plain=not (region or extra or reuse_page))
    if earlier:
        log.info("same screen as the last question: continuing it without a new screenshot")
    for attempt in range(2):
        user = {"role": "user", "content": [
            *({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{im}"}} for im in images),
            {"type": "text", "text": text + context},
        ]} if not earlier else {"role": "user", "content": text + context}
        msgs = [*(earlier or past), user]
        try:
            raw = llm.chat({
                "model": settings()["model"],
                "messages": [{"role": "system", "content": system_prompt()}, *msgs],
                "response_format": {"type": "json_schema", "json_schema": {"name": "reply", "schema": prompts.SCHEMA}},
                "temperature": 0.2,
                "max_tokens": 1500,  # room for a written answer + 5 steps; stops a rambling model running for minutes
                "stream": False,
            }, settings(), on_say=on_say, stop=stop)
            break
        except RuntimeError as e:
            fit = llm.context_overflow(str(e))
            if not fit or not context or attempt:
                raise
            # The server's context window is too small for the page / search text: trim it and try once more.
            prompt_tokens, window = fit
            # leave ~900 tokens for the answer; English is ~4 chars a token, plus 10% to be sure it fits
            over_chars = int((prompt_tokens - (window - 900)) * 4 * 1.1)
            keep = max(0, len(context) - over_chars)
            log.warning("request was %d tokens but the model's context is %d; trimming %d chars of page/search text",
                        prompt_tokens, window, len(context) - keep)
            bus.ui.put(("notice_quiet", f"Your model server only takes {window} tokens, so I cut the page / search text "
                                    "to fit. To fix it, start Ollama with OLLAMA_CONTEXT_LENGTH=16384."))
            context = context[:keep] + "\n" + "(cut short to fit the model's context window)"
    reply = replies.parse_reply(raw)
    last_turn.update(question=question, msgs=msgs, raw=raw, at=time.monotonic(),
                     image=earlier and last_turn["image"] or images[0])
    log.info("model answered in %.1fs: %r | steps: %s", time.perf_counter() - t, reply["say"],
             [(st["mark"], st["label"]) for st in reply["steps"]])
    if not reply["steps"] and '"steps"' not in raw:
        log.info("raw model output: %r", raw[:500])
    return reply, geom


def ask_next(task, done, system=prompts.NEXT_SYSTEM):
    b64, geom = screen.screenshot()
    controls = uia.on_screen(geom)  # the real buttons, links and fields: the model picks one by number
    things = f"Things you can act on (give the number as \"target\"):\n{uia.listing(controls, geom)}\n\n" if controls else ""
    progress = "\n".join(f"{i}. {d}" for i, d in enumerate(done, 1)) or "nothing yet"
    raw = llm.chat({
        "model": settings()["model"],
        "messages": [{"role": "system", "content": system + memory.memory_prompt()}, {"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
            {"type": "text", "text": f"{things}Task: {task}\nDone so far:\n{progress}\nWhat is the next action?"}]}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "next", "schema": prompts.NEXT_SCHEMA}},
        "temperature": 0.1,
        "max_tokens": 300,
        "stream": False,
    }, settings())
    data = replies.repair_json(raw) or {}
    act = replies.parse_act(data, allowed=(*prompts.ACTIONS, "done", "stuck"))
    target = data.get("target") if isinstance(data, dict) else None
    if isinstance(target, int) and not isinstance(target, bool) and 1 <= target <= len(controls):
        rect, kind, name = controls[target - 1]  # act on exactly that control, not on a guessed spot
        act["rect"], act["label"], act["control"] = tuple(float(v) for v in rect), act["label"] or name[:40], (kind, name)
    if act["action"] == "none":
        act["action"] = "stuck"
    return act, geom


def verify(task, done):
    """After a task: does the screen show it finished? (finished, sentence to say)."""
    b64, _ = screen.screenshot()
    raw = llm.chat({
        "model": settings()["model"],
        "messages": [{"role": "system", "content": prompts.VERIFY_SYSTEM.format(
            task=task, done="\n".join(f"{i}. {d}" for i, d in enumerate(done, 1)))}, {"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                {"type": "text", "text": "Is the task finished?"}]}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "verify", "schema": prompts.VERIFY_SCHEMA}},
        "temperature": 0.0,
        "max_tokens": 80,
        "stream": False,
    }, settings())
    r = replies.repair_json(raw) or {}
    return r.get("finished") is not False, replies.clean(r.get("say"), 200)  # unclear answer: don't block


def check_watch(until, b64):
    """Has the watched-for thing happened on this screenshot? (happened, sentence to say)."""
    raw = llm.chat({
        "model": settings()["model"],
        "messages": [{"role": "system", "content": prompts.WATCH_SYSTEM.format(until=until)}, {"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
            {"type": "text", "text": "Has it happened yet?"}]}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "watch", "schema": prompts.WATCH_SCHEMA}},
        "temperature": 0.0,
        "max_tokens": 80,
        "stream": False,
    }, settings())
    r = replies.repair_json(raw) or {}
    return r.get("happened") is True, replies.clean(r.get("say"), 200)


def make_page(what, stop=None, on_text=None):
    """A self-contained HTML page (3D scene, animation or small tool) built by the model, or None if it didn't
    write one. Text only, like draw_picture. The UI shows it in a locked-down window (see ui/main.js)."""
    t = time.perf_counter()
    raw = llm.chat({
        "model": settings()["model"],
        "messages": [{"role": "user", "content": prompts.MAKE.format(what=what, kit=prompts.KIT.format())}],
        "temperature": 0.3,
        "max_tokens": 8000,  # a full three.js scene is 2-5k tokens
        "stream": False,
    }, settings(), stop=stop, on_text=on_text)  # Esc hangs up, so the server isn't kept busy writing a page nobody will see
    html = replies.html_page(raw)
    log.info("made %r (%s chars) in %.1fs", what[:60], len(html or ""), time.perf_counter() - t)
    return html


def edit_page(html, change, stop=None, on_text=None):
    """The page Pointy made, changed as the user asked ("fewer stars", "make the earth bigger"), or None."""
    t = time.perf_counter()
    raw = llm.chat({
        "model": settings()["model"],
        "messages": [{"role": "user", "content": prompts.MAKE_EDIT.format(change=change, html=html[:60_000], kit=prompts.KIT.format())}],
        "temperature": 0.2,
        "max_tokens": 8000,
        "stream": False,
    }, settings(), stop=stop, on_text=on_text)
    html = replies.html_page(raw)
    log.info("changed the page as asked (%r): %s chars in %.1fs", change[:60], len(html or ""), time.perf_counter() - t)
    return html


def fix_page(html, error):
    """The page from make_page, fixed by the model after it crashed with `error` (once), or None."""
    raw = llm.chat({
        "model": settings()["model"],
        "messages": [{"role": "user", "content": prompts.MAKE_FIX.format(error=error[:500], html=html[:60_000], kit=prompts.KIT.format())}],
        "temperature": 0.2,
        "max_tokens": 8000,
        "stream": False,
    }, settings())
    return replies.html_page(raw)


def draw_picture(what):
    """A line drawing of `what` from the model, as svg_strokes output. Text only (no screenshot), so it's quicker."""
    t = time.perf_counter()
    raw = llm.chat({
        "model": settings()["model"],
        "messages": [{"role": "user", "content": prompts.PICTURE.format(what=what)}],
        "temperature": 0.2,
        "max_tokens": 1200,
        "stream": False,
    }, settings())
    lines, box = sketches.svg_strokes(raw)
    log.info("drew %r with %d strokes in %.1fs", what, len(lines), time.perf_counter() - t)
    return lines, box
