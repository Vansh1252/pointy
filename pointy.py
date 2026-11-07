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
from urllib.parse import urlparse

import keyring, mss, numpy as np, pystray, sounddevice as sd, sv_ttk
from PIL import Image, ImageDraw
from pynput import keyboard

ctypes.windll.shcore.SetProcessDpiAwareness(2)  # tk + mss both in physical pixels
import buddy  # noqa: E402  (must load after DPI awareness is set)

APP = "Pointy"
RATE = 16000
MAX_EDGE = 1280  # screenshot long edge sent to the model
HOME = Path(os.environ.get("APPDATA", ".")) / APP
CONFIG = HOME / "config.json"
LOG_FILE = HOME / "pointy.log"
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

DEFAULTS = {"provider": "Ollama", "url": PROVIDERS["Ollama"], "model": "qwen3-vl:8b-instruct",
            "hotkey": "Ctrl + Shift", "voice": "", "rate": 0, "whisper": "small.en", "buddy": True}

MARKS = ("circle", "box", "arrow", "underline", "point", "none")
MAX_STEPS = 5

SYSTEM = """You are Pointy, a friendly helper that lives next to the user's cursor on Windows.
You get a screenshot of their screen and what they just said. You can draw on their screen to show them things.

Reply with ONLY a JSON object:
{"say": str, "details": str, "steps": [{"say": str, "mark": str, "label": str, "bbox_2d": [x1, y1, x2, y2]}]}

- "say": your spoken answer: 1-3 sentences of plain speech (no markdown, no lists). It is read aloud, so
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
and only mark what is visible now."""

SCHEMA = {
    "type": "object",
    "properties": {
        "say": {"type": "string"},
        "details": {"type": "string"},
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
    "required": ["say", "details", "steps"],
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
    if raw.get("whisper") in WHISPER_SIZES:
        c["whisper"] = raw["whisper"]
    rate = raw.get("rate")
    if isinstance(rate, (int, float)) and not isinstance(rate, bool):
        c["rate"] = int(min(max(rate, RATE_RANGE[0]), RATE_RANGE[1]))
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

def screenshot():
    """JPEG of the primary monitor + its (left, top, width, height) in desktop pixels."""
    with mss.MSS() as s:
        mon = primary_monitor(s.monitors)
        shot = s.grab(mon)
    img = Image.frombytes("RGB", shot.size, shot.rgb)
    geom = (mon["left"], mon["top"], img.width, img.height)
    scale = min(1.0, MAX_EDGE / max(img.size))
    if scale < 1:
        img = img.resize((round(img.width * scale), round(img.height * scale)))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return base64.b64encode(buf.getvalue()).decode(), geom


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

def parse_reply(raw):
    """Normalise whatever the model sent into {"say": str, "steps": [{say, mark, label, box}]}.
    Small local models sometimes wrap JSON in prose/```; grab the first {...}."""
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        r = json.loads(m.group(0)) if m else {}
    except json.JSONDecodeError:
        r = {}
    if not isinstance(r, dict) or not isinstance(r.get("say"), str):
        text = raw.strip()
        return {"say": text[:400] or "I didn't get an answer. Try asking again.",
                "details": text if len(text) > 400 else "", "steps": []}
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
    return {"say": intro, "details": details.strip()[:4000], "steps": steps}

def to_rect(box, geom):
    """0-1000 model box -> desktop-pixel rect on the captured monitor."""
    left, top, w, h = geom
    x1, y1, x2, y2 = box
    return (left + x1 / 1000 * w, top + y1 / 1000 * h, left + x2 / 1000 * w, top + y2 / 1000 * h)

def answer_text(reply):
    """The whole answer as plain text, for the chat log and the conversation history."""
    lines = [reply["say"]] if reply["say"] else []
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

def chat(body, s=None):
    s = s or cfg
    try:
        return request("/chat/completions", body, s)["choices"][0]["message"]["content"] or ""
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode(errors="replace")
        stripped = {k: v for k, v in body.items() if k not in OPTIONAL_PARAMS}
        if e.code in (400, 422) and stripped != body:
            log.info("server rejected optional params (%s); retrying without them", detail)
            return chat(stripped, s)  # the prompt still asks for JSON
        raise RuntimeError(f"The model server returned {e.code}: {detail}") from None

def list_models(s=None):
    return sorted(m["id"] for m in request("/models", s=s).get("data") or [])  # Ollama sends null when empty

def ask(text, past):
    b64, geom = screenshot()
    user = {"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
        {"type": "text", "text": text},
    ]}
    t = time.perf_counter()
    raw = chat({
        "model": cfg["model"],
        "messages": [{"role": "system", "content": SYSTEM}, *past, user],
        "response_format": {"type": "json_schema", "json_schema": {"name": "reply", "schema": SCHEMA}},
        "temperature": 0.2,
        "max_tokens": 1500,  # room for a written answer + 5 steps; stops a rambling model running for minutes
        "stream": False,
    })
    reply = parse_reply(raw)
    log.info("model answered in %.1fs: %r | steps: %s", time.perf_counter() - t, reply["say"],
             [(st["mark"], st["label"]) for st in reply["steps"]])
    if not reply["steps"] and '"steps"' not in raw:
        log.info("raw model output: %r", raw[:500])
    return reply, geom


# ---------- mouth ----------
_speech = None
_speech_lock = threading.Lock()
_PS = "Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer"

def stop_speaking():
    with _speech_lock:
        if _speech and _speech.poll() is None:
            _speech.kill()

def speak(text, voice=None, rate=None):
    global _speech
    voice = cfg["voice"] if voice is None else voice
    rate = cfg["rate"] if rate is None else rate
    # text goes via env var so it can never break the command
    ps = _PS + "; if ($env:P_VOICE) { $s.SelectVoice($env:P_VOICE) }; $s.Rate = [int]$env:P_RATE; $s.Speak($env:P_SAY)"
    stop_speaking()  # new answer interrupts the old one
    with _speech_lock:
        _speech = subprocess.Popen(["powershell", "-NoProfile", "-Command", ps],
                                   creationflags=subprocess.CREATE_NO_WINDOW,
                                   env={**os.environ, "P_SAY": text, "P_VOICE": voice, "P_RATE": str(int(rate))})

def speak_wait(text):
    """Speak and block until done, Esc, or a new question (both set `cancel`)."""
    if not text:
        return
    speak(text)
    with _speech_lock:
        proc = _speech
    while proc.poll() is None:
        if cancel.is_set():
            stop_speaking()
            return
        time.sleep(0.05)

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
                _whisper = WhisperModel(name, device="cpu" if _whisper_cpu else "auto", compute_type="int8")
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

    def start(self):
        self.chunks.clear()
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

def combo_held():
    return all(held & group for group in HOTKEYS[cfg["hotkey"]])

def in_combo(key):
    return any(key in group for group in HOTKEYS[cfg["hotkey"]])

@guarded
def on_press(key, *_):  # pynput 1.8 also passes an "injected" flag
    held.add(key)
    if key == keyboard.Key.esc:
        ui.put(("escape", None))
    if mic.recording.is_set():
        if not in_combo(key):  # e.g. Ctrl+Shift+T: they're using a shortcut, not talking
            mic.stop()
            ui.put(("state", rest_state()))
        return
    if combo_held() and not paused.is_set():
        cancel.set()     # stop presenting the previous answer
        stop_speaking()  # otherwise the mic hears Pointy's own voice
        if not mic.ok:
            ui.put(("notice", "No microphone found. You can still type questions in the Pointy window."))
            return
        mic.start()
        ui.put(("state", "listening"))

@guarded
def on_release(key, *_):
    held.discard(key)
    if mic.recording.is_set() and in_combo(key) and not combo_held():
        audio = mic.stop()
        if audio and time.monotonic() - mic.started >= MIN_TALK:
            jobs.put(("voice", audio))
        else:
            ui.put(("state", rest_state()))


# ---------- the worker: one question at a time ----------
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

def answer(text):
    ui.put(("log", ("You", text)))
    ui.put(("state", "thinking"))
    result = run_cancellable(lambda: ask(text, list(history)))
    if result is None:
        ui.put(("state", rest_state()))
        return
    reply, geom = result
    history.extend([{"role": "user", "content": text}, {"role": "assistant", "content": answer_text(reply)}])
    del history[:-12]  # ponytail: last 6 exchanges, text only; add summaries if you want long memory
    present(reply, geom)

def present(reply, geom):
    """Speak the intro, then show and speak each step in turn. The UI thread does the drawing."""
    steps = reply["steps"]
    ui.put(("answer", reply))
    speak_wait(reply["say"])
    for i, st in enumerate(steps):
        if cancel.is_set():
            return
        rect = to_rect(st["box"], geom) if st["box"] else None
        ui.put(("step", (i, len(steps), st, rect)))
        speak_wait(st["say"])
        if not st["say"]:
            time.sleep(1.2)  # give a silent mark a moment on screen
    if not cancel.is_set():
        ui.put(("done", None))

def worker():
    while True:
        kind, data = jobs.get()
        try:
            if kind == "clear":
                history.clear()
                continue
            cancel.clear()
            text = data
            if kind == "voice":
                ui.put(("state", "thinking"))
                audio = np.concatenate(data).flatten()
                t = time.perf_counter()
                text = transcribe(audio)
                log.info("heard %.1fs of audio in %.1fs (%s): %r", len(audio) / RATE,
                         time.perf_counter() - t, cfg["whisper"], text)
                if not text or cancel.is_set():
                    ui.put(("state", rest_state()))
                    continue
            answer(text)
        except Exception as e:
            log.exception("question failed")
            ui.put(("reply", (str(e) if isinstance(e, RuntimeError) else f"Something went wrong: {e}", None, None)))

def start_worker():
    threading.Thread(target=worker, daemon=True, name="worker").start()


# ---------- the notch: a pill at the top-centre that expands into the panel ----------
STATUS = {"idle": "Ready", "listening": "Listening", "thinking": "Thinking", "paused": "Paused"}
HEX = lambda rgb: "#%02x%02x%02x" % rgb
DOT = {"idle": HEX(buddy.MARIGOLD), "listening": HEX(buddy.CORAL),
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
    PANEL = (460, 640)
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

    def expand(self, tab="chat", focus=True):
        """Open the panel. focus=False shows an answer without taking the keyboard from the
        app the user is working in (they close it with Esc, the chevron, or their next question)."""
        self.show(tab)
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
                     "chat": self._tab_label(head, "Chat", "chat")}
        for lbl in self.tabs.values():
            lbl.pack(side="right", padx=(self._px(10), 0))

        self.pages = {"chat": self._chat_tab(p), "settings": self._settings_tab(p)}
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
        self.v = {k: tk.StringVar(value=str(cfg[k])) for k in ("provider", "url", "model", "hotkey", "voice", "whisper")}
        self.v["key"] = tk.StringVar(value=api_key(cfg["url"]))
        self.v["rate"] = tk.IntVar(value=int(cfg["rate"]))
        self.v["buddy"] = tk.BooleanVar(value=cfg["buddy"])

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
        row(8, "Push-to-talk", ttk.Combobox(f, textvariable=self.v["hotkey"], values=list(HOTKEYS), state="readonly"))
        self.voices = ttk.Combobox(f, textvariable=self.v["voice"], state="readonly")
        row(9, "Voice", self.voices, ttk.Button(f, text="▶", width=3, command=self.preview_voice))
        row(10, "Speed", ttk.Scale(f, from_=RATE_RANGE[0], to=RATE_RANGE[1], variable=self.v["rate"]))
        row(11, "Speech model", ttk.Combobox(f, textvariable=self.v["whisper"], values=WHISPER_SIZES, state="readonly"))
        ttk.Checkbutton(f, text="Show buddy cursor all the time", variable=self.v["buddy"],
                        style="Switch.TCheckbutton").grid(row=12, column=0, columnspan=2, sticky="w", pady=(10, 0))

        btns = ttk.Frame(f)
        btns.grid(row=13, column=0, columnspan=3, sticky="ew", pady=(20, 0))
        ttk.Button(btns, text="Test connection", command=self.test).pack(side="left")
        ttk.Button(btns, text="Save", style="Accent.TButton", command=self.save).pack(side="right")
        self.note = ttk.Label(f, text="", foreground=MUTED, wraplength=380)
        self.note.grid(row=14, column=0, columnspan=3, sticky="w", pady=(10, 0))

        threading.Thread(target=lambda: ui.put(("voices", installed_voices())), daemon=True, name="voices").start()
        return f

    def _url_changed(self):
        url = self.v["url"].get().strip()
        self.v["key"].set(api_key(url))  # each server has its own key
        self.privacy.config(text=privacy_note(url))

    def _draft(self):
        """The form's values, validated, without applying them."""
        d = validate({k: self.v[k].get() for k in ("provider", "url", "model", "hotkey", "voice", "whisper")}
                     | {"rate": int(self.v["rate"].get()), "buddy": bool(self.v["buddy"].get())})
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


def main():
    setup_logging()
    log.info("starting; brain %s at %s", cfg["model"], cfg["url"])
    root = tk.Tk()
    root.report_callback_exception = lambda *exc: log.error("UI callback failed", exc_info=exc)
    panel = Notch(root)
    bud = buddy.Buddy(root, mic_level=lambda: mic.level, show_idle=lambda: cfg["buddy"])
    ink = buddy.Ink(root)
    tray = tray_icon()
    step_errors = [0]

    def handle(kind, data):
        if kind == "state":
            bud.set_state(data)
            panel.set_status(data)
            if data == "listening" and panel.passive:
                panel.collapse()
        elif kind == "reply":  # errors and other one-line replies
            ink.clear()
            bud.say(*data, rate=cfg["rate"], paused=paused.is_set())
            panel.set_status(rest_state())
            panel.write(APP, data[0] + "\n\n")
        elif kind == "answer":
            ink.clear()
            panel.set_status(rest_state())
            panel.write(APP, answer_text(data) + "\n\n")
            if data["details"]:
                panel.expand(focus=False)
            if data["say"]:
                bud.say(data["say"], rate=cfg["rate"], paused=paused.is_set(), sticky=bool(data["steps"]))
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
        elif kind == "done":
            bud.finish()
        elif kind == "notice":  # app messages: bubble + chat, never spoken
            bud.say(data, paused=paused.is_set())
            panel.write("dim", data + "\n")
        elif kind == "log":
            panel.write(data[0], data[1] + "\n\n")
        elif kind == "escape":
            cancel.set()  # stops a question that's still thinking, or an answer being presented
            bud.dismiss()
            ink.fade()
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
            pen = ink.pen()
            if pen is not None and bud.flight is None:
                bud.ride(pen)  # the arrow holds the pen while a mark is drawn
            if bud.bubble is None and ink.marks:
                ink.fade()     # the drawing leaves with the answer
            bud.step()
            ink.step()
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
    keyboard.Listener(on_press=on_press, on_release=on_release, daemon=True).start()
    start_worker()
    threading.Thread(target=whisper, daemon=True, name="warmup").start()
    pump()
    root.mainloop()
    tray.stop()
    log.info("quit")


if __name__ == "__main__":
    main()
