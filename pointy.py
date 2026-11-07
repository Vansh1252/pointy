"""Pointy: a screen buddy for Windows.

Hold the hotkey, talk, let go. Pointy looks at your screen, answers out loud and
flies a little cursor to whatever it's talking about. Or type in the panel.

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
HOTKEYS = {"Right Ctrl": keyboard.Key.ctrl_r, "Right Alt": keyboard.Key.alt_r,
           "F8": keyboard.Key.f8, "Scroll Lock": keyboard.Key.scroll_lock}
WHISPER_SIZES = ["tiny.en", "base.en", "small.en", "medium.en", "large-v3"]
RATE_RANGE = (-5, 5)

DEFAULTS = {"provider": "Ollama", "url": PROVIDERS["Ollama"], "model": "qwen3-vl:8b",
            "hotkey": "Right Ctrl", "voice": "", "rate": 0, "whisper": "base.en", "buddy": True}

SYSTEM = """You are Pointy, a friendly helper that lives next to the user's cursor on Windows.
You get a screenshot of their screen and what they just said.
Reply with ONLY a JSON object: {"say": str, "point_x": int|null, "point_y": int|null, "label": str|null}.
"say" is 1-3 short spoken sentences (read aloud, so no markdown or lists).
If pointing at something on screen helps, set point_x/point_y to its centre on a 0-1000 scale
(0,0 = top-left, 1000,1000 = bottom-right of the screenshot) and label to a 1-4 word name;
otherwise set all three to null."""

SCHEMA = {
    "type": "object",
    "properties": {
        "say": {"type": "string"},
        "point_x": {"type": ["integer", "null"]},
        "point_y": {"type": ["integer", "null"]},
        "label": {"type": ["string", "null"]},
    },
    "required": ["say", "point_x", "point_y", "label"],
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
    sys.excepthook = lambda *exc: log.critical("uncaught error", exc_info=exc)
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
def parse_reply(raw):
    """Small local models sometimes wrap JSON in prose/```; grab the first {...}."""
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        r = json.loads(m.group(0)) if m else {}
    except json.JSONDecodeError:
        r = {}
    if not isinstance(r, dict) or not isinstance(r.get("say"), str):
        return {"say": raw.strip()[:400] or "I didn't get an answer. Try asking again.",
                "point_x": None, "point_y": None, "label": None}
    for k in ("point_x", "point_y", "label"):
        r.setdefault(k, None)
    if not all(isinstance(r[k], (int, float)) and not isinstance(r[k], bool) for k in ("point_x", "point_y")):
        r["point_x"] = r["point_y"] = None
    if not isinstance(r["label"], str):
        r["label"] = None
    return r

def to_target(reply, geom):
    """0-1000 model coordinates -> desktop pixels on the captured monitor."""
    if reply["point_x"] is None:
        return None
    left, top, w, h = geom
    return (left + min(max(reply["point_x"], 0), 1000) / 1000 * w,
            top + min(max(reply["point_y"], 0), 1000) / 1000 * h)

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
    reply = parse_reply(chat({
        "model": cfg["model"],
        "messages": [{"role": "system", "content": SYSTEM}, *past, user],
        "response_format": {"type": "json_schema", "json_schema": {"name": "reply", "schema": SCHEMA}},
        "temperature": 0.3,
        "stream": False,
    }))
    return reply, to_target(reply, geom)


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
    def run():
        segs, _ = whisper().transcribe(audio, language="en", vad_filter=True)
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
        self.chunks, self.recording, self.level = [], threading.Event(), 0.0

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

@guarded
def on_press(key, *_):  # pynput 1.8 also passes an "injected" flag
    if key == keyboard.Key.esc:
        ui.put(("escape", None))
    if key == HOTKEYS[cfg["hotkey"]] and not mic.recording.is_set() and not paused.is_set():
        stop_speaking()  # otherwise the mic hears Pointy's own voice
        if not mic.ok:
            ui.put(("notice", "No microphone found. You can still type questions in the Pointy window."))
            return
        mic.start()
        ui.put(("state", "listening"))

@guarded
def on_release(key, *_):
    if key == HOTKEYS[cfg["hotkey"]] and mic.recording.is_set():
        audio = mic.stop()
        if audio:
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
    reply, target = result
    history.extend([{"role": "user", "content": text}, {"role": "assistant", "content": reply["say"]}])
    del history[:-12]  # ponytail: last 6 exchanges, text only; add summaries if you want long memory
    speak(reply["say"])
    ui.put(("reply", (reply["say"], reply["label"], target)))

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
                text = transcribe(np.concatenate(data).flatten())
                if not text or cancel.is_set():
                    ui.put(("state", rest_state()))
                    continue
            answer(text)
        except Exception as e:
            log.exception("question failed")
            ui.put(("reply", (str(e) if isinstance(e, RuntimeError) else f"Something went wrong: {e}", None, None)))

def start_worker():
    threading.Thread(target=worker, daemon=True, name="worker").start()


# ---------- the app window ----------
STATUS = {"idle": "Ready", "listening": "Listening", "thinking": "Thinking", "paused": "Paused"}
HEX = lambda rgb: "#%02x%02x%02x" % rgb
DOT = {"idle": HEX(buddy.MARIGOLD), "listening": HEX(buddy.CORAL),
       "thinking": HEX(buddy.MARIGOLD), "paused": HEX(buddy.SLATE)}
DOT_DIM = "#5c4a12"  # thinking pulses between marigold and this
UI_FONT = "Segoe UI"  # upgraded to Segoe UI Variable once Tk is running, if installed
SUGGESTIONS = ["What am I looking at?", "Explain the error on my screen", "Where do I find the settings here?"]

class Panel:
    def __init__(self, root):
        global UI_FONT
        if "Segoe UI Variable Text" in tk.font.families():
            UI_FONT = "Segoe UI Variable Text"
        self.root = root
        self.state = "idle"
        root.title(APP)
        root.geometry("480x740")
        root.minsize(440, 700)
        root.protocol("WM_DELETE_WINDOW", root.withdraw)  # close = hide to tray
        sv_ttk.set_theme("dark")

        top = ttk.Frame(root, padding=(18, 16, 18, 6))
        top.pack(fill="x")
        mark = tk.Canvas(top, width=22, height=26, highlightthickness=0, bg="#1c1c1c")
        mark.create_polygon(11, 2, 20, 24, 11, 19, 2, 24, fill=DOT["idle"], outline="white", width=1.5)
        mark.pack(side="left", padx=(0, 8))
        ttk.Label(top, text=APP, font=("Bahnschrift SemiBold", 19)).pack(side="left")
        self.status = ttk.Label(top, text="Ready", foreground="#a7adbb", font=(UI_FONT, 10))
        self.status.pack(side="right")
        self.dot = tk.Canvas(top, width=10, height=10, highlightthickness=0, bg="#1c1c1c")
        self.dot_id = self.dot.create_oval(1, 1, 9, 9, fill=DOT["idle"], outline="")
        self.dot.pack(side="right", padx=(0, 6))

        tabs = ttk.Notebook(root)
        tabs.pack(fill="both", expand=True, padx=12, pady=(4, 12))
        tabs.add(self._chat_tab(tabs), text="Chat")
        tabs.add(self._settings_tab(tabs), text="Settings")
        self.hint()

    def set_status(self, state):
        self.state = state
        self.status.config(text=STATUS[state])
        self.dot.itemconfig(self.dot_id, fill=DOT[state])

    def tick(self, now):
        if self.state == "thinking":
            self.dot.itemconfig(self.dot_id, fill=DOT["thinking"] if int(now * 2.5) % 2 else DOT_DIM)

    # --- chat ---
    def _chat_tab(self, parent):
        f = ttk.Frame(parent, padding=10)
        box = ttk.Frame(f)
        box.pack(fill="both", expand=True)
        self.log = tk.Text(box, wrap="word", state="disabled", relief="flat", height=10,
                           font=(UI_FONT, 10), bg="#1c1c1c", fg="#e8e6df", padx=12, pady=10,
                           borderwidth=0, spacing1=2, spacing3=2, cursor="arrow")
        bar = ttk.Scrollbar(box, command=self.log.yview)
        self.log.config(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)
        self.log.tag_config("You", foreground="#a7adbb", font=(UI_FONT, 9, "bold"), spacing1=10)
        self.log.tag_config(APP, foreground=DOT["idle"], font=("Bahnschrift SemiBold", 10), spacing1=10)
        self.log.tag_config("dim", foreground="#8b909c")

        self.chips = ttk.Frame(f)
        self.chips.pack(fill="x", pady=(10, 0))
        ttk.Label(self.chips, text="Try asking", foreground="#8b909c").pack(anchor="w", pady=(0, 4))
        for q in SUGGESTIONS:
            ttk.Button(self.chips, text=q, command=lambda q=q: self.send(q)).pack(anchor="w", pady=2)

        row = ttk.Frame(f)
        row.pack(fill="x", pady=(10, 0))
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
        self.log.insert("end", text, "dim" if tag == "dim" else ())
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
        f = ttk.Frame(parent, padding=14)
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
                  foreground="#9ca3af", wraplength=260).grid(row=5, column=1, columnspan=2, sticky="w")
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
        self.note = ttk.Label(f, text="", foreground="#9ca3af", wraplength=380)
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
    panel = Panel(root)
    bud = buddy.Buddy(root, mic_level=lambda: mic.level, show_idle=lambda: cfg["buddy"])
    tray = tray_icon()
    step_errors = [0]

    def handle(kind, data):
        if kind == "state":
            bud.set_state(data)
            panel.set_status(data)
        elif kind == "reply":
            bud.say(*data, rate=cfg["rate"], paused=paused.is_set())
            panel.set_status(rest_state())
            panel.write(APP, data[0] + "\n\n")
        elif kind == "notice":  # app messages: bubble + chat, never spoken
            bud.say(data, paused=paused.is_set())
            panel.write("dim", data + "\n")
        elif kind == "log":
            panel.write(data[0], data[1] + "\n\n")
        elif kind == "escape":
            cancel.set()  # stops a question that's still thinking
            bud.dismiss()
            stop_speaking()
        elif kind == "note":
            panel.note.config(text=data)
        elif kind == "models":
            panel.models.config(values=data)
        elif kind == "voices":
            panel.voices.config(values=data)
            if not cfg["voice"] and data:
                panel.v["voice"].set(data[0])
        elif kind == "open":
            root.deiconify(); root.lift(); root.focus_force()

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
            bud.step()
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
