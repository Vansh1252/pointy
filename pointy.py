"""Pointy: a screen buddy for Windows.

Hold the hotkey, talk, let go. Pointy looks at your screen, answers out loud and
flies a little cursor to whatever it's talking about. Or click the notch at the top of the screen and type.

Ears: Whisper (local). Mouth: Windows built-in voice (local).
Brain: any vision model behind an OpenAI-compatible API - local (Ollama,
LM Studio, llama.cpp, vLLM) or hosted with an API key (OpenAI, OpenRouter, ...).
Settings live in %APPDATA%\\Pointy\\config.json; the API key in Windows Credential Manager;
the log in %APPDATA%\\Pointy\\pointy.log.

Threads: Tk main thread owns all UI. Everything else talks to it through `ui`.
Questions run one at a time on a single worker thread fed by `jobs`, which is
also the only code that touches `history`.
"""
import base64, ctypes, io, json, logging, os, queue, re, subprocess, sys, threading, time
import tkinter as tk
import tkinter.font
import urllib.error, urllib.request
from logging.handlers import RotatingFileHandler
from pathlib import Path
from tkinter import ttk
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urlparse

import keyring, mss, numpy as np, pystray, sounddevice as sd, sv_ttk
from PIL import Image, ImageDraw
from pynput import keyboard

ctypes.windll.shcore.SetProcessDpiAwareness(2)  # tk + mss both in physical pixels
import buddy  # noqa: E402  (must load after DPI awareness is set)
import tasks  # noqa: E402

APP = "Pointy"
RATE = 16000
MAX_EDGE = 1280  # screenshot long edge sent to the model
HOME = Path(os.environ.get("APPDATA", ".")) / APP
CONFIG = HOME / "config.json"
LOG_FILE = HOME / "pointy.log"
MEMORY_FILE = HOME / "memory.json"
MAX_MEMORIES = 100
log = logging.getLogger("pointy")

PROVIDERS = {  # name -> base URL (all speak the OpenAI chat-completions API)
    "Ollama": "http://localhost:11434/v1",
    "LM Studio": "http://localhost:1234/v1",
    "llama.cpp / vLLM": "http://localhost:8080/v1",
    "OpenAI": "https://api.openai.com/v1",
    "OpenRouter": "https://openrouter.ai/api/v1",
    "Groq": "https://api.groq.com/openai/v1",
    "Gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "Custom": "",
}
_K = keyboard.Key
CTRL = {_K.ctrl, _K.ctrl_l, _K.ctrl_r}
SHIFT = {_K.shift, _K.shift_l, _K.shift_r}
ALT = {_K.alt, _K.alt_l, _K.alt_r, _K.alt_gr}
# push-to-talk: name -> groups of keys; one key from every group must be held
HOTKEYS = {
    "Ctrl + Shift": (CTRL, SHIFT),
    "Ctrl + Alt": (CTRL, ALT),
    "Right Ctrl": ({_K.ctrl_r},),
    "Right Alt": ({_K.alt_r, _K.alt_gr},),
    "F8": ({_K.f8},),
    "Scroll Lock": ({_K.scroll_lock},),
}
MIN_TALK = 0.35  # seconds; a shorter hold is an accidental tap, not a question
# ".en" models are English-only; the others hear any language and translate it to English
WHISPER_SIZES = ["tiny.en", "base.en", "small.en", "medium.en", "small", "medium", "large-v3"]
RATE_RANGE = (-5, 5)

NL = "\n"
BSL = "\\"
DEFAULTS = {"provider": "Ollama", "url": PROVIDERS["Ollama"], "model": "qwen3-vl:8b-instruct",
            "hotkey": "Ctrl + Shift", "dictate_hotkey": "Ctrl + Alt", "voice": "", "rate": 0, "whisper": "small.en", "buddy": True,
            "confirm_actions": True, "web_search": True}

MARKS = ("circle", "box", "arrow", "underline", "point", "none")
MAX_STEPS = 5
MAX_NODES, MAX_BARS = 6, 8  # sketches: boxes in a flow, bars in a chart
ACTIONS = ("click", "double_click", "right_click", "type", "key", "scroll_down", "scroll_up")
POINTER_ACTIONS = ("click", "double_click", "right_click")  # these need a place on screen
MAX_ACTIONS = 12  # per task, so a confused model can't click around forever

SYSTEM = """You are Pointy, a friendly helper that lives next to the user's cursor on Windows.
You get a screenshot of their screen and what they just said. You can draw on their screen to show them things.

Reply with ONLY a JSON object:
{"say": str, "details": str, "steps": [{"say": str, "mark": str, "label": str, "bbox_2d": [x1, y1, x2, y2]}],
 "act": {"action": str, "bbox_2d": [x1, y1, x2, y2], "text": str, "label": str},
 "remember": [str], "forget": [int], "search": str,
 "sketch": {"kind": str, "title": str, "nodes": [{"id": str, "label": str, "say": str}],
            "edges": [{"from": str, "to": str, "label": str}], "bars": [{"label": str, "value": number}]}}

- "say": your spoken answer: 1-3 sentences of plain speech (no markdown, no lists). Answer directly; never
  announce what you are about to do ("I'll explain..."). It is read aloud, so
  keep it short and give the gist.
- "details": a written answer shown in a panel, for questions that need more than a sentence or two:
  explain, summarise, compare, teach, review, "what does this mean", "help me understand". Read the
  screen carefully and answer properly: what it is, the key points, how they connect, and why it matters.
  Use short paragraphs and "- " bullet points, plain text only (no #, no **, no tables), up to about
  250 words. Use "" for quick questions like "where is the Save button".
- "steps": what to show on screen, in order. Use no steps when nothing on screen matters, one step to
  show one thing, and up to 5 steps for a how-to. Each step is shown and spoken one at a time.
- step "say": one short spoken sentence for that step, e.g. "Click File in the top left."
- step "mark": how to draw attention to the element:
  "circle" for a button or icon, "box" for a panel, area or block of text, "underline" for a line of
  text, "arrow" for a small thing to click, "point" to only point at it, "none" when there is nothing to show.
- step "bbox_2d": the element's box on a 0-1000 scale of the screenshot ([x1, y1] top-left,
  [x2, y2] bottom-right). Use [] when mark is "none".
- step "label": 1-4 words naming the element, or "".
Don't repeat the same sentence in "say" and a step: "say" sums up, the steps add the detail.
Only mark things you can actually see in the screenshot. If you can't see it, say so instead of guessing.
If the answer needs steps the user takes later (in a menu that isn't open yet), describe them in "say"
and only mark what is visible now.
- "act": only when the user asks you to DO something on their PC for them ("open ...", "click ...",
  "turn on ...", "type ...", "close ...", "scroll ..."): the FIRST action to take right now. After it runs
  you will see the new screen and choose the next one.
  "action": "click", "double_click", "right_click", "type" (types "text" into the field at bbox_2d),
  "key" (presses "text", e.g. "enter", "ctrl+s"), "scroll_down" or "scroll_up".
  "bbox_2d": where to act, on the same 0-1000 scale; "label": 1-4 words naming it.
  When acting, keep "steps" empty and "say" short ("Sure, opening Settings.").
  When not asked to do something, use {"action": "none", "bbox_2d": [], "text": "", "label": ""}.
Never type passwords or payment details, and never act unless the user asked you to.
- "remember": facts to keep about the user for future conversations, as short third-person sentences
  ("Vansh works at Webvoltz.", "Prefers short answers."). Only when they ask you to remember something,
  or tell you a lasting fact about themselves (name, job, projects, preferences, people they work with).
  One fact per item, so each can be forgotten on its own ("User's name is Vansh." and "Vansh is
  building Pointy." are two items). At most 2. Never passwords, card numbers, codes or other secrets. Usually [].
- "forget": ids of remembered facts the user asks you to forget or that they just corrected. Usually [].
- "search": a short web search query when the answer needs facts that are not on the screen and that you
  can't be sure of (news, prices, latest versions, opening hours, people, anything recent), or when the
  user asks you to look something up. You will then get the results and answer again. Otherwise "".
  When you search, keep "say" to a short holding line like "Let me look that up." and leave steps empty.
- "sketch": a simple drawing Pointy sketches on screen to explain an idea, for when the user asks for a
  drawing, diagram, chart or picture, or asks how something works or flows. Steps can only mark things
  already on screen; a sketch draws something new.
  kind "flow": 2-6 boxes for the parts of a process, system or idea. Each node has a short "id", a "label"
  of 1-3 words, and "say": one spoken sentence explaining that part (said while its box is drawn).
  "edges" connect ids with arrows ("label" 1-3 words or ""); leave edges [] for a simple left-to-right chain.
  kind "bars": compare 2-8 numbers ("bars": label + value). Only use numbers from the screen or that you know.
  "title" names the drawing in a few words. When sketching, "say" introduces it in one sentence and the
  node sentences do the explaining. Otherwise {"kind": "none", "title": "", "nodes": [], "edges": [], "bars": []}.
- "task": for a bigger job that takes research or makes a file - a report, a write-up, a comparison, a list,
  a table or spreadsheet - or anything the user says to do "in the background": restate the job clearly in
  one or two sentences (what to find out, what file to make). A background worker does it while the user
  carries on, and reports back. "say" tells them you're on it. Otherwise ""."""

SCHEMA = {
    "type": "object",
    "properties": {
        "say": {"type": "string"},
        "details": {"type": "string"},
        "remember": {"type": "array", "maxItems": 2, "items": {"type": "string"}},
        "forget": {"type": "array", "items": {"type": "integer"}},
        "search": {"type": "string"},
        "task": {"type": "string"},
        "sketch": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["none", "flow", "bars"]},
                "title": {"type": "string"},
                "nodes": {"type": "array", "maxItems": MAX_NODES, "items": {
                    "type": "object",
                    "properties": {"id": {"type": "string"}, "label": {"type": "string"}, "say": {"type": "string"}},
                    "required": ["id", "label", "say"], "additionalProperties": False}},
                "edges": {"type": "array", "maxItems": 10, "items": {
                    "type": "object",
                    "properties": {"from": {"type": "string"}, "to": {"type": "string"}, "label": {"type": "string"}},
                    "required": ["from", "to", "label"], "additionalProperties": False}},
                "bars": {"type": "array", "maxItems": MAX_BARS, "items": {
                    "type": "object",
                    "properties": {"label": {"type": "string"}, "value": {"type": "number"}},
                    "required": ["label", "value"], "additionalProperties": False}},
            },
            "required": ["kind", "title", "nodes", "edges", "bars"],
            "additionalProperties": False,
        },
        "act": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["none", *ACTIONS]},
                "bbox_2d": {"type": "array", "items": {"type": "integer"}},
                "text": {"type": "string"},
                "label": {"type": "string"},
            },
            "required": ["action", "bbox_2d", "text", "label"],
            "additionalProperties": False,
        },
        "steps": {"type": "array", "maxItems": MAX_STEPS, "items": {
            "type": "object",
            "properties": {
                "say": {"type": "string"},
                "mark": {"type": "string", "enum": list(MARKS)},
                "label": {"type": "string"},
                "bbox_2d": {"type": "array", "items": {"type": "integer"}},
            },
            "required": ["say", "mark", "label", "bbox_2d"],
            "additionalProperties": False,
        }},
    },
    "required": ["say", "details", "steps", "act", "remember", "forget", "search", "sketch", "task"],
    "additionalProperties": False,
}
OPTIONAL_PARAMS = ("response_format", "temperature", "max_tokens")  # some servers/models reject these


# ---------- logging ----------
def setup_logging():
    HOME.mkdir(parents=True, exist_ok=True)
    handlers = [RotatingFileHandler(LOG_FILE, maxBytes=1_000_000, backupCount=2, encoding="utf-8")]
    if sys.stderr:  # None under pythonw
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(threadName)s: %(message)s")
    sys.excepthook = lambda *exc: (log.info("stopped with Ctrl+C") if issubclass(exc[0], KeyboardInterrupt)
                                   else log.critical("uncaught error", exc_info=exc))
    threading.excepthook = lambda a: log.critical("uncaught error in %s", a.thread and a.thread.name,
                                                  exc_info=(a.exc_type, a.exc_value, a.exc_traceback))


# ---------- settings ----------
def validate(raw):
    """Keep only well-formed values; anything missing or wrong falls back to the default."""
    c = dict(DEFAULTS)
    if not isinstance(raw, dict):
        return c
    for k in ("url", "model", "voice"):
        if isinstance(raw.get(k), str):
            c[k] = raw[k].strip()
    if not c["url"]:
        c["url"] = DEFAULTS["url"]
    c["provider"] = raw.get("provider") if raw.get("provider") in PROVIDERS else "Custom"
    if raw.get("hotkey") in HOTKEYS:
        c["hotkey"] = raw["hotkey"]
    if raw.get("dictate_hotkey") in HOTKEYS:
        c["dictate_hotkey"] = raw["dictate_hotkey"]
    if c["dictate_hotkey"] == c["hotkey"]:  # the two keys must differ
        c["dictate_hotkey"] = next(k for k in ("Ctrl + Alt", "Ctrl + Shift") if k != c["hotkey"])
    if raw.get("whisper") in WHISPER_SIZES:
        c["whisper"] = raw["whisper"]
    rate = raw.get("rate")
    if isinstance(rate, (int, float)) and not isinstance(rate, bool):
        c["rate"] = int(min(max(rate, RATE_RANGE[0]), RATE_RANGE[1]))
    if isinstance(raw.get("web_search"), bool):
        c["web_search"] = raw["web_search"]
    if isinstance(raw.get("confirm_actions"), bool):
        c["confirm_actions"] = raw["confirm_actions"]
    if isinstance(raw.get("buddy"), bool):
        c["buddy"] = raw["buddy"]
    if "provider" not in raw:  # fresh install
        c["provider"] = DEFAULTS["provider"]
    return c

def load_config():
    try:
        return validate(json.loads(CONFIG.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return dict(DEFAULTS)
    except (OSError, json.JSONDecodeError):
        log.exception("config unreadable, using defaults")
        return dict(DEFAULTS)

def save_config():
    HOME.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    os.replace(tmp, CONFIG)  # atomic: a crash mid-write never leaves a half-written config

def api_key(url):
    try:
        return keyring.get_password(APP, url) or ""
    except Exception:
        log.exception("couldn't read API key")
        return ""

def privacy_note(url):
    host = urlparse(url).hostname or url
    if host in ("localhost", "127.0.0.1", "::1"):
        return "Screenshots stay on this PC."
    if url.startswith("http://"):
        return f"Each question sends a screenshot of your screen to {host}, unencrypted over your network."
    return f"Each question sends a screenshot of your screen to {host}."

# ---------- memory: lasting facts about the user ----------
_memory_lock = threading.Lock()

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
    HOME.mkdir(parents=True, exist_ok=True)
    tmp = MEMORY_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, MEMORY_FILE)

def remember(texts, forget_ids=()):
    """Add new facts (skipping duplicates) and drop forgotten ones. Returns (added, removed) texts."""
    with _memory_lock:
        items = load_memories()
        removed = [m["text"] for m in items if m["id"] in set(forget_ids)]
        items = [m for m in items if m["id"] not in set(forget_ids)]
        known = {m["text"].casefold() for m in items}
        next_id = max((m["id"] for m in items), default=0) + 1
        added = []
        for t in texts:
            t = " ".join(t.split())[:200]
            if t and t.casefold() not in known:
                items.append({"id": next_id, "text": t, "added": time.strftime("%Y-%m-%d")})
                known.add(t.casefold())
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
    facts = NL.join(f"[{m['id']}] {m['text']}" for m in items)
    return (NL + NL + "What you remember about the user (use it when it helps; refer to these by id to forget them):"
            + NL + facts)

cfg = load_config()
ui = queue.Queue()      # (kind, payload) messages for the Tk thread
jobs = queue.Queue()    # ("text"|"voice"|"clear", payload) for the worker thread
history = []            # text-only past turns; only the worker thread touches it
paused = threading.Event()
cancel = threading.Event()

def rest_state():
    return "paused" if paused.is_set() else "idle"


# ---------- eyes ----------
def primary_monitor(monitors):
    return next((m for m in monitors[1:] if m.get("is_primary")), monitors[1])

def grab_screen():
    """Full-resolution image of the primary monitor + its (left, top, width, height) in desktop pixels."""
    with mss.MSS() as s:
        mon = primary_monitor(s.monitors)
        shot = s.grab(mon)
    img = Image.frombytes("RGB", shot.size, shot.rgb)
    return img, (mon["left"], mon["top"], img.width, img.height)

def encode(img, max_edge=MAX_EDGE):
    scale = min(1.0, max_edge / max(img.size))
    if scale < 1:
        img = img.resize((round(img.width * scale), round(img.height * scale)), Image.LANCZOS)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()

def screenshot():
    """JPEG of the primary monitor + its (left, top, width, height) in desktop pixels."""
    img, geom = grab_screen()
    return encode(img), geom

def circled_region(points):
    """If the mouse path is a loop around something, its bounding box (desktop px); otherwise None,
    so ordinary mouse movement while talking doesn't count."""
    if len(points) < 8:
        return None
    pts = np.array(points, float)
    (x1, y1), (x2, y2) = pts.min(axis=0), pts.max(axis=0)
    w, h = x2 - x1, y2 - y1
    if min(w, h) < 24 * buddy.DPI or max(w, h) < 40 * buddy.DPI:
        return None
    length = float(np.hypot(*np.diff(pts, axis=0).T).sum())
    gap = float(np.hypot(*(pts[0] - pts[-1])))
    if length < 1.3 * (w + h) or gap > 0.45 * (w + h):  # a loop is about 1.57 x (w + h) long and ends near its start
        return None
    return (float(x1), float(y1), float(x2), float(y2))

def region_images(img, geom, region):
    """The screen with the circled area outlined, and a sharp zoomed-in crop of that area."""
    left, top = geom[0], geom[1]
    x1, y1, x2, y2 = region[0] - left, region[1] - top, region[2] - left, region[3] - top
    pad = 0.15 * max(x2 - x1, y2 - y1) + 20
    box = (max(0, int(x1 - pad)), max(0, int(y1 - pad)), min(img.width, int(x2 + pad)), min(img.height, int(y2 + pad)))
    crop = img.crop(box)
    grow = min(2.0, 1024 / max(crop.size))  # small areas get enlarged so their text is readable
    if grow > 1:
        crop = crop.resize((round(crop.width * grow), round(crop.height * grow)), Image.LANCZOS)
    full = img.copy()
    ImageDraw.Draw(full).ellipse((x1 - 6, y1 - 6, x2 + 6, y2 + 6), outline=(255, 140, 0), width=6)
    return full, crop

CIRCLE_NOTE = ("\n\n(The user circled part of the screen while asking. It is outlined in orange in the first image "
               "and shown zoomed in in the second image. Their question is about that area. "
               "Give any bbox_2d on the first image.)")


# ---------- brain ----------
def _box(v):
    """[x1, y1, x2, y2] (or a bare [x, y] point) on 0-1000 -> a clean tuple, or None."""
    if not isinstance(v, (list, tuple)) or not all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in v):
        return None
    if len(v) == 2:
        v = [v[0] - 8, v[1] - 8, v[0] + 8, v[1] + 8]
    if len(v) != 4:
        return None
    x1, y1, x2, y2 = (min(max(float(n), 0.0), 1000.0) for n in v)
    x1, x2 = sorted((x1, x2))
    y1, y2 = sorted((y1, y2))
    return (x1, y1, x2, y2) if x2 - x1 >= 1 and y2 - y1 >= 1 else None

def repair_json(raw):
    """Parse a JSON object even if the model's answer was cut off: keep every complete member and close
    whatever is still open. Returns a dict, or None if there's no object at all."""
    start = raw.find("{")
    if start < 0:
        return None
    s = raw[start:]
    try:
        return json.loads(s[:s.rfind("}") + 1])
    except (json.JSONDecodeError, ValueError):
        pass
    stack, in_str, esc, last_cut = [], False, False, None
    for i, ch in enumerate(s):
        if in_str:
            if esc:
                esc = False
            elif ch == BSL:
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if stack:
                stack.pop()
            if not stack:  # the object closed: anything after it is noise
                try:
                    return json.loads(s[:i + 1])
                except json.JSONDecodeError:
                    break
        elif ch == ",":
            last_cut = (i, list(stack))  # everything before this comma is complete
    if last_cut is None:
        return None
    i, open_ = last_cut
    try:
        return json.loads(s[:i] + "".join(reversed(open_)))
    except json.JSONDecodeError:
        return None

def parse_reply(raw):
    """Normalise whatever the model sent into {"say": str, "steps": [{say, mark, label, box}]}.
    Small local models sometimes wrap JSON in prose/```, or get cut off; never show raw JSON to the user."""
    r = repair_json(raw) or {}
    if not isinstance(r, dict) or not isinstance(r.get("say"), str):
        text = raw.strip()
        if text.startswith("{") or '"say"' in text:  # broken JSON: don't read code out loud
            m = re.search(r'"say"\s*:\s*"((?:[^"\\]|\\.)*)"', text)
            text = json.loads(f'"{m.group(1)}"') if m else "That answer came back broken. Please ask again."
        return {"say": text[:400] or "I didn't get an answer. Try asking again.",
                "details": text if len(text) > 400 else "", "steps": [], "act": parse_act(None),
                "remember": [], "forget": [], "search": "", "sketch": None, "task": ""}
    steps = []
    raw_steps = r.get("steps") if isinstance(r.get("steps"), list) else []
    if not raw_steps and r.get("point_x") is not None:  # older single-point format
        raw_steps = [{"say": "", "mark": "point", "label": r.get("label") or "",
                      "bbox_2d": [r.get("point_x"), r.get("point_y")]}]
    for st in raw_steps[:MAX_STEPS]:
        if not isinstance(st, dict):
            continue
        mark = st.get("mark") if st.get("mark") in MARKS else "point"
        box = _box(st.get("bbox_2d"))
        if box is None:
            mark = "none"
        label = st.get("label") if isinstance(st.get("label"), str) else ""
        say = st.get("say") if isinstance(st.get("say"), str) else ""
        if say or mark != "none":
            steps.append({"say": say.strip(), "mark": mark, "label": label.strip()[:40], "box": box})
    intro = r["say"].strip()
    if steps and steps[0]["say"]:
        a, b = intro.lower().rstrip(".!"), steps[0]["say"].lower().rstrip(".!")
        if a.startswith(b) or b.startswith(a):  # same sentence twice: say it once, while its mark is drawn
            intro, steps[0]["say"] = "", max(intro, steps[0]["say"], key=len)
    details = r.get("details") if isinstance(r.get("details"), str) else ""
    keep = [t.strip() for t in r.get("remember") or [] if isinstance(t, str) and t.strip()][:2]
    drop = [i for i in r.get("forget") or [] if isinstance(i, int) and not isinstance(i, bool)]
    return {"say": intro, "details": details.strip()[:4000], "steps": steps, "act": parse_act(r.get("act")),
            "remember": keep, "forget": drop,
            "search": r["search"].strip()[:200] if isinstance(r.get("search"), str) else "",
            "sketch": parse_sketch(r.get("sketch")),
            "task": r["task"].strip()[:500] if isinstance(r.get("task"), str) else ""}

def parse_sketch(k):
    """A drawable sketch, or None. Flows need 2+ boxes with labels; charts need 2+ real numbers."""
    if not isinstance(k, dict) or k.get("kind") not in ("flow", "bars"):
        return None
    text = lambda v, n: v.strip()[:n] if isinstance(v, str) else ""
    title = text(k.get("title"), 60) or ("How it works" if k["kind"] == "flow" else "Comparison")
    if k["kind"] == "flow":
        nodes, seen = [], set()
        for i, n in enumerate(k.get("nodes") or []):
            if not isinstance(n, dict) or not text(n.get("label"), 30):
                continue
            nid = text(n.get("id"), 20) or f"n{i}"
            if nid in seen:
                nid = f"{nid}{i}"
            seen.add(nid)
            nodes.append({"id": nid, "label": text(n.get("label"), 30), "say": text(n.get("say"), 200)})
        nodes = nodes[:MAX_NODES]
        if len(nodes) < 2:
            return None
        ids = {n["id"] for n in nodes}
        edges = [{"from": e["from"], "to": e["to"], "label": text(e.get("label"), 24)}
                 for e in k.get("edges") or [] if isinstance(e, dict) and e.get("from") in ids and e.get("to") in ids]
        return {"kind": "flow", "title": title, "nodes": nodes, "edges": edges[:10], "bars": []}
    bars = [{"label": text(b.get("label"), 14), "value": max(0.0, float(b["value"]))}
            for b in k.get("bars") or []
            if isinstance(b, dict) and isinstance(b.get("value"), (int, float)) and not isinstance(b.get("value"), bool)
            and text(b.get("label"), 14)][:MAX_BARS]
    if len(bars) < 2:
        return None
    return {"kind": "bars", "title": title, "nodes": [], "edges": [], "bars": bars}

def parse_act(a, allowed=ACTIONS):
    """One action from the model, cleaned up. Unknown actions become "none"."""
    a = a if isinstance(a, dict) else {}
    text = lambda k: a.get(k).strip() if isinstance(a.get(k), str) else ""
    action = a.get("action") if a.get("action") in allowed else "none"
    return {"action": action, "box": _box(a.get("bbox_2d")), "text": text("text")[:500],
            "label": text("label")[:40], "say": text("say")[:200]}

def describe(act):
    what = {"click": "Click", "double_click": "Double-click", "right_click": "Right-click", "type": "Type",
            "key": "Press", "scroll_down": "Scroll down", "scroll_up": "Scroll up"}.get(act["action"], act["action"])
    if act["action"] == "type":
        return f"{what} \"{act['text']}\"" + (f" into {act['label']}" if act["label"] else "")
    if act["action"] == "key":
        return f"{what} {act['text']}"
    return f"{what} {act['label']}".strip()

def to_rect(box, geom):
    """0-1000 model box -> desktop-pixel rect on the captured monitor."""
    left, top, w, h = geom
    x1, y1, x2, y2 = box
    return (left + x1 / 1000 * w, top + y1 / 1000 * h, left + x2 / 1000 * w, top + y2 / 1000 * h)

def answer_text(reply):
    """The whole answer as plain text, for the chat log and the conversation history."""
    lines = [reply["say"]] if reply["say"] else []
    sk = reply.get("sketch")
    if sk and sk["kind"] == "flow":
        lines += [f"- {n['label']}: {n['say']}" if n["say"] else f"- {n['label']}" for n in sk["nodes"]]
    elif sk:
        lines += [f"- {b['label']}: {b['value']:g}" for b in sk["bars"]]
    if reply.get("details"):
        lines += ["", reply["details"], ""]
    many = len(reply["steps"]) > 1
    lines += [f"{i}. {st['say']}" if many else st["say"] for i, st in enumerate(reply["steps"], 1) if st["say"]]
    return "\n".join(lines)

def request(path, body=None, s=None):
    s = s or cfg
    key = s.get("key") or api_key(s["url"]) or "local"
    req = urllib.request.Request(s["url"].rstrip("/") + path, json.dumps(body).encode() if body else None,
                                 {"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            return json.load(resp)
    except urllib.error.HTTPError:
        raise
    except urllib.error.URLError as e:
        raise RuntimeError(f"Can't reach {s['url']}. Is the server running? ({e.reason})") from None

OLLAMA_CTX = 16384       # tokens: room for the instructions, a screenshot, page text or search results, and the answer
OLLAMA_KEEP_ALIVE = "30m"  # keep the model loaded between questions (Ollama's default unloads it after 5 minutes)
_is_ollama = {}

def is_ollama(s):
    """Ollama's OpenAI-style /v1 ignores context size and keep-alive, so for Ollama we use its own /api/chat."""
    url = s["url"].rstrip("/")
    if url not in _is_ollama:
        base = url[:-3] if url.endswith("/v1") else url
        try:
            with urllib.request.urlopen(base + "/api/version", timeout=5) as r:
                _is_ollama[url] = "version" in json.load(r)
        except Exception:
            _is_ollama[url] = False
    return _is_ollama[url]

def to_ollama(body):
    """An OpenAI-style chat body -> Ollama's /api/chat body (images move to an "images" list)."""
    msgs = []
    for m in body["messages"]:
        c = m["content"]
        if isinstance(c, list):
            text = NL.join(p["text"] for p in c if p.get("type") == "text")
            images = [p["image_url"]["url"].split(",", 1)[1] for p in c if p.get("type") == "image_url"]
            msgs.append({"role": m["role"], "content": text, **({"images": images} if images else {})})
        else:
            msgs.append({"role": m["role"], "content": c})
    out = {"model": body["model"], "messages": msgs, "stream": False, "keep_alive": OLLAMA_KEEP_ALIVE,
           "options": {"num_ctx": OLLAMA_CTX}}
    if "max_tokens" in body:
        out["options"]["num_predict"] = body["max_tokens"]
    if "temperature" in body:
        out["options"]["temperature"] = body["temperature"]
    schema = ((body.get("response_format") or {}).get("json_schema") or {}).get("schema")
    if schema:
        out["format"] = schema
    return out

SAY_DONE = re.compile(r'"say"\s*:\s*"((?:[^"\\]|\\.)*)"')

def _stream_lines(url, payload, s):
    key = s.get("key") or api_key(s["url"]) or "local"
    req = urllib.request.Request(url, json.dumps(payload).encode(),
                                 {"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            for line in resp:
                line = line.decode("utf-8", "replace").strip()
                if line:
                    yield line
    except urllib.error.HTTPError:
        raise
    except urllib.error.URLError as e:
        raise RuntimeError(f"Can't reach {s['url']}. Is the server running? ({e.reason})") from None

def _streamed(chunks, on_say):
    """Join streamed text; call on_say(text) once, the moment the "say" value is complete."""
    text, said = "", False
    for piece in chunks:
        text += piece
        if not said:
            m = SAY_DONE.search(text)
            if m:
                said = True
                try:
                    spoken = json.loads(f'"{m.group(1)}"').strip()
                except json.JSONDecodeError:
                    spoken = ""
                if spoken:
                    on_say(spoken)
    return text

def chat(body, s=None, on_say=None):
    """Send a chat request; returns the model's text. With on_say, the answer is streamed and on_say gets
    the spoken line as soon as it's complete, so speaking can start while the model writes the rest."""
    s = s or cfg
    try:
        if is_ollama(s):
            base = s["url"].rstrip("/")
            base = base[:-3] if base.endswith("/v1") else base
            if on_say:
                def pieces():
                    for line in _stream_lines(base + "/api/chat", {**to_ollama(body), "stream": True}, s):
                        r = json.loads(line)
                        if r.get("error"):
                            raise RuntimeError(f"The model server said: {r['error']}")
                        if r.get("done_reason") == "length":
                            log.warning("the answer hit its length limit and was cut off")
                        yield (r.get("message") or {}).get("content") or ""
                return _streamed(pieces(), on_say)
            r = request("/api/chat", to_ollama(body), {**s, "url": base})
            if r.get("done_reason") == "length":
                log.warning("the answer hit its length limit and was cut off")
            return (r.get("message") or {}).get("content") or ""
        if on_say:
            def pieces():
                plain = []  # some servers ignore "stream" and send one normal reply: collect it instead
                for line in _stream_lines(s["url"].rstrip("/") + "/chat/completions", {**body, "stream": True}, s):
                    if line == "data: [DONE]":
                        continue
                    if line.startswith("data:"):
                        choice = (json.loads(line[5:]).get("choices") or [{}])[0]
                        yield (choice.get("delta") or {}).get("content") or ""
                    else:
                        plain.append(line)
                if plain:
                    choice = (json.loads(NL.join(plain)).get("choices") or [{}])[0]
                    yield (choice.get("message") or {}).get("content") or ""
            return _streamed(pieces(), on_say)
        r = request("/chat/completions", body, s)
        if r["choices"][0].get("finish_reason") == "length":
            log.warning("the answer hit its length limit and was cut off")
        return r["choices"][0]["message"]["content"] or ""
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode(errors="replace")
        stripped = {k: v for k, v in body.items() if k not in OPTIONAL_PARAMS}
        if e.code in (400, 422) and stripped != body:
            log.info("server rejected optional params (%s); retrying without them", detail)
            return chat(stripped, s, on_say)  # the prompt still asks for JSON
        if e.code == 404:
            raise RuntimeError(f"The model server answered 404: either the model \"{body.get('model')}\" isn't on it "
                               "(check Settings), or the server or tunnel just went offline.") from None
        hint = (" Start Ollama with OLLAMA_CONTEXT_LENGTH=16384 (or bigger) to fix this."
                if "context size" in detail else "")
        raise RuntimeError(f"The model server returned {e.code}: {detail}{hint}") from None

def context_overflow(message):
    """(prompt tokens, context size) when a server says the request is too big for its context window."""
    m = re.search(r"request \((\d+) tokens\) exceeds the available context size \((\d+) tokens\)", message)
    return (int(m[1]), int(m[2])) if m else None

def list_models(s=None):
    return sorted(m["id"] for m in request("/models", s=s).get("data") or [])  # Ollama sends null when empty

last_page = [None]  # the page text read for this question, reused by the follow-up after a search
early = {"text": None, "handle": None}  # the spoken line, if speaking already started while streaming

def say_early(text):
    """Called mid-stream: start speaking the answer's first line right away."""
    if cancel.is_set():
        return
    early["text"], early["handle"] = text, speak(text)
    ui.put(("say_early", text))

def _same_line(a, b):
    a, b = (a or "").lower().rstrip(".! "), (b or "").lower().rstrip(".! ")
    return bool(a and b) and (a.startswith(b) or b.startswith(a))

def say_once(text):
    """Speak a line and wait, unless it's the line that streaming already started speaking."""
    if early["text"] and _same_line(early["text"], text):
        handle = early["handle"]
        early["text"] = early["handle"] = None
        speaker.wait(handle, cancel)
        return
    speak_wait(text)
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
            chat({"model": cfg["model"], "max_tokens": 1, "stream": False,
                  "messages": [{"role": "system", "content": SYSTEM + memory_prompt()},
                               {"role": "user", "content": "Ready?"}]})
            log.info("model warmed up in %.1fs", time.perf_counter() - t)
        except Exception as e:
            log.info("warm-up skipped: %s", e)
        finally:
            _warm["busy"] = False
    threading.Thread(target=run, daemon=True, name="prewarm").start()

def ask(text, past, region=None, extra="", reuse_page=False):
    if region:
        img, geom = grab_screen()
        full, crop = region_images(img, geom, region)
        # Measured on a 1080p screen: the model read 9 px text fine without the zoom, and the extra image
        # cost ~11 s. So zoom only when the screenshot is shrunk a lot (4K-class screens), where text is lost.
        zoom = max(img.size) / MAX_EDGE > 1.6
        images = [encode(full), encode(crop, 1024)] if zoom else [encode(full)]
        text += CIRCLE_NOTE if zoom else CIRCLE_NOTE.replace(" and shown zoomed in in the second image", "")
    else:
        b64, geom = screenshot()
        images = [b64]
    early["text"] = early["handle"] = None
    context = ""  # page text and search results: the part we can trim if the model's context is small
    if reuse_page:
        if last_page[0]:
            context += page_note(last_page[0])
    elif wants_page(text):  # after the screenshot, so the select-all highlight never shows in it
        last_page[0] = page = read_page()
        if page:
            context += page_note(page)
            ui.put(("notice_quiet", f"Read the whole page ({len(page.split())} words)."))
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
            raw = chat({
                "model": cfg["model"],
                "messages": [{"role": "system", "content": SYSTEM + memory_prompt()}, *past, user],
                "response_format": {"type": "json_schema", "json_schema": {"name": "reply", "schema": SCHEMA}},
                "temperature": 0.2,
                "max_tokens": 1500,  # room for a written answer + 5 steps; stops a rambling model running for minutes
                "stream": False,
            }, on_say=say_early)
            break
        except RuntimeError as e:
            fit = context_overflow(str(e))
            if not fit or not context or attempt:
                raise
            # The server's context window is too small for the page / search text: trim it and try once more.
            prompt_tokens, window = fit
            # leave ~900 tokens for the answer; English is ~4 chars a token, plus 10% to be sure it fits
            over_chars = int((prompt_tokens - (window - 900)) * 4 * 1.1)
            keep = max(0, len(context) - over_chars)
            log.warning("request was %d tokens but the model's context is %d; trimming %d chars of page/search text",
                        prompt_tokens, window, len(context) - keep)
            ui.put(("notice_quiet", f"Your model server only takes {window} tokens, so I cut the page / search text "
                                    "to fit. To fix it, start Ollama with OLLAMA_CONTEXT_LENGTH=16384."))
            context = context[:keep] + NL + "(cut short to fit the model's context window)"
    reply = parse_reply(raw)
    log.info("model answered in %.1fs: %r | steps: %s", time.perf_counter() - t, reply["say"],
             [(st["mark"], st["label"]) for st in reply["steps"]])
    if not reply["steps"] and '"steps"' not in raw:
        log.info("raw model output: %r", raw[:500])
    return reply, geom


NEXT_SYSTEM = """You are Pointy, operating the user's Windows PC to finish a task they asked for.
You see the screen as it is now. Reply with ONLY a JSON object:
{"say": str, "action": str, "bbox_2d": [x1, y1, x2, y2], "text": str, "label": str}
- "action": the single next action: "click", "double_click", "right_click", "type" (types "text" into the
  field at bbox_2d), "key" (presses "text", e.g. "enter", "ctrl+s"), "scroll_down", "scroll_up",
  "done" when the task is finished, or "stuck" when you can't see how to continue.
- "bbox_2d": where to act, on a 0-1000 scale of the screenshot; [] for key, done and stuck.
- "say": one short sentence for the user, e.g. "Opening Settings." or, when done, what you did.
- "label": 1-4 words naming what you act on.
Check "Done so far" first: if those actions already finished the task, answer "done". Never repeat an
action that is already listed unless the screen shows it is needed again.
Only act on things you can see. Never type passwords or payment details: say "stuck" and ask the user."""

NEXT_SCHEMA = {
    "type": "object",
    "properties": {
        "say": {"type": "string"},
        "action": {"type": "string", "enum": [*ACTIONS, "done", "stuck"]},
        "bbox_2d": {"type": "array", "items": {"type": "integer"}},
        "text": {"type": "string"},
        "label": {"type": "string"},
    },
    "required": ["say", "action", "bbox_2d", "text", "label"],
    "additionalProperties": False,
}

def ask_next(task, done):
    b64, geom = screenshot()
    progress = NL.join(f"{i}. {d}" for i, d in enumerate(done, 1)) or "nothing yet"
    raw = chat({
        "model": cfg["model"],
        "messages": [{"role": "system", "content": NEXT_SYSTEM + memory_prompt()}, {"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
            {"type": "text", "text": f"Task: {task}{NL}Done so far:{NL}{progress}{NL}What is the next action?"}]}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "next", "schema": NEXT_SCHEMA}},
        "temperature": 0.1,
        "max_tokens": 300,
        "stream": False,
    })
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        r = json.loads(m.group(0)) if m else {}
    except json.JSONDecodeError:
        r = {}
    act = parse_act(r, allowed=(*ACTIONS, "done", "stuck"))
    if act["action"] == "none":
        act["action"] = "stuck"
    return act, geom


# ---------- hands: doing actions ----------
_K = keyboard.Key
KEY_NAMES = {"enter": _K.enter, "return": _K.enter, "tab": _K.tab, "esc": _K.esc, "escape": _K.esc,
             "backspace": _K.backspace, "delete": _K.delete, "del": _K.delete, "space": _K.space,
             "up": _K.up, "down": _K.down, "left": _K.left, "right": _K.right, "home": _K.home, "end": _K.end,
             "pageup": _K.page_up, "pagedown": _K.page_down, "ctrl": _K.ctrl, "control": _K.ctrl,
             "shift": _K.shift, "alt": _K.alt, "win": _K.cmd, "windows": _K.cmd,
             **{f"f{i}": getattr(_K, f"f{i}") for i in range(1, 13)}}

def parse_keys(text):
    """"ctrl+s" -> [Key.ctrl, KeyCode('s')]; None if any part isn't a key we know."""
    parts = [p for p in text.lower().replace(" ", "").split("+") if p]
    keys = [KEY_NAMES.get(p) or (keyboard.KeyCode.from_char(p) if len(p) == 1 else None) for p in parts]
    return keys if keys and all(keys) else None

def perform(act, rect):
    from pynput import mouse
    m, kb, a = mouse.Controller(), keyboard.Controller(), act["action"]
    if rect:
        m.position = (round((rect[0] + rect[2]) / 2), round((rect[1] + rect[3]) / 2))
        time.sleep(0.08)
    if a == "click":
        m.click(mouse.Button.left)
    elif a == "double_click":
        m.click(mouse.Button.left, 2)
    elif a == "right_click":
        m.click(mouse.Button.right)
    elif a == "type":
        if rect:
            m.click(mouse.Button.left)
            time.sleep(0.15)
        kb.type(act["text"])
    elif a == "key":
        keys = parse_keys(act["text"])
        if not keys:
            raise RuntimeError(f"I don't know how to press {act['text']!r}.")
        for k in keys[:-1]:
            kb.press(k)
        kb.press(keys[-1])
        kb.release(keys[-1])
        for k in reversed(keys[:-1]):
            kb.release(k)
    elif a in ("scroll_down", "scroll_up"):
        m.scroll(0, -5 if a == "scroll_down" else 5)


# ---------- web search (keyless: DuckDuckGo's HTML results page) ----------
SEARCH_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
PAGE_TEXT_CHARS = 3000  # per fetched result page

def _get(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": SEARCH_UA, "Accept-Language": "en"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        if "html" not in (r.headers.get("Content-Type") or "text/html"):
            return ""  # a PDF, image or download: nothing to read here
        return r.read(1_500_000).decode(r.headers.get_content_charset() or "utf-8", "replace")

def _strip_tags(fragment):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", fragment)).split())

def parse_search_results(page, n=5):
    out = []
    pattern = r'class="result__a" href="([^"]+)"[^>]*>(.*?)</a>.*?class="result__snippet"[^>]*>(.*?)</a>'
    for href, title, snippet in re.findall(pattern, page, re.S):
        href = unescape(href)
        url = parse_qs(urlparse(href).query).get("uddg", [href])[0]
        if "duckduckgo.com/y.js" in url or not url.startswith("http"):
            continue  # ads and internal links
        out.append({"title": _strip_tags(title), "url": url, "snippet": _strip_tags(snippet)})
        if len(out) == n:
            break
    return out

def web_search(query, n=5):
    page = _get("https://html.duckduckgo.com/html/?" + urlencode({"q": query}))
    if "anomaly" in page.lower() and "result__a" not in page:
        raise RuntimeError("DuckDuckGo is asking for a captcha right now; try again in a few minutes.")
    return parse_search_results(page, n)

class _Readable(HTMLParser):
    """The visible text of a web page, without scripts, menus and footers."""
    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "aside", "button"}
    BLOCK = {"p", "div", "li", "h1", "h2", "h3", "h4", "tr", "br", "section", "article"}

    def __init__(self):
        super().__init__()
        self.depth, self.parts = 0, []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.depth += 1
        elif tag in self.BLOCK:
            self.parts.append(NL)

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.depth:
            self.depth -= 1

    def handle_data(self, data):
        if not self.depth:
            self.parts.append(data)

def page_text_from(url, limit=PAGE_TEXT_CHARS):
    try:
        raw = _get(url, timeout=6)
    except Exception as e:
        log.info("couldn't fetch %s: %s", url, e)
        return ""
    p = _Readable()
    try:
        p.feed(raw)
    except Exception:
        return ""
    lines = [" ".join(line.split()) for line in "".join(p.parts).splitlines()]
    return NL.join(line for line in lines if len(line) > 30)[:limit]  # drop menu crumbs and labels

def search_context(query):
    """Results plus the text of the top 2 pages, as a note for the model; None when nothing was found."""
    results = web_search(query)
    if not results:
        return None
    with ThreadPoolExecutor(2) as ex:
        texts = list(ex.map(page_text_from, [r["url"] for r in results[:2]]))
    lines = [f"{NL}{NL}Web search results for \"{query}\" (DuckDuckGo). Answer from these, and name the sites you used:"]
    for i, r in enumerate(results, 1):
        lines.append(f"[{i}] {r['title']} ({urlparse(r['url']).netloc}){NL}{r['snippet']}")
    for i, t in enumerate(texts, 1):
        if t:
            lines.append(f"{NL}Text from [{i}] {results[i - 1]['url']}:{NL}{t}")
    return {"note": NL.join(lines), "results": results}


# ---------- reading the whole page ----------
_u32, _k32 = ctypes.windll.user32, ctypes.windll.kernel32
_W = buddy.wt
_u32.GetForegroundWindow.restype = _W.HWND
_u32.GetClipboardData.restype = _W.HANDLE
_u32.GetClipboardData.argtypes = [_W.UINT]
_u32.SetClipboardData.restype = _W.HANDLE
_u32.SetClipboardData.argtypes = [_W.UINT, _W.HANDLE]
_u32.OpenClipboard.argtypes = [_W.HWND]
_u32.GetWindowThreadProcessId.argtypes = [_W.HWND, ctypes.POINTER(_W.DWORD)]
_u32.SetForegroundWindow.argtypes = [_W.HWND]
_u32.IsWindow.argtypes = [_W.HWND]
_k32.GlobalLock.restype = ctypes.c_void_p
_k32.GlobalLock.argtypes = [_W.HGLOBAL]
_k32.GlobalUnlock.argtypes = [_W.HGLOBAL]
_k32.GlobalAlloc.restype = _W.HGLOBAL
_k32.GlobalAlloc.argtypes = [_W.UINT, ctypes.c_size_t]
_k32.OpenProcess.restype = _W.HANDLE
_k32.QueryFullProcessImageNameW.argtypes = [_W.HANDLE, _W.DWORD, _W.LPWSTR, ctypes.POINTER(_W.DWORD)]
CF_UNICODETEXT = 13

# Apps where select-all + copy is safe and gives the document's text. Never terminals (Ctrl+C stops
# programs there) and never unknown apps.
COPY_APPS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe",
             "notepad.exe", "winword.exe", "wordpad.exe", "acrobat.exe", "acrord32.exe", "sumatrapdf.exe"}
PAGE_WORDS = ("summar", "explain", "understand", "page", "article", "document", "pdf", "email", "read",
              "whole", "entire", "full ", "everything", "tl;dr", "tldr", "below", "rest of", "key points",
              "what does this say", "what is this about")
MAX_PAGE_CHARS = 12000

def wants_page(text):
    t = text.lower()
    return any(w in t for w in PAGE_WORDS)

def _with_clipboard(fn):
    for _ in range(20):  # another app may hold the clipboard for a moment
        if _u32.OpenClipboard(None):
            try:
                return fn()
            finally:
                _u32.CloseClipboard()
        time.sleep(0.02)
    return None

def clipboard_text():
    def read():
        h = _u32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return None
        p = _k32.GlobalLock(h)
        try:
            return ctypes.wstring_at(p) if p else None
        finally:
            _k32.GlobalUnlock(h)
    return _with_clipboard(read)

def set_clipboard_text(text):
    data = text.encode("utf-16-le") + b"\0\0"
    h = _k32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE; the clipboard owns it after SetClipboardData
    p = _k32.GlobalLock(h)
    ctypes.memmove(p, data, len(data))
    _k32.GlobalUnlock(h)
    def write():
        _u32.EmptyClipboard()
        return bool(_u32.SetClipboardData(CF_UNICODETEXT, h))
    return _with_clipboard(write)

def window_pid(hwnd):
    pid = _W.DWORD()
    _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value

def process_name(hwnd):
    h = _k32.OpenProcess(0x1000, False, window_pid(hwnd))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf, size = ctypes.create_unicode_buffer(520), _W.DWORD(520)
        ok = _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
        return Path(buf.value).name.lower() if ok else ""
    finally:
        _k32.CloseHandle(h)

target_window = [None]  # the last window the user worked in that isn't Pointy

def note_foreground():
    h = _u32.GetForegroundWindow()
    if h and window_pid(h) != os.getpid():
        target_window[0] = h

def read_page():
    """The full text of the window the user is working in, via select-all + copy, with their
    clipboard put back. None when the app isn't on the safe list or the window can't be brought forward."""
    hwnd = target_window[0]
    if not hwnd or not _u32.IsWindow(hwnd):
        return None
    app = process_name(hwnd)
    if app not in COPY_APPS:
        log.info("not reading the page: %s isn't on the copy allowlist", app or "unknown app")
        return None
    if _u32.GetForegroundWindow() != hwnd:
        _u32.SetForegroundWindow(hwnd)
        time.sleep(0.25)
    if _u32.GetForegroundWindow() != hwnd:  # never send keys to a window we didn't mean
        log.info("not reading the page: couldn't bring %s to the front", app)
        return None
    old = clipboard_text()
    seq = _u32.GetClipboardSequenceNumber()
    kb = keyboard.Controller()
    with kb.pressed(keyboard.Key.ctrl):
        kb.press("a"); kb.release("a")
        time.sleep(0.05)
        kb.press("c"); kb.release("c")
    deadline = time.monotonic() + 1.5
    while _u32.GetClipboardSequenceNumber() == seq and time.monotonic() < deadline:
        time.sleep(0.03)
    text = clipboard_text() if _u32.GetClipboardSequenceNumber() != seq else None
    if old is not None:
        set_clipboard_text(old)
    if not text or len(text.strip()) < 200:  # a text box or the address bar was focused, not the page
        log.info("page copy from %s gave %d chars; using the screenshot only", app, len(text or ""))
        return None
    text = "\n".join(line.rstrip() for line in text.strip().splitlines() if line.strip())
    log.info("read the page from %s: %d chars", app, len(text))
    return text

def page_note(text):
    cut = len(text) > MAX_PAGE_CHARS
    return (f"\n\nFull text of the window they're looking at, including parts scrolled out of view"
            f"{' (cut short, it is longer)' if cut else ''}:\n\"\"\"\n{text[:MAX_PAGE_CHARS]}\n\"\"\"")


# ---------- mouth ----------
_PS = "Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer"
# One PowerShell process that stays running and speaks each line it's sent, then prints "done".
# Starting PowerShell takes ~0.5-1 s, so starting it once removes the pause between spoken steps.
# Lines are JSON with ASCII escapes, so no text can break the script or the encoding.
_SPEAK_LOOP = _PS + """
while ($true) {
  $line = [Console]::In.ReadLine()
  if ($line -eq $null) { break }
  $m = $line | ConvertFrom-Json
  if ($m.voice) { try { $s.SelectVoice([string]$m.voice) } catch {} }
  $s.Rate = [int]$m.rate
  $s.Volume = [int]$m.volume
  [Console]::Out.WriteLine('start ' + $m.id)
  [Console]::Out.Flush()
  $s.Speak([string]$m.text)
  [Console]::Out.WriteLine('done ' + $m.id)
  [Console]::Out.Flush()
}"""

class Speaker:
    def __init__(self):
        self.proc, self.lines, self.busy, self.volume = None, queue.Queue(), 0, 100
        self.lock, self.next_id = threading.Lock(), 0
        self.started = {}  # line id -> when the engine began speaking it (for measuring delay)

    def _start(self):
        self.proc = subprocess.Popen(["powershell", "-NoProfile", "-Command", _SPEAK_LOOP],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="ascii",
                                     errors="replace", creationflags=subprocess.CREATE_NO_WINDOW)
        lines, proc = queue.Queue(), self.proc
        def read():
            for ln in proc.stdout:
                ln = ln.strip()
                if ln.startswith("start "):
                    self.started[ln[6:]] = time.perf_counter()
                else:
                    lines.put(ln)
        threading.Thread(target=read, daemon=True, name="speech-reader").start()
        self.lines, self.busy = lines, 0
        # A fresh engine loads the voice on its first sentence: do that now, silently, not on the user's answer.
        self.proc.stdin.write(json.dumps({"id": "warmup", "text": " ", "voice": cfg["voice"], "rate": 0, "volume": 0}) + NL)
        self.proc.stdin.flush()

    def warm_up(self):
        with self.lock:
            if not self.proc or self.proc.poll() is not None:
                self._start()

    def say(self, text, voice, rate):
        """Start speaking; interrupts anything still being said. Returns a handle for wait()."""
        with self.lock:
            if self.busy:
                self._kill()  # killing is the only instant way to stop System.Speech mid-sentence
            if not self.proc or self.proc.poll() is not None:
                self._start()
            self.next_id += 1
            line_id = str(self.next_id)
            msg = json.dumps({"id": line_id, "text": text, "voice": voice, "rate": int(rate), "volume": self.volume})
            try:
                self.proc.stdin.write(msg + NL)
                self.proc.stdin.flush()
            except OSError:  # the engine died: start a fresh one and try once more
                self._start()
                self.proc.stdin.write(msg + NL)
                self.proc.stdin.flush()
            self.busy += 1
            return self.proc, self.lines, line_id

    def wait(self, handle, stop_event):
        proc, lines, line_id = handle
        while True:
            try:
                if lines.get(timeout=0.05) == "done " + line_id:
                    with self.lock:
                        if self.proc is proc:
                            self.busy = max(0, self.busy - 1)
                    return True
            except queue.Empty:
                if stop_event.is_set():
                    self.stop()
                    return False
                if proc.poll() is not None:  # killed by stop() or a newer answer
                    return False

    def stop(self):
        with self.lock:
            if self.busy:
                self._kill()

    def _kill(self):
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
        self._start()  # have a fresh engine warming up now, so the next answer isn't delayed by startup

speaker = Speaker()

def stop_speaking():
    speaker.stop()

def speak(text, voice=None, rate=None):
    voice = cfg["voice"] if voice is None else voice
    rate = cfg["rate"] if rate is None else rate
    return speaker.say(text, voice, rate)

def cursor_pos():
    p = buddy.wt.POINT()
    buddy.user32.GetCursorPos(buddy.ctypes.byref(p))
    return p.x, p.y


def speak_wait(text):
    """Speak and block until done, Esc, or a new question (both set `cancel`)."""
    if not text:
        return
    speaker.wait(speak(text), cancel)

def installed_voices():
    out = subprocess.run(["powershell", "-NoProfile", "-Command",
                          _PS + "; $s.GetInstalledVoices() | % { $_.VoiceInfo.Name }"],
                         capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW).stdout
    return [v for v in out.splitlines() if v.strip()]


# ---------- ears ----------
_whisper, _whisper_name, _whisper_cpu = None, None, False
_whisper_lock = threading.Lock()

def whisper():
    """Load (or reload after a settings change) the speech model. GPU first; CPU if the GPU can't."""
    global _whisper, _whisper_name, _whisper_cpu
    with _whisper_lock:
        name = cfg["whisper"]
        if _whisper is None or _whisper_name != name:
            from faster_whisper import WhisperModel
            try:
                device = "cpu" if _whisper_cpu else "auto"
                try:
                    _whisper = WhisperModel(name, device=device, compute_type="int8", local_files_only=True)
                except Exception:  # not downloaded yet (or a new size picked): fetch it once
                    _whisper = WhisperModel(name, device=device, compute_type="int8")
            except Exception:
                if _whisper_cpu:
                    raise
                log.exception("speech model failed to load on the GPU; using the CPU")
                _whisper_cpu = True
                _whisper = WhisperModel(name, device="cpu", compute_type="int8")
            _whisper_name = name
        return _whisper

def transcribe(audio):
    global _whisper, _whisper_cpu
    english_only = cfg["whisper"].endswith(".en")
    opts = {"language": "en"} if english_only else {"task": "translate"}  # any language -> English text
    def run():
        segs, _ = whisper().transcribe(audio, vad_filter=True, **opts)
        return " ".join(s.text for s in segs).strip()  # segs is lazy: errors surface here
    try:
        return run()
    except Exception:
        if _whisper_cpu:
            raise
        # Missing CUDA libraries (cuBLAS/cuDNN) only show up on the first real transcription.
        log.exception("speech-to-text failed on the GPU; switching to the CPU")
        with _whisper_lock:
            _whisper_cpu, _whisper = True, None
        return run()


class Mic:
    """Owns the input stream. Keeps a reference (a garbage-collected stream crashes
    PortAudio), reopens it after a device change, and degrades to typing-only."""

    def __init__(self):
        self.stream, self.missing = None, False
        self.chunks, self.recording, self.level, self.started = [], threading.Event(), 0.0, 0.0
        self.mode = "ask"

    @property
    def ok(self):
        return self.stream is not None and self.stream.active

    def _on_audio(self, data, *_):
        if self.recording.is_set():
            self.chunks.append(data.copy())
            self.level = min(1.0, float(np.sqrt(np.mean(data ** 2))) * 9)
        else:
            self.level = 0.0

    def ensure(self):
        if self.ok:
            return
        if self.stream is not None:
            try:
                self.stream.close()
            except Exception:
                pass
            self.stream = None
            sd._terminate()  # rescan devices so a newly plugged mic is found
            sd._initialize()
        try:
            stream = sd.InputStream(samplerate=RATE, channels=1, dtype="float32", callback=self._on_audio)
            stream.start()
            self.stream = stream
            if self.missing:
                self.missing = False
                ui.put(("notice", "Microphone connected."))
        except Exception as e:
            if not self.missing:
                self.missing = True
                log.warning("no usable microphone: %s", e)
                ui.put(("notice", "No microphone found. You can still type questions in the Pointy window."))

    def start(self, mode="ask"):
        self.chunks.clear()
        self.mode = mode  # "ask" a question, or "dictate" text into the active app
        self.started = time.monotonic()
        self.recording.set()

    def stop(self):
        self.recording.clear()
        audio, self.chunks = self.chunks, []
        return audio

mic = Mic()


def guarded(fn):
    """pynput stops its listener for good if a callback raises; log instead."""
    def wrapper(*a):
        try:
            fn(*a)
        except Exception:
            log.exception("keyboard handler failed")
    return wrapper

held = set()  # keys currently down, as pynput reports them
stroke = []   # mouse path while asking, for circle-to-ask (appended by the UI thread)
MODES = {"ask": "hotkey", "dictate": "dictate_hotkey"}  # recording mode -> its setting
LISTEN_STATE = {"ask": "listening", "dictate": "dictating"}

def combo_held(setting):
    return all(held & group for group in HOTKEYS[cfg[setting]])

def in_combo(key, setting):
    return any(key in group for group in HOTKEYS[cfg[setting]])

@guarded
def on_press(key, injected=False, *_):  # pynput 1.8 passes an "injected" flag
    if injected:  # keys Pointy itself sends (Ctrl+V when dictating) aren't the user's
        return
    held.add(key)
    if key == keyboard.Key.esc:
        ui.put(("escape", None))
    if mic.recording.is_set():
        if not in_combo(key, MODES[mic.mode]):  # e.g. Ctrl+Shift+T: they're using a shortcut, not talking
            mic.stop()
            ui.put(("state", rest_state()))
        return
    if paused.is_set():
        return
    for mode, setting in MODES.items():
        if combo_held(setting):
            cancel.set()     # stop presenting the previous answer
            stop_speaking()  # otherwise the mic hears Pointy's own voice
            if not mic.ok:
                ui.put(("notice", "No microphone found. You can still type questions in the Pointy window."))
                return
            stroke.clear()
            mic.start(mode)
            ui.put(("state", LISTEN_STATE[mode]))
            if mode == "ask":
                prewarm()  # the model gets ready while they're still speaking
            return

@guarded
def on_release(key, injected=False, *_):
    if injected:
        return
    held.discard(key)
    if mic.recording.is_set() and in_combo(key, MODES[mic.mode]) and not combo_held(MODES[mic.mode]):
        mode, audio = mic.mode, mic.stop()
        if audio and time.monotonic() - mic.started >= MIN_TALK:
            if mode == "ask":
                region = circled_region(list(stroke))
                ui.put(("stroke", region))
                jobs.put(("voice", {"audio": audio, "region": region}))
            else:
                jobs.put(("dictate", audio))
        else:
            ui.put(("state", rest_state()))


# ---------- the worker: one question at a time ----------
awaiting = threading.Event()  # an action is waiting for Enter / Esc
approved = threading.Event()

def wait_for_go(cursor_at):
    """Ask mode: wait for Enter (go) or Esc (stop). Auto mode: a 1.5 s window to stop it,
    by pressing Esc or simply moving the mouse."""
    if cfg["confirm_actions"]:
        approved.clear()
        awaiting.set()
        try:
            while not approved.is_set():
                if cancel.is_set():
                    return False
                time.sleep(0.05)
            return True
        finally:
            awaiting.clear()
    t0 = time.monotonic()
    while time.monotonic() - t0 < 1.5:
        x, y = cursor_pos()
        if cancel.is_set() or abs(x - cursor_at[0]) + abs(y - cursor_at[1]) > 40:
            cancel.set()
            return False
        time.sleep(0.05)
    return True

def key_filter(listener, msg, data):
    """While an action waits for approval, Enter and Esc belong to Pointy and don't reach the app."""
    if awaiting.is_set() and data.vkCode in (0x0D, 0x1B):  # VK_RETURN, VK_ESCAPE
        if msg in (0x100, 0x104):  # WM_KEYDOWN, WM_SYSKEYDOWN
            if data.vkCode == 0x0D:
                approved.set()
            else:
                cancel.set()
                ui.put(("escape", None))
        listener.suppress_event()
    return True

def act_loop(task, reply, geom):
    """Do a task one action at a time: show it, wait for approval, do it, look again."""
    act, done = reply["act"], []
    ui.put(("state", "acting"))
    if reply["say"] and not _same_line(early["text"], reply["say"]):
        speak(reply["say"])
    ending = None
    for _ in range(MAX_ACTIONS):
        if cancel.is_set():
            ending = "Stopped."
            break
        if act["action"] in ("done", "stuck", "none"):
            ending = act["say"] or ("Done." if act["action"] == "done" else
                                    "I'm not sure how to go on from here. Can you take it from here?")
            break
        if done and describe(act) == done[-1]:  # same action again: the last one changed nothing
            ending = f"I already did \"{done[-1]}\" and nothing changed, so I stopped there."
            break
        rect = to_rect(act["box"], geom) if act["box"] else None
        if act["action"] in POINTER_ACTIONS and rect is None:
            ending = f"I can't see where to {describe(act).lower()}."
            break
        ui.put(("act_preview", (act, rect, cfg["confirm_actions"])))
        if act["say"]:
            speak(act["say"])
        if not wait_for_go(cursor_pos()):
            ending = "Stopped."
            break
        ui.put(("act_clear", None))
        time.sleep(0.15)
        perform(act, rect)
        done.append(describe(act))
        log.info("did: %s", done[-1])
        time.sleep(1.5)  # let the app react before looking again
        result = run_cancellable(lambda: ask_next(task, done))
        if result is None:
            ending = "Stopped."
            break
        act, geom = result
        log.info("next action: %s %r", act["action"], act["label"] or act["text"])
    else:
        ending = f"I stopped after {MAX_ACTIONS} actions. Tell me if you want me to keep going."
    summary = ending + (f" ({len(done)} action{'s' if len(done) != 1 else ''})" if done else "")
    history.append({"role": "assistant", "content": "Actions: " + "; ".join(done) + ". " + ending})
    del history[:-12]
    speak(ending)
    ui.put(("act_end", (summary, done)))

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
        if cancel.is_set():
            log.info("question cancelled")
            return None
    if "err" in box:
        raise box["err"]
    return box["ok"]

def answer(text, region=None):
    ui.put(("log", ("You", text)))
    ui.put(("state", "thinking"))
    if region:
        log.info("asked about a circled area %s", tuple(round(v) for v in region))
    result = run_cancellable(lambda: ask(text, list(history), region))
    if result is None:
        ui.put(("state", rest_state()))
        return
    reply, geom = result
    if reply.get("search") and cfg["web_search"]:
        query = reply["search"]
        log.info("searching the web for %r", query)
        ui.put(("state", "searching"))
        ui.put(("notice_quiet", f"Searching the web for \"{query}\"..."))
        try:
            found = run_cancellable(lambda: search_context(query))
        except Exception as e:
            log.exception("web search failed")
            found = None
            ui.put(("notice_quiet", f"Web search didn't work: {e}"))
        if cancel.is_set():
            ui.put(("state", rest_state()))
            return
        if found:
            ui.put(("state", "thinking"))
            note = found["note"] + NL + "(You already searched; set \"search\" to \"\" now.)"
            result = run_cancellable(lambda: ask(text, list(history), region, extra=note, reuse_page=True))
            if result is None:
                ui.put(("state", rest_state()))
                return
            reply, geom = result
            reply["search"] = ""
            sources = [f"{i}. {r['title']} ({urlparse(r['url']).netloc})" for i, r in enumerate(found["results"][:3], 1)]
            ui.put(("sources", sources))
    if reply.get("remember") or reply.get("forget"):
        added, removed = remember(reply.get("remember", []), reply.get("forget", []))
        if added or removed:
            log.info("memory: added %s, removed %s", added, removed)
            ui.put(("memory", (added, removed)))
    history.extend([{"role": "user", "content": text}, {"role": "assistant", "content": answer_text(reply)}])
    del history[:-12]  # ponytail: last 6 exchanges, text only; add summaries if you want long memory
    if reply.get("task"):
        task_jobs.put(reply["task"])
        if task_running.is_set():
            ui.put(("notice_quiet", "Another background task is running; this one starts when it's done."))
    if (reply.get("act") or {}).get("action") in ACTIONS:
        act_loop(text, reply, geom)
    else:
        present(reply, geom)

def present(reply, geom):
    """Speak the intro, then show and speak each step in turn. The UI thread does the drawing."""
    steps = reply["steps"]
    ui.put(("answer", reply))
    sk = reply.get("sketch")
    if sk:
        ui.put(("sketch", sk))
    say_once(reply["say"])
    if sk and sk["kind"] == "flow":
        for n in sk["nodes"]:
            if cancel.is_set():
                return
            ui.put(("sketch_part", n))
            say_once(n["say"])
            if not n["say"]:
                time.sleep(0.9)  # let a box without a sentence finish drawing
    if sk:
        ui.put(("sketch_done", None))
    for i, st in enumerate(steps):
        if cancel.is_set():
            return
        rect = to_rect(st["box"], geom) if st["box"] else None
        ui.put(("step", (i, len(steps), st, rect)))
        say_once(st["say"])
        if not st["say"]:
            time.sleep(1.2)  # give a silent mark a moment on screen
    if not cancel.is_set():
        ui.put(("done", None))

def worker():
    while True:
        kind, data = jobs.get()
        try:
            if kind == "note":  # something to keep in the conversation (e.g. a finished background task)
                history.append({"role": "assistant", "content": data})
                del history[:-12]
                continue
            if kind == "clear":
                history.clear()
                continue
            cancel.clear()
            text, region = data, None
            if kind in ("voice", "dictate"):
                if isinstance(data, dict):
                    data, region = data["audio"], data.get("region")
                ui.put(("state", "thinking"))
                audio = np.concatenate(data).flatten()
                t = time.perf_counter()
                text = transcribe(audio)
                log.info("heard %.1fs of audio in %.1fs (%s, %s): %r", len(audio) / RATE,
                         time.perf_counter() - t, cfg["whisper"], kind, text)
                if not text or cancel.is_set():
                    ui.put(("state", rest_state()))
                    continue
                if kind == "dictate":
                    ui.put(("type", text))
                    continue
            answer(text, region)
        except Exception as e:
            log.exception("question failed")
            ui.put(("reply", (str(e) if isinstance(e, RuntimeError) else f"Something went wrong: {e}", None, None)))

def documents_folder():
    """The user's real Documents folder (it may have been moved, e.g. into OneDrive)."""
    buf = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0:  # CSIDL_PERSONAL
        return Path(buf.value)
    return Path.home() / "Documents"

TASKS_ROOT = documents_folder() / APP / "Tasks"
task_jobs = queue.Queue()
task_stop = threading.Event()
task_running = threading.Event()

def task_worker():
    while True:
        job = task_jobs.get()
        task_stop.clear()
        task_running.set()
        folder = None
        try:
            folder = tasks.task_folder(TASKS_ROOT, job)
            log.info("background task started in %s: %r", folder, job)
            ui.put(("task_start", (job, str(folder))))
            result = tasks.run_task(job, folder, chat, web_search, page_text_from, repair_json,
                                    lambda line: ui.put(("task_progress", line)), task_stop, cfg["model"])
        except Exception as e:
            log.exception("background task failed")
            result = {"ok": False, "summary": f"The task stopped with an error: {e}",
                      "files": [p.name for p in Path(folder).iterdir()] if folder else [], "turns": 0}
        finally:
            task_running.clear()
        log.info("background task ended after %d turns: %s", result["turns"], result["summary"])
        jobs.put(("note", f"(Background task \"{job}\" finished: {result['summary']} "
                          f"Files: {', '.join(result['files']) or 'none'}.)"))
        ui.put(("task_done", (job, str(folder) if folder else "", result)))

def start_worker():
    threading.Thread(target=worker, daemon=True, name="worker").start()
    threading.Thread(target=task_worker, daemon=True, name="tasks").start()


# ---------- the notch: a pill at the top-centre that expands into the panel ----------
STATUS = {"idle": "Ready", "listening": "Listening", "dictating": "Dictating", "thinking": "Thinking",
          "paused": "Paused", "acting": "Working", "searching": "Searching"}
HEX = lambda rgb: "#%02x%02x%02x" % rgb
DOT = {"idle": HEX(buddy.MARIGOLD), "listening": HEX(buddy.CORAL), "dictating": HEX(buddy.CORAL),
       "acting": HEX(buddy.MARIGOLD), "searching": HEX(buddy.MARIGOLD),
       "thinking": HEX(buddy.MARIGOLD), "paused": HEX(buddy.SLATE)}
DOT_DIM = "#6b5a24"   # thinking pulses between marigold and this
BG = HEX(buddy.INK)   # same ink as the buddy's speech bubbles
BG_RAISED = "#26365a" # chat log and other inset surfaces
TEXT = HEX(buddy.PAPER)
MUTED = "#9aa3b8"
UI_FONT = "Segoe UI"  # upgraded to Segoe UI Variable once Tk is running, if installed
ICON_FONT = "Segoe MDL2 Assets"  # Segoe Fluent Icons on Windows 11
SUGGESTIONS = ["What am I looking at?", "Explain the error on my screen", "Where do I find the settings here?"]


class Notch:
    PILL = (300, 42)     # design px; scaled by DPI
    PANEL = (460, 740)
    TOP_GAP = 10

    def __init__(self, root):
        global UI_FONT, ICON_FONT
        fams = set(tk.font.families())
        if "Segoe UI Variable Text" in fams:
            UI_FONT = "Segoe UI Variable Text"
        if "Segoe Fluent Icons" in fams:
            ICON_FONT = "Segoe Fluent Icons"
        self.root, self.s = root, buddy.DPI
        self.state, self.expanded, self.anim, self.passive = "idle", False, None, False
        root.title(APP)
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg=BG)
        sv_ttk.set_theme("dark")
        style = ttk.Style()
        for name in ("TFrame", "TLabel", "TCheckbutton", "Switch.TCheckbutton", "Horizontal.TScale", "TScale"):
            style.configure(name, background=BG)
        style.configure("TLabel", foreground=TEXT)
        self._place(*self.PILL)
        root.update_idletasks()
        try:  # Windows 11: smooth rounded corners + hairline border on a borderless window
            hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(ctypes.c_int(2)), 4)
            ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, 0x11)  # WDA_EXCLUDEFROMCAPTURE
        except Exception:
            log.info("rounded corners unavailable (needs Windows 11)")

        self.pill = self._build_pill()
        self.panel = self._build_panel()
        self.pill.pack(fill="both", expand=True)
        root.bind("<FocusOut>", lambda _e: root.after(150, self._maybe_collapse))
        root.bind("<Escape>", lambda _e: self.collapse())
        self.hint()

    # --- geometry & motion ---
    def _px(self, v):
        return round(v * self.s)

    def _place(self, w, h):
        W, H = self._px(w), self._px(h)
        x = (self.root.winfo_screenwidth() - W) // 2
        self.root.geometry(f"{W}x{H}+{x}+{self._px(self.TOP_GAP)}")

    def _animate(self, frm, to, done, dur=0.18):
        if self.anim:
            self.root.after_cancel(self.anim)
        t0 = time.perf_counter()
        def frame():
            t = min(1.0, (time.perf_counter() - t0) / dur)
            e = 1 - (1 - t) ** 3  # ease out
            self._place(frm[0] + (to[0] - frm[0]) * e, frm[1] + (to[1] - frm[1]) * e)
            if t < 1:
                self.anim = self.root.after(12, frame)
            else:
                self.anim = None
                done()
        frame()

    def write_link(self, text, action):
        """A clickable line in the chat (e.g. "Open folder", "Stop task")."""
        tag = f"link{id(action)}{time.monotonic_ns()}"
        self.log.config(state="normal")
        self.log.insert("end", text, (tag,))
        self.log.insert("end", "\n")
        self.log.config(state="disabled")
        self.log.tag_config(tag, foreground=DOT["idle"], underline=True)
        self.log.tag_bind(tag, "<Button-1>", lambda _e: action())
        self.log.tag_bind(tag, "<Enter>", lambda _e: self.log.config(cursor="hand2"))
        self.log.tag_bind(tag, "<Leave>", lambda _e: self.log.config(cursor="arrow"))
        self.log.see("end")

    def set_pill_hint(self, text=None):
        """Something worth knowing at a glance (a task running, an answer waiting); None resets it."""
        if text:
            self.pill_hint.config(text=text, fg=DOT["idle"])
        else:
            self.pill_hint.config(text=f"Hold {cfg['hotkey']} to ask", fg=MUTED)

    def flag_unread(self):
        """A full answer is waiting in the chat: the pill says so, in marigold, until it's opened."""
        if not self.expanded:
            self.pill_hint.config(text="Full answer ready: click to read", fg=DOT["idle"])

    def _clear_unread(self):
        self.set_pill_hint("Working on a task..." if task_running.is_set() else None)

    def expand(self, tab="chat", focus=True):
        """Open the panel. focus=False shows an answer without taking the keyboard from the
        app the user is working in (they close it with Esc, the chevron, or their next question)."""
        self.show(tab)
        self._clear_unread()
        self.passive = not focus
        if self.expanded:
            if focus:
                self.root.focus_force()
            return
        self.expanded = True
        self.pill.pack_forget()
        def opened():
            self.panel.pack(fill="both", expand=True)
            self.log.see("end")
            if focus:
                self.root.focus_force()
                if tab == "chat":
                    self.entry.focus_set()
        self._animate(self.PILL, self.PANEL, opened)

    def collapse(self):
        if not self.expanded:
            return
        self.expanded = False
        self.panel.pack_forget()
        self._animate(self.PANEL, self.PILL, lambda: self.pill.pack(fill="both", expand=True))

    def _maybe_collapse(self):
        if self.expanded and self.root.focus_displayof() is None:  # focus went to another app
            self.collapse()

    # --- pieces ---
    def _mark(self, parent, size=1.0):
        w, h = self._px(16 * size), self._px(19 * size)
        c = tk.Canvas(parent, width=w, height=h, highlightthickness=0, bg=BG)
        c.create_polygon(w / 2, 1, w - 1, h - 2, w / 2, h * 0.79, 1, h - 2,
                         fill=DOT["idle"], outline="white", width=max(1, self._px(1.2)))
        return c

    def _dot(self, parent):
        d = self._px(8)
        c = tk.Canvas(parent, width=d + 2, height=d + 2, highlightthickness=0, bg=BG)
        c.dot = c.create_oval(1, 1, d, d, fill=DOT["idle"], outline="")
        return c

    def _build_pill(self):
        f = tk.Frame(self.root, bg=BG, cursor="hand2")
        mark = self._mark(f)
        mark.pack(side="left", padx=(self._px(16), self._px(10)))
        self.pill_status = tk.Label(f, text="Ready", bg=BG, fg=TEXT, font=("Bahnschrift SemiBold", 11))
        self.pill_status.pack(side="left")
        self.pill_dot = self._dot(f)
        self.pill_dot.pack(side="left", padx=(self._px(8), 0))
        self.pill_hint = tk.Label(f, text=f"Hold {cfg['hotkey']} to ask", bg=BG, fg=MUTED, font=(UI_FONT, 9))
        self.pill_hint.pack(side="right", padx=(0, self._px(16)))
        for w in (f, mark, self.pill_status, self.pill_dot, self.pill_hint):
            w.bind("<Button-1>", lambda _e: self.expand())
        return f

    def _tab_label(self, parent, text, name):
        lbl = tk.Label(parent, text=text, bg=BG, fg=MUTED, font=(UI_FONT, 10), cursor="hand2")
        lbl.bind("<Button-1>", lambda _e: self.show(name))
        return lbl

    def _build_panel(self):
        p = tk.Frame(self.root, bg=BG)
        head = tk.Frame(p, bg=BG)
        head.pack(fill="x", padx=self._px(16), pady=(self._px(12), self._px(4)))
        self._mark(head).pack(side="left", padx=(0, self._px(10)))
        tk.Label(head, text=APP, bg=BG, fg=TEXT, font=("Bahnschrift SemiBold", 14)).pack(side="left")
        self.dot = self._dot(head)
        self.dot.pack(side="left", padx=(self._px(10), self._px(5)))
        self.status = tk.Label(head, text="Ready", bg=BG, fg=MUTED, font=(UI_FONT, 9))
        self.status.pack(side="left")
        close = tk.Label(head, text="\uE70E", bg=BG, fg=MUTED, font=(ICON_FONT, 10), cursor="hand2")
        close.pack(side="right", padx=(self._px(12), 0))
        close.bind("<Button-1>", lambda _e: self.collapse())
        self.tabs = {"settings": self._tab_label(head, "Settings", "settings"),
                     "memory": self._tab_label(head, "Memory", "memory"),
                     "chat": self._tab_label(head, "Chat", "chat")}
        for lbl in self.tabs.values():
            lbl.pack(side="right", padx=(self._px(10), 0))

        self.pages = {"chat": self._chat_tab(p), "memory": self._memory_tab(p), "settings": self._settings_tab(p)}
        self.show("chat")
        return p

    def show(self, name):
        for key, page in self.pages.items():
            page.pack_forget()
            self.tabs[key].config(fg=DOT["idle"] if key == name else MUTED)
        self.pages[name].pack(fill="both", expand=True)

    def set_status(self, state):
        self.state = state
        for lbl in (self.status, self.pill_status):
            lbl.config(text=STATUS[state])
        for dot in (self.dot, self.pill_dot):
            dot.itemconfig(dot.dot, fill=DOT[state])

    def tick(self, now):
        if self.state == "thinking":
            fill = DOT["thinking"] if int(now * 2.5) % 2 else DOT_DIM
            for dot in (self.dot, self.pill_dot):
                dot.itemconfig(dot.dot, fill=fill)

    # --- memory ---
    def _memory_tab(self, parent):
        f = ttk.Frame(parent, padding=(self._px(18), self._px(8), self._px(18), self._px(16)))
        tk.Label(f, text="What Pointy remembers about you", bg=BG, fg=TEXT,
                 font=("Segoe UI Semibold", 11)).pack(anchor="w")
        tk.Label(f, text="Say \"remember that...\" or \"forget that...\". Stored on this PC and sent to your "
                         "model server with each question.", bg=BG, fg=MUTED, font=(UI_FONT, 9),
                 wraplength=self._px(400), justify="left").pack(anchor="w", pady=(2, self._px(10)))
        box = tk.Frame(f, bg=BG_RAISED)
        box.pack(fill="both", expand=True)
        self.mem_canvas = tk.Canvas(box, bg=BG_RAISED, highlightthickness=0)
        bar = ttk.Scrollbar(box, command=self.mem_canvas.yview)
        self.mem_canvas.config(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.mem_canvas.pack(side="left", fill="both", expand=True)
        self.mem_list = tk.Frame(self.mem_canvas, bg=BG_RAISED)
        win = self.mem_canvas.create_window(0, 0, window=self.mem_list, anchor="nw")
        self.mem_list.bind("<Configure>", lambda _e: self.mem_canvas.config(scrollregion=self.mem_canvas.bbox("all")))
        self.mem_canvas.bind("<Configure>", lambda e: self.mem_canvas.itemconfig(win, width=e.width))
        ttk.Button(f, text="Forget everything", command=self._forget_all).pack(anchor="e", pady=(self._px(10), 0))
        self.refresh_memory()
        return f

    def refresh_memory(self):
        for w in self.mem_list.winfo_children():
            w.destroy()
        items = load_memories()
        if not items:
            tk.Label(self.mem_list, text="Nothing yet. Tell Pointy about yourself, or say \"remember that...\".",
                     bg=BG_RAISED, fg=MUTED, font=(UI_FONT, 10), wraplength=self._px(360),
                     justify="left").pack(anchor="w", padx=self._px(14), pady=self._px(12))
            return
        for m in reversed(items):  # newest first
            row = tk.Frame(self.mem_list, bg=BG_RAISED)
            row.pack(fill="x", padx=self._px(14), pady=(self._px(8), 0))
            forget = tk.Label(row, text="Forget", bg=BG_RAISED, fg=MUTED, font=(UI_FONT, 9), cursor="hand2")
            forget.pack(side="right", padx=(self._px(10), 0))
            forget.bind("<Button-1>", lambda _e, i=m["id"]: (remember([], [i]), self.refresh_memory()))
            tk.Label(row, text=m["text"], bg=BG_RAISED, fg=TEXT, font=(UI_FONT, 10), anchor="w", justify="left",
                     wraplength=self._px(300)).pack(side="left", fill="x", expand=True)

    def _forget_all(self):
        forget_all()
        self.refresh_memory()

    # --- chat ---
    def _chat_tab(self, parent):
        f = ttk.Frame(parent, padding=(self._px(14), self._px(6), self._px(14), self._px(14)))
        box = tk.Frame(f, bg=BG_RAISED)
        box.pack(fill="both", expand=True)
        self.log = tk.Text(box, wrap="word", state="disabled", relief="flat", height=10,
                           font=(UI_FONT, 10), bg=BG_RAISED, fg=TEXT, padx=self._px(14), pady=self._px(10),
                           borderwidth=0, spacing1=2, spacing3=2, cursor="arrow", highlightthickness=0)
        bar = ttk.Scrollbar(box, command=self.log.yview)
        self.log.config(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)
        self.log.tag_config("You", foreground=MUTED, font=(UI_FONT, 9, "bold"), spacing1=10)
        self.log.tag_config(APP, foreground=DOT["idle"], font=("Bahnschrift SemiBold", 10), spacing1=10)
        self.log.tag_config("dim", foreground=MUTED)
        self.log.tag_config("bullet", lmargin1=self._px(4), lmargin2=self._px(18), spacing1=3)

        self.chips = ttk.Frame(f)
        self.chips.pack(fill="x", pady=(self._px(10), 0))
        ttk.Label(self.chips, text="Try asking", foreground=MUTED).pack(anchor="w", pady=(0, 4))
        for q in SUGGESTIONS:
            ttk.Button(self.chips, text=q, command=lambda q=q: self.send(q)).pack(anchor="w", pady=2)

        row = ttk.Frame(f)
        row.pack(fill="x", pady=(self._px(10), 0))
        self.entry = ttk.Entry(row, font=(UI_FONT, 10))
        self.entry.pack(side="left", fill="x", expand=True)
        self.entry.bind("<Return>", lambda _e: self.send())
        ttk.Button(row, text="Ask", style="Accent.TButton", command=self.send).pack(side="left", padx=(8, 0))
        ttk.Button(f, text="Clear conversation", command=self.clear).pack(anchor="e", pady=(8, 0))
        return f

    def hint(self):
        self.write("dim", f"Hold {cfg['hotkey']} and ask about anything on your screen, or type below. "
                          f"Circle something with the mouse while you ask to ask about just that. "
                          f"Hold {cfg['dictate_hotkey']} to dictate: what you say is typed into the app you're in. "
                          f"Press Esc to cancel a question or dismiss an answer.\n\n"
                          f"Answering with {cfg['model']} via {cfg['provider']}.\n")

    def write(self, tag, text):
        self.log.config(state="normal")
        if tag in ("You", APP):
            self.log.insert("end", tag + "\n", tag)
        if tag == "dim":
            self.log.insert("end", text, "dim")
        else:
            for line in text.splitlines(keepends=True):
                if line.lstrip().startswith(("- ", "* ", "• ")):  # bullets get a dot and a hanging indent
                    self.log.insert("end", "•  " + line.lstrip()[2:], "bullet")
                else:
                    self.log.insert("end", line)
        self.log.config(state="disabled")
        self.log.see("end")

    def send(self, text=None):
        text = (text or self.entry.get()).strip()
        if text:
            self.entry.delete(0, "end")
            self.chips.pack_forget()
            jobs.put(("text", text))

    def clear(self):
        jobs.put(("clear", None))
        self.log.config(state="normal")
        self.log.delete("1.0", "end")
        self.log.config(state="disabled")
        self.chips.pack(fill="x", pady=(10, 0), before=self.entry.master)
        self.hint()

    # --- settings ---
    def _settings_tab(self, parent):
        f = ttk.Frame(parent, padding=(self._px(18), self._px(8), self._px(18), self._px(16)))
        f.columnconfigure(1, weight=1)
        self.v = {k: tk.StringVar(value=str(cfg[k]))
                  for k in ("provider", "url", "model", "hotkey", "dictate_hotkey", "voice", "whisper")}
        self.v["key"] = tk.StringVar(value=api_key(cfg["url"]))
        self.v["rate"] = tk.IntVar(value=int(cfg["rate"]))
        self.v["buddy"] = tk.BooleanVar(value=cfg["buddy"])
        self.v["confirm"] = tk.BooleanVar(value=cfg["confirm_actions"])
        self.v["search"] = tk.BooleanVar(value=cfg["web_search"])

        def row(r, label, widget, extra=None):
            ttk.Label(f, text=label).grid(row=r, column=0, sticky="w", pady=6, padx=(0, 10))
            widget.grid(row=r, column=1, sticky="ew", pady=6)
            if extra:
                extra.grid(row=r, column=2, padx=(8, 0))

        ttk.Label(f, text="Brain", font=("Segoe UI Semibold", 11)).grid(row=0, column=0, sticky="w")
        prov = ttk.Combobox(f, textvariable=self.v["provider"], values=list(PROVIDERS), state="readonly")
        prov.bind("<<ComboboxSelected>>", lambda _e: PROVIDERS[self.v["provider"].get()]
                  and self.v["url"].set(PROVIDERS[self.v["provider"].get()]))
        row(1, "Provider", prov)
        row(2, "Server URL", ttk.Entry(f, textvariable=self.v["url"]))
        self.models = ttk.Combobox(f, textvariable=self.v["model"])
        row(3, "Model", self.models, ttk.Button(f, text="↻", width=3, command=self.refresh_models))
        row(4, "API key", ttk.Entry(f, textvariable=self.v["key"], show="•"))
        ttk.Label(f, text="Leave empty for local servers. Model must accept images.",
                  foreground=MUTED, wraplength=260).grid(row=5, column=1, columnspan=2, sticky="w")
        self.privacy = ttk.Label(f, text=privacy_note(cfg["url"]), foreground=DOT["idle"], wraplength=260)
        self.privacy.grid(row=6, column=1, columnspan=2, sticky="w", pady=(4, 0))
        self.v["url"].trace_add("write", lambda *_: self._url_changed())

        ttk.Label(f, text="Voice & input", font=("Segoe UI Semibold", 11)).grid(row=7, column=0, sticky="w", pady=(16, 0))
        row(8, "Ask (hold)", ttk.Combobox(f, textvariable=self.v["hotkey"], values=list(HOTKEYS), state="readonly"))
        row(9, "Dictate (hold)", ttk.Combobox(f, textvariable=self.v["dictate_hotkey"], values=list(HOTKEYS),
                                              state="readonly"))
        self.voices = ttk.Combobox(f, textvariable=self.v["voice"], state="readonly")
        row(10, "Voice", self.voices, ttk.Button(f, text="▶", width=3, command=self.preview_voice))
        row(11, "Speed", ttk.Scale(f, from_=RATE_RANGE[0], to=RATE_RANGE[1], variable=self.v["rate"]))
        row(12, "Speech model", ttk.Combobox(f, textvariable=self.v["whisper"], values=WHISPER_SIZES, state="readonly"))
        ttk.Checkbutton(f, text="Show buddy cursor all the time", variable=self.v["buddy"],
                        style="Switch.TCheckbutton").grid(row=13, column=0, columnspan=2, sticky="w", pady=(10, 0))

        btns = ttk.Frame(f)
        ttk.Checkbutton(f, text="Ask before each action when Pointy works for you", variable=self.v["confirm"],
                        style="Switch.TCheckbutton").grid(row=14, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Checkbutton(f, text="Search the web when needed (only the search words go to DuckDuckGo)",
                        variable=self.v["search"], style="Switch.TCheckbutton").grid(
            row=15, column=0, columnspan=3, sticky="w", pady=(6, 0))
        btns.grid(row=16, column=0, columnspan=3, sticky="ew", pady=(20, 0))
        ttk.Button(btns, text="Test connection", command=self.test).pack(side="left")
        ttk.Button(btns, text="Save", style="Accent.TButton", command=self.save).pack(side="right")
        self.note = ttk.Label(f, text="", foreground=MUTED, wraplength=380)
        self.note.grid(row=17, column=0, columnspan=3, sticky="w", pady=(10, 0))

        threading.Thread(target=lambda: ui.put(("voices", installed_voices())), daemon=True, name="voices").start()
        return f

    def _url_changed(self):
        url = self.v["url"].get().strip()
        self.v["key"].set(api_key(url))  # each server has its own key
        self.privacy.config(text=privacy_note(url))

    def _draft(self):
        """The form's values, validated, without applying them."""
        d = validate({k: self.v[k].get() for k in ("provider", "url", "model", "hotkey", "dictate_hotkey", "voice", "whisper")}
                     | {"rate": int(self.v["rate"].get()), "buddy": bool(self.v["buddy"].get()),
                        "confirm_actions": bool(self.v["confirm"].get()),
                        "web_search": bool(self.v["search"].get())})
        d["key"] = self.v["key"].get().strip()
        return d

    def save(self):
        d = self._draft()
        key = d.pop("key")
        try:
            if key:
                keyring.set_password(APP, d["url"], key)
            elif api_key(d["url"]):
                keyring.delete_password(APP, d["url"])
        except Exception as e:
            log.exception("couldn't store API key")
            self.note.config(text=f"Couldn't store the API key: {e}")
            return
        cfg.update(d)
        try:
            save_config()
        except OSError as e:
            log.exception("couldn't save settings")
            self.note.config(text=f"Couldn't save settings: {e}")
            return
        self.note.config(text="Saved.")
        self.pill_hint.config(text=f"Hold {cfg['hotkey']} to ask")

    def background(self, label, fn):
        self.note.config(text=label)
        def run():
            try:
                ui.put(("note", fn()))
            except Exception as e:
                ui.put(("note", f"Failed: {e}"))
        threading.Thread(target=run, daemon=True, name="settings").start()

    def refresh_models(self):
        d = self._draft()
        def fetch():
            ids = list_models(d)
            ui.put(("models", ids))
            return f"Found {len(ids)} models."
        self.background("Loading models...", fetch)

    def test(self):
        d = self._draft()
        self.background("Testing...", lambda: "Connected. Model says: " + chat({
            "model": d["model"], "max_tokens": 20,
            "messages": [{"role": "user", "content": "Reply with just: hello!"}]}, d).strip()[:80])

    def preview_voice(self):
        d = self._draft()
        speak(f"Hi, I'm {APP}. This is how I sound.", voice=d["voice"], rate=d["rate"])


# ---------- typing into other apps ----------
_typer = None

def type_text(root, text):
    """Paste text into the focused app via the clipboard, then put the user's clipboard back.
    Pasting works in nearly every app and handles any language; typing key by key doesn't."""
    global _typer
    _typer = _typer or keyboard.Controller()
    try:
        old = root.clipboard_get()
    except tk.TclError:  # empty, or not text (an image): nothing we can restore
        old = None
    root.clipboard_clear()
    root.clipboard_append(text)
    root.update()
    with _typer.pressed(keyboard.Key.ctrl):
        _typer.press("v")
        _typer.release("v")
    if old is not None:  # give the app a moment to read the clipboard before restoring it
        root.after(700, lambda: (root.clipboard_clear(), root.clipboard_append(old)))


# ---------- one Pointy at a time ----------
_k32.CreateMutexW.restype = _W.HANDLE
_k32.CreateEventW.restype = _W.HANDLE
_k32.OpenEventW.restype = _W.HANDLE
_k32.WaitForSingleObject.argtypes = [_W.HANDLE, _W.DWORD]
_k32.SetEvent.argtypes = [_W.HANDLE]
_instance = {}

def claim_single_instance():
    """True if this is the only Pointy. Otherwise wake the running one (it opens its notch) and return False."""
    mutex = _k32.CreateMutexW(None, False, "Local\\PointyApp.single")
    if _k32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS (read right away, before anything resets it)
        ev = _k32.OpenEventW(0x0002, False, "Local\\PointyApp.open")  # EVENT_MODIFY_STATE
        if ev:
            _k32.SetEvent(ev)
        return False
    _instance["mutex"] = mutex  # held for the life of the process
    _instance["open"] = _k32.CreateEventW(None, False, False, "Local\\PointyApp.open")
    return True

def open_requested():
    ev = _instance.get("open")
    return bool(ev) and _k32.WaitForSingleObject(ev, 0) == 0  # WAIT_OBJECT_0; auto-resets


# ---------- fullscreen apps ----------
class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", _W.DWORD), ("rcMonitor", _RECT), ("rcWork", _RECT), ("dwFlags", _W.DWORD)]

_u32.MonitorFromWindow.restype = _W.HANDLE
_u32.MonitorFromWindow.argtypes = [_W.HWND, _W.DWORD]
_u32.GetMonitorInfoW.argtypes = [_W.HANDLE, ctypes.POINTER(_MONITORINFO)]
_u32.GetWindowRect.argtypes = [_W.HWND, ctypes.POINTER(_RECT)]
_u32.GetClassNameW.argtypes = [_W.HWND, _W.LPWSTR, ctypes.c_int]

def foreground_fullscreen():
    """True when a game, video or slideshow fills the whole screen (not just a maximised window)."""
    h = _u32.GetForegroundWindow()
    if not h or window_pid(h) == os.getpid():
        return False
    cls = ctypes.create_unicode_buffer(64)
    _u32.GetClassNameW(h, cls, 64)
    if cls.value in ("Progman", "WorkerW", "Shell_TrayWnd"):  # the desktop and taskbar
        return False
    r, mi = _RECT(), _MONITORINFO()
    mi.cbSize = ctypes.sizeof(_MONITORINFO)
    if not _u32.GetWindowRect(h, ctypes.byref(r)) or not _u32.GetMonitorInfoW(_u32.MonitorFromWindow(h, 2), ctypes.byref(mi)):
        return False
    m = mi.rcMonitor
    style = _u32.GetWindowLongW(h, -16) & 0xFFFFFFFF  # GWL_STYLE
    return is_fullscreen((r.left, r.top, r.right, r.bottom), (m.left, m.top, m.right, m.bottom), style)

def is_fullscreen(rect, monitor, style):
    """Covers the whole monitor AND has no title bar or resize frame. The second part matters: with an
    auto-hiding taskbar, an ordinary maximised window also covers the whole monitor."""
    covers = rect[0] <= monitor[0] and rect[1] <= monitor[1] and rect[2] >= monitor[2] and rect[3] >= monitor[3]
    framed = bool(style & 0x00C00000) or bool(style & 0x00040000)  # WS_CAPTION, WS_THICKFRAME
    return covers and not framed


# ---------- tray ----------
def tray_icon():
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    ImageDraw.Draw(img).polygon([(32, 4), (56, 58), (32, 46), (8, 58)], fill=buddy.MARIGOLD + (255,),
                                outline=(255, 255, 255, 255), width=4)
    def toggle_pause(icon, _item):
        if paused.is_set():
            paused.clear()
        else:
            paused.set()
            if mic.recording.is_set():  # drop a recording in progress
                mic.stop()
        ui.put(("state", rest_state()))
    menu = pystray.Menu(
        pystray.MenuItem("Open Pointy", lambda: ui.put(("open", None)), default=True),
        pystray.MenuItem("Pause listening", toggle_pause, checked=lambda _i: paused.is_set()),
        pystray.MenuItem("Quit", lambda icon: (icon.stop(), ui.put(("quit", None)))),
    )
    icon = pystray.Icon(APP, img, APP, menu)
    icon.run_detached()
    return icon


fullscreen = [False]

def main():
    setup_logging()
    if not claim_single_instance():
        log.info("Pointy is already running; asked it to open its notch")
        return
    log.info("starting; brain %s at %s", cfg["model"], cfg["url"])
    root = tk.Tk()
    root.report_callback_exception = lambda *exc: log.error("UI callback failed", exc_info=exc)
    panel = Notch(root)
    bud = buddy.Buddy(root, mic_level=lambda: mic.level, show_idle=lambda: cfg["buddy"] and not fullscreen[0])
    ink = buddy.Ink(root)
    stroke_ink = buddy.Ink(root)  # the user's own circle while they ask
    sketch = buddy.Sketch(root)     # diagrams and charts Pointy draws to explain
    tray = tray_icon()
    step_errors = [0]

    def handle(kind, data):
        if kind == "state":
            bud.set_state(data)
            panel.set_status(data)
            if data in ("idle", "paused"):
                stroke_ink.clear()
            if data in ("listening", "dictating"):
                sketch.fade()  # a new question clears the last drawing
            if data == "listening" and panel.passive:
                panel.collapse()
        elif kind == "reply":  # errors and other one-line replies
            ink.clear()
            stroke_ink.clear()
            sketch.fade()
            bud.say(*data, rate=cfg["rate"], paused=paused.is_set())
            panel.set_status(rest_state())
            panel.write(APP, data[0] + "\n\n")
        elif kind == "sources":
            panel.write("dim", "Sources:\n" + "".join(f"  {line}\n" for line in data))
        elif kind == "notice_quiet":  # chat only, no bubble
            panel.write("dim", data + "\n")
        elif kind == "stroke":  # released: keep a real circle until the answer comes, drop a scribble
            if data is None:
                stroke_ink.clear()
        elif kind == "say_early":  # the answer's first line, while the model is still writing the rest
            bud.say(data, rate=cfg["rate"], paused=paused.is_set(), sticky=True)
        elif kind == "sketch":
            sketch.start(data)
        elif kind == "sketch_part":  # this box is drawn while its sentence is spoken; the arrow holds the pen
            sketch.reveal(data["id"])
            bud.say(data["say"] or data["label"], data["label"], rate=cfg["rate"], paused=paused.is_set(), sticky=True)
        elif kind == "task_start":
            job, folder = data
            panel.write("dim", f"Background task started: {job}\n")
            panel.write_link("Stop task", lambda: (task_stop.set(), panel.write("dim", "Stopping the task...\n")))
            panel.set_pill_hint("Working on a task...")
        elif kind == "task_progress":
            panel.write("dim", f"  Task: {data}\n")
        elif kind == "task_done":
            job, folder, result = data
            panel.write(APP, f"{'Task done' if result['ok'] else 'Task ended'}: {result['summary']}\n")
            if result["files"]:
                panel.write("dim", "Files: " + ", ".join(result["files"]) + "\n")
            if folder:
                panel.write_link("Open folder", lambda: os.startfile(folder))
            panel.write("dim", "\n")
            panel.set_pill_hint("Task done: click to read" if result["ok"] else "Task ended: click to read")
            if not mic.recording.is_set() and not speaker.busy:  # don't talk over the user or another answer
                speak("Your background task is done." if result["ok"] else "Your background task stopped.")
            bud.say(("Task done: " if result["ok"] else "Task ended: ") + result["summary"], paused=paused.is_set())
        elif kind == "sketch_done":
            sketch.linger(20)
        elif kind == "answer":
            stroke_ink.clear()
            ink.clear()
            sketch.clear()
            panel.set_status(rest_state())
            panel.write(APP, answer_text(data) + "\n\n")
            if len(data["details"]) > 280:  # a real written explanation: say it's there, don't pop it open
                panel.flag_unread()
            already = bud.bubble is not None and _same_line(bud.bubble.text, data["say"])
            if data["say"] and not already:
                bud.say(data["say"], rate=cfg["rate"], paused=paused.is_set(), sticky=bool(data["steps"]))
            elif already and not data["steps"] and not data.get("sketch"):
                bud.finish()  # the early bubble now ends like a normal one
        elif kind == "step":
            i, n, st, rect = data
            label = st["label"] or None
            if n > 1:
                label = f"{i + 1}. {label}" if label else f"Step {i + 1}"
            text = st["say"] or st["label"] or "Here."
            if rect is None or st["mark"] == "none":
                bud.say(text, label, rate=cfg["rate"], paused=paused.is_set(), sticky=True)
            elif st["mark"] == "point":
                centre = ((rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2)
                bud.say(text, label, centre, rate=cfg["rate"], paused=paused.is_set(), sticky=True)
            else:
                start = buddy.ink_path(st["mark"], rect)[0][0]
                bud.say(text, label, tuple(start), rate=cfg["rate"], paused=paused.is_set(), sticky=True)
                ink.add(st["mark"], rect, delay=bud.flight[4] if bud.flight else 0.0)
        elif kind == "type":  # dictation: paste into whatever app has focus
            type_text(root, data)
            panel.set_status(rest_state())
            bud.set_state(rest_state())
            panel.write("dim", f"Typed: {data}\n")
        elif kind == "done":
            bud.finish()
        elif kind == "act_preview":
            act, rect, confirm = data
            ink.clear()
            hint = "Press Enter to do this, Esc to stop" if confirm else "Doing this now. Esc or a mouse move stops me"
            text = act["say"] or describe(act) + "."
            if rect:
                mark = "box" if act["action"] == "type" else "circle"
                start = buddy.ink_path(mark, rect)[0][0]
                bud.say(text, hint, tuple(start), rate=cfg["rate"], sticky=True)
                ink.add(mark, rect, delay=bud.flight[4] if bud.flight else 0.0)
            else:
                bud.say(text, hint, rate=cfg["rate"], sticky=True)
            bud.set_state("acting")
            panel.set_status("acting")
            panel.write("dim", f"Next: {describe(act)}\n")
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
            panel.set_status(rest_state())
            bud.say(summary, rate=cfg["rate"], paused=paused.is_set())
            panel.write(APP, summary + "\n" + "".join(f"  {i}. {d}\n" for i, d in enumerate(done, 1)) + "\n")
        elif kind == "notice":  # app messages: bubble + chat, never spoken
            bud.say(data, paused=paused.is_set())
            panel.write("dim", data + "\n")
        elif kind == "log":
            panel.write(data[0], data[1] + "\n\n")
        elif kind == "escape":
            cancel.set()  # stops a question that's still thinking, or an answer being presented
            bud.dismiss()
            ink.fade()
            sketch.fade()
            stop_speaking()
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
        while not ui.empty():
            kind, data = ui.get_nowait()
            if kind == "quit":
                root.destroy()
                return
            try:
                handle(kind, data)
            except Exception:
                log.exception("handling %r failed", kind)
        try:
            if mic.recording.is_set() and mic.mode == "ask":
                p = cursor_pos()
                if not stroke or abs(p[0] - stroke[-1][0]) + abs(p[1] - stroke[-1][1]) > 3:
                    stroke.append(p)
                    if len(stroke) > 4:
                        stroke_ink.show_stroke(stroke)
            stroke_ink.step()
            if int(time.perf_counter() * 4) % 2 == 0:
                note_foreground()
                full = foreground_fullscreen()
                if full != fullscreen[0]:  # hide the notch over fullscreen games and videos
                    fullscreen[0] = full
                    root.withdraw() if full else root.deiconify()
            if open_requested():  # someone launched Pointy again
                log.info("Pointy was launched again: opening the notch")
                if fullscreen[0]:
                    root.deiconify()
                panel.expand()
            pen = ink.pen() or sketch.pen()
            if pen is not None and bud.flight is None:
                bud.ride(pen)  # the arrow holds the pen while a mark is drawn
            if bud.bubble is None and ink.marks:
                ink.fade()     # the drawing leaves with the answer
            bud.step()
            ink.step()
            sketch.step()
            panel.tick(time.perf_counter())
        except Exception:
            step_errors[0] += 1
            if step_errors[0] <= 5:  # don't flood the log at 60 fps
                log.exception("buddy frame failed")
        root.after(16, pump)

    def watch_mic():
        mic.ensure()
        root.after(3000, watch_mic)

    watch_mic()
    listener = keyboard.Listener(on_press=on_press, on_release=on_release, daemon=True,
                                 win32_event_filter=lambda msg, data: key_filter(listener, msg, data))
    listener.start()
    start_worker()
    threading.Thread(target=whisper, daemon=True, name="warmup").start()
    threading.Thread(target=speaker.warm_up, daemon=True, name="speech-warmup").start()
    prewarm(force=True)
    pump()
    root.mainloop()
    tray.stop()
    log.info("quit")


if __name__ == "__main__":
    main()
