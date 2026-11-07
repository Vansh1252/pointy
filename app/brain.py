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
from . import replies
from . import screen
from . import sketches
from . import win32
from .config import cfg

log = logging.getLogger("pointy")
last_page = [None]  # the page text read for this question, reused by the follow-up after a search
_warm = {"at": 0.0, "busy": False}


def prewarm(force=False):
    """Load the model and cache the instructions on the server while the user is still talking.
    Ollama (like llama.cpp) reuses its KV cache when a request starts the same way as the last one, and every
    Pointy request starts with the same system prompt, so a tiny request now makes the real one faster.
    At most once a minute, in the background, and quietly: a failure here just means no head start."""
    if _warm["busy"] or (not force and time.monotonic() - _warm["at"] < 60):
        return
    _warm["busy"], _warm["at"] = True, time.monotonic()
    def run():
        t = time.perf_counter()
        try:
            llm.chat({"model": cfg["model"], "max_tokens": 1, "stream": False,
                  "messages": [{"role": "system", "content": prompts.SYSTEM + memory.memory_prompt()},
                               {"role": "user", "content": "Ready?"}]})
            log.info("model warmed up in %.1fs", time.perf_counter() - t)
        except Exception as e:
            log.info("warm-up skipped: %s", e)
        finally:
            _warm["busy"] = False
    threading.Thread(target=run, daemon=True, name="prewarm").start()


def ask(text, past, region=None, extra="", reuse_page=False, on_say=None):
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
    elif pagetext.wants_page(text):  # after the screenshot, so the select-all highlight never shows in it
        last_page[0] = page = pagetext.read_page()
        if page:
            context += pagetext.page_note(page)
            bus.ui.put(("notice_quiet", f"Read the whole page ({len(page.split())} words)."))
    else:
        last_page[0] = None
    context += extra
    t = time.perf_counter()
    for attempt in range(2):
        user = {"role": "user", "content": [
            *({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{im}"}} for im in images),
            {"type": "text", "text": text + context},
        ]}
        try:
            raw = llm.chat({
                "model": cfg["model"],
                "messages": [{"role": "system", "content": prompts.SYSTEM + memory.memory_prompt()}, *past, user],
                "response_format": {"type": "json_schema", "json_schema": {"name": "reply", "schema": prompts.SCHEMA}},
                "temperature": 0.2,
                "max_tokens": 1500,  # room for a written answer + 5 steps; stops a rambling model running for minutes
                "stream": False,
            }, on_say=on_say)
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
    log.info("model answered in %.1fs: %r | steps: %s", time.perf_counter() - t, reply["say"],
             [(st["mark"], st["label"]) for st in reply["steps"]])
    if not reply["steps"] and '"steps"' not in raw:
        log.info("raw model output: %r", raw[:500])
    return reply, geom


def ask_next(task, done):
    b64, geom = screen.screenshot()
    progress = "\n".join(f"{i}. {d}" for i, d in enumerate(done, 1)) or "nothing yet"
    raw = llm.chat({
        "model": cfg["model"],
        "messages": [{"role": "system", "content": prompts.NEXT_SYSTEM + memory.memory_prompt()}, {"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
            {"type": "text", "text": f"Task: {task}\nDone so far:\n{progress}\nWhat is the next action?"}]}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "next", "schema": prompts.NEXT_SCHEMA}},
        "temperature": 0.1,
        "max_tokens": 300,
        "stream": False,
    })
    act = replies.parse_act(replies.repair_json(raw) or {}, allowed=(*prompts.ACTIONS, "done", "stuck"))
    if act["action"] == "none":
        act["action"] = "stuck"
    return act, geom


def draw_picture(what):
    """A line drawing of `what` from the model, as svg_strokes output. Text only (no screenshot), so it's quicker."""
    t = time.perf_counter()
    raw = llm.chat({
        "model": cfg["model"],
        "messages": [{"role": "user", "content": prompts.PICTURE.format(what=what)}],
        "temperature": 0.2,
        "max_tokens": 1200,
        "stream": False,
    })
    lines, box = sketches.svg_strokes(raw)
    log.info("drew %r with %d strokes in %.1fs", what, len(lines), time.perf_counter() - t)
    return lines, box
