"""Pointy: a screen buddy for Windows.

Hold the hotkey, talk, let go. Pointy looks at your screen, answers out loud and
flies a little cursor to whatever it's talking about. Or type in the panel.

Ears: Whisper (local). Mouth: Windows built-in voice (local).
Brain: any vision model behind an OpenAI-compatible API - local (Ollama,
LM Studio, llama.cpp, vLLM) or hosted with an API key (OpenAI, OpenRouter, ...).
Settings live in %APPDATA%\\Pointy\\config.json; the API key in Windows Credential Manager.
"""
import base64, ctypes, io, json, os, queue, re, subprocess, threading, time
import tkinter as tk
import urllib.error, urllib.request
from pathlib import Path
from tkinter import scrolledtext, ttk

import keyring, mss, numpy as np, pystray, sounddevice as sd, sv_ttk
from PIL import Image, ImageDraw
from pynput import keyboard

ctypes.windll.shcore.SetProcessDpiAwareness(2)  # tk + mss both in physical pixels

APP = "Pointy"
RATE = 16000
MAX_EDGE = 1280  # screenshot long edge sent to the model
CONFIG = Path(os.environ.get("APPDATA", ".")) / APP / "config.json"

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


# ---------- settings ----------
def load_config():
    try:
        return {**DEFAULTS, **json.loads(CONFIG.read_text())}
    except (OSError, json.JSONDecodeError):
        return dict(DEFAULTS)

def save_config():
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(cfg, indent=2))

def api_key():
    try:
        return keyring.get_password(APP, cfg["url"]) or "local"
    except Exception:
        return "local"

cfg = load_config()
ui = queue.Queue()      # (kind, payload) messages for the Tk thread
history = []            # text-only past turns, keeps requests small
paused = threading.Event()


# ---------- eyes ----------
def screenshot():
    with mss.mss() as s:
        shot = s.grab(s.monitors[1])
    img = Image.frombytes("RGB", shot.size, shot.rgb)
    screen = img.size
    scale = min(1.0, MAX_EDGE / max(img.size))
    if scale < 1:
        img = img.resize((round(img.width * scale), round(img.height * scale)))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return base64.b64encode(buf.getvalue()).decode(), screen


# ---------- brain ----------
def parse_reply(raw):
    """Small local models sometimes wrap JSON in prose/```; grab the first {...}."""
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        r = json.loads(m.group(0)) if m else {}
    except json.JSONDecodeError:
        r = {}
    if not isinstance(r.get("say"), str):
        return {"say": raw.strip()[:400] or "Hmm, I got nothing.", "point_x": None, "point_y": None, "label": None}
    for k in ("point_x", "point_y", "label"):
        r.setdefault(k, None)
    if not all(isinstance(r[k], (int, float)) for k in ("point_x", "point_y")):
        r["point_x"] = r["point_y"] = None
    return r

def request(path, body=None):
    url = cfg["url"].rstrip("/") + path
    req = urllib.request.Request(url, json.dumps(body).encode() if body else None,
                                 {"Content-Type": "application/json", "Authorization": f"Bearer {api_key()}"})
    with urllib.request.urlopen(req, timeout=300) as resp:
        return json.load(resp)

def chat(body):
    try:
        return request("/chat/completions", body)["choices"][0]["message"]["content"] or ""
    except urllib.error.HTTPError as e:
        if e.code not in (400, 422) or "response_format" not in body:
            raise RuntimeError(f"{e.code} from {cfg['url']}: {e.read()[:300].decode(errors='replace')}") from None
        # server doesn't support json_schema output; the prompt still asks for JSON
        return chat({k: v for k, v in body.items() if k != "response_format"})

def list_models():
    return sorted(m["id"] for m in request("/models").get("data") or [])  # Ollama sends null when empty

def ask(text):
    b64, (w, h) = screenshot()
    user = {"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
        {"type": "text", "text": text},
    ]}
    reply = parse_reply(chat({
        "model": cfg["model"],
        "messages": [{"role": "system", "content": SYSTEM}, *history, user],
        "response_format": {"type": "json_schema", "json_schema": {"name": "reply", "schema": SCHEMA}},
        "temperature": 0.3,
        "stream": False,
    }))
    history.extend([{"role": "user", "content": text},
                    {"role": "assistant", "content": reply["say"]}])
    del history[:-12]  # ponytail: last 6 exchanges, text only; add summaries if you want long memory
    target = None
    if reply["point_x"] is not None:
        target = (min(max(reply["point_x"], 0), 1000) / 1000 * w,
                  min(max(reply["point_y"], 0), 1000) / 1000 * h)
    return reply, target


# ---------- mouth ----------
_speech = None
_PS = "Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer"

def speak(text):
    global _speech
    if _speech and _speech.poll() is None:
        _speech.kill()  # new answer interrupts the old one
    # text goes via env var so it can never break the command
    ps = _PS + "; if ($env:P_VOICE) { $s.SelectVoice($env:P_VOICE) }; $s.Rate = [int]$env:P_RATE; $s.Speak($env:P_SAY)"
    _speech = subprocess.Popen(["powershell", "-NoProfile", "-Command", ps], creationflags=subprocess.CREATE_NO_WINDOW,
                               env={**os.environ, "P_SAY": text, "P_VOICE": cfg["voice"], "P_RATE": str(int(cfg["rate"]))})

def installed_voices():
    out = subprocess.run(["powershell", "-NoProfile", "-Command",
                          _PS + "; $s.GetInstalledVoices() | % { $_.VoiceInfo.Name }"],
                         capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW).stdout
    return [v for v in out.splitlines() if v.strip()]


# ---------- ears ----------
_whisper = None
_whisper_lock = threading.Lock()
chunks, recording = [], threading.Event()

def whisper():
    global _whisper
    with _whisper_lock:
        if _whisper is None:
            from faster_whisper import WhisperModel
            _whisper = WhisperModel(cfg["whisper"], device="auto", compute_type="int8")
    return _whisper

def on_audio(data, *_):
    if recording.is_set():
        chunks.append(data.copy())

def on_press(key):
    if key == HOTKEYS[cfg["hotkey"]] and not recording.is_set() and not paused.is_set():
        chunks.clear()
        recording.set()
        ui.put(("state", "listening"))

def on_release(key):
    if key == HOTKEYS[cfg["hotkey"]] and recording.is_set():
        recording.clear()
        threading.Thread(target=voice_turn, args=(list(chunks),), daemon=True).start()

def voice_turn(audio):
    if not audio:
        return ui.put(("state", "idle"))
    ui.put(("state", "thinking"))
    try:
        segs, _ = whisper().transcribe(np.concatenate(audio).flatten(), language="en", vad_filter=True)
        text = " ".join(s.text for s in segs).strip()
    except Exception as e:
        return ui.put(("reply", (f"Couldn't hear that: {e}", None, None)))
    if not text:
        return ui.put(("state", "idle"))
    turn(text)

def turn(text):
    ui.put(("log", ("You", text)))
    ui.put(("state", "thinking"))
    try:
        reply, target = ask(text)
        speak(reply["say"])
        ui.put(("reply", (reply["say"], reply["label"], target)))
    except Exception as e:
        ui.put(("reply", (f"Oops, I couldn't reach the model: {e}", None, None)))


# ---------- the buddy cursor ----------
class Overlay:
    KEY = "#ff00ff"  # transparent colour
    COLORS = {"idle": "#3b82f6", "listening": "#ef4444", "thinking": "#f59e0b", "paused": "#6b7280"}

    def __init__(self, root):
        self.win = w = tk.Toplevel(root)
        w.overrideredirect(True)
        w.attributes("-topmost", True, "-transparentcolor", self.KEY)
        sw, sh = w.winfo_screenwidth(), w.winfo_screenheight()
        w.geometry(f"{sw}x{sh}+0+0")
        self.c = tk.Canvas(w, width=sw, height=sh, bg=self.KEY, highlightthickness=0)
        self.c.pack()
        w.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(w.winfo_id())
        ex = 0x80000 | 0x20 | 0x80 | 0x8000000  # LAYERED|TRANSPARENT|TOOLWINDOW|NOACTIVATE: click-through
        ctypes.windll.user32.SetWindowLongW(hwnd, -20, ctypes.windll.user32.GetWindowLongW(hwnd, -20) | ex)
        self.dot = self.c.create_oval(0, 0, 0, 0, fill=self.COLORS["idle"], outline="white", width=2)
        self.bubble_bg = self.c.create_rectangle(0, 0, 0, 0, fill="#111827", outline="", state="hidden")
        self.bubble = self.c.create_text(0, 0, text="", fill="white", font=("Segoe UI", 11),
                                         width=320, anchor="nw", state="hidden")
        self.pos = np.array(w.winfo_pointerxy(), float)
        self.vel = np.zeros(2)
        self.target, self.hold_until, self.state = None, 0, "idle"

    def set_state(self, state):
        self.state = state
        self.c.itemconfig(self.dot, fill=self.COLORS[state])

    def show(self, say, label, target):
        self.set_state("paused" if paused.is_set() else "idle")
        self.target = target
        self.hold_until = time.time() + max(4, len(say) / 14)  # roughly speech length
        self.c.itemconfig(self.bubble, text=f"{label}\n{say}" if label else say, state="normal")
        self.c.itemconfig(self.bubble_bg, state="normal")

    def step(self):
        if time.time() > self.hold_until:
            self.target = None
            self.c.itemconfig(self.bubble, state="hidden")
            self.c.itemconfig(self.bubble_bg, state="hidden")
        busy = self.target or self.state in ("listening", "thinking")
        self.c.itemconfig(self.dot, state="normal" if cfg["buddy"] or busy else "hidden")
        mx, my = self.win.winfo_pointerxy()
        goal = np.array(self.target if self.target else (mx + 22, my + 22), float)
        self.vel = self.vel * 0.78 + (goal - self.pos) * 0.12  # damped spring
        self.pos += self.vel
        x, y, r = *self.pos, 9
        self.c.coords(self.dot, x - r, y - r, x + r, y + r)
        self.c.coords(self.bubble, x + 26, y + 20)
        x0, y0, x1, y1 = self.c.bbox(self.bubble) or (x, y, x, y)
        self.c.coords(self.bubble_bg, x0 - 10, y0 - 8, x1 + 10, y1 + 8)


# ---------- the app window ----------
STATUS = {"idle": "Ready", "listening": "Listening...", "thinking": "Thinking...", "paused": "Paused"}

class Panel:
    def __init__(self, root):
        self.root = root
        root.title(APP)
        root.geometry("480x720")
        root.minsize(440, 680)
        root.protocol("WM_DELETE_WINDOW", root.withdraw)  # close = hide to tray
        sv_ttk.set_theme("dark")

        top = ttk.Frame(root, padding=(16, 14, 16, 4))
        top.pack(fill="x")
        ttk.Label(top, text=APP, font=("Segoe UI Semibold", 18)).pack(side="left")
        self.status = ttk.Label(top, text="Ready", foreground="#9ca3af")
        self.status.pack(side="right")

        tabs = ttk.Notebook(root)
        tabs.pack(fill="both", expand=True, padx=12, pady=(4, 12))
        tabs.add(self._chat_tab(tabs), text="Chat")
        tabs.add(self._settings_tab(tabs), text="Settings")
        self.hint()

    # --- chat ---
    def _chat_tab(self, parent):
        f = ttk.Frame(parent, padding=10)
        self.log = scrolledtext.ScrolledText(f, wrap="word", state="disabled", relief="flat", height=10,
                                             font=("Segoe UI", 10), bg="#1c1c1c", fg="#e5e7eb",
                                             padx=10, pady=8, borderwidth=0)
        self.log.tag_config("You", foreground="#60a5fa", font=("Segoe UI Semibold", 10))
        self.log.tag_config(APP, foreground="#34d399", font=("Segoe UI Semibold", 10))
        self.log.tag_config("dim", foreground="#9ca3af")
        self.log.pack(fill="both", expand=True)
        row = ttk.Frame(f)
        row.pack(fill="x", pady=(10, 0))
        self.entry = ttk.Entry(row)
        self.entry.pack(side="left", fill="x", expand=True)
        self.entry.bind("<Return>", lambda _e: self.send())
        ttk.Button(row, text="Ask", style="Accent.TButton", command=self.send).pack(side="left", padx=(8, 0))
        ttk.Button(f, text="Clear conversation", command=self.clear).pack(anchor="e", pady=(8, 0))
        return f

    def hint(self):
        self.write("dim", f"Hold {cfg['hotkey']} and talk, or type below. "
                          f"Brain: {cfg['model']} via {cfg['provider']}.\n\n")

    def write(self, tag, text):
        self.log.config(state="normal")
        if tag in ("You", APP):
            self.log.insert("end", tag + "\n", tag)
        self.log.insert("end", text, "dim" if tag == "dim" else ())
        self.log.config(state="disabled")
        self.log.see("end")

    def send(self):
        text = self.entry.get().strip()
        if text:
            self.entry.delete(0, "end")
            threading.Thread(target=turn, args=(text,), daemon=True).start()

    def clear(self):
        history.clear()
        self.log.config(state="normal")
        self.log.delete("1.0", "end")
        self.log.config(state="disabled")
        self.hint()

    # --- settings ---
    def _settings_tab(self, parent):
        f = ttk.Frame(parent, padding=14)
        f.columnconfigure(1, weight=1)
        self.v = {k: tk.StringVar(value=str(cfg[k])) for k in ("provider", "url", "model", "hotkey", "voice", "whisper")}
        self.v["key"] = tk.StringVar(value="" if api_key() == "local" else api_key())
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

        ttk.Label(f, text="Voice & input", font=("Segoe UI Semibold", 11)).grid(row=6, column=0, sticky="w", pady=(16, 0))
        row(7, "Push-to-talk", ttk.Combobox(f, textvariable=self.v["hotkey"], values=list(HOTKEYS), state="readonly"))
        self.voices = ttk.Combobox(f, textvariable=self.v["voice"], state="readonly")
        row(8, "Voice", self.voices, ttk.Button(f, text="▶", width=3, command=self.preview_voice))
        row(9, "Speed", ttk.Scale(f, from_=-5, to=5, variable=self.v["rate"]))
        row(10, "Speech model", ttk.Combobox(f, textvariable=self.v["whisper"], values=WHISPER_SIZES, state="readonly"))
        ttk.Checkbutton(f, text="Show buddy cursor all the time", variable=self.v["buddy"],
                        style="Switch.TCheckbutton").grid(row=11, column=0, columnspan=2, sticky="w", pady=(10, 0))

        btns = ttk.Frame(f)
        btns.grid(row=12, column=0, columnspan=3, sticky="ew", pady=(20, 0))
        ttk.Button(btns, text="Test connection", command=self.test).pack(side="left")
        ttk.Button(btns, text="Save", style="Accent.TButton", command=self.save).pack(side="right")
        self.note = ttk.Label(f, text="", foreground="#9ca3af", wraplength=380)
        self.note.grid(row=13, column=0, columnspan=3, sticky="w", pady=(10, 0))

        threading.Thread(target=lambda: ui.put(("voices", installed_voices())), daemon=True).start()
        return f

    def _apply(self):
        old_whisper = cfg["whisper"]
        for k in ("provider", "url", "model", "hotkey", "voice", "whisper"):
            cfg[k] = self.v[k].get().strip()
        cfg["rate"], cfg["buddy"] = int(self.v["rate"].get()), bool(self.v["buddy"].get())
        key = self.v["key"].get().strip()
        try:
            if key:
                keyring.set_password(APP, cfg["url"], key)
            elif keyring.get_password(APP, cfg["url"]):
                keyring.delete_password(APP, cfg["url"])
        except Exception as e:
            self.note.config(text=f"Couldn't store API key: {e}")
        if cfg["whisper"] != old_whisper:
            global _whisper
            _whisper = None  # reload on next use

    def save(self):
        self._apply()
        save_config()
        self.note.config(text="Saved.")

    def background(self, label, fn):
        self._apply()
        self.note.config(text=label)
        def run():
            try:
                ui.put(("note", fn()))
            except Exception as e:
                ui.put(("note", f"Failed: {e}"))
        threading.Thread(target=run, daemon=True).start()

    def refresh_models(self):
        def fetch():
            ids = list_models()
            ui.put(("models", ids))
            return f"Found {len(ids)} models."
        self.background("Loading models...", fetch)

    def test(self):
        self.background("Testing...", lambda: "Connected. Model says: " + chat({
            "model": cfg["model"], "max_tokens": 20,
            "messages": [{"role": "user", "content": "Reply with just: hello!"}]}).strip()[:80])

    def preview_voice(self):
        self._apply()
        speak(f"Hi, I'm {APP}. This is how I sound.")


# ---------- tray ----------
def tray_icon(root):
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    ImageDraw.Draw(img).ellipse((8, 8, 56, 56), fill="#3b82f6", outline="white", width=4)
    def toggle_pause(icon, _item):
        paused.clear() if paused.is_set() else paused.set()
        ui.put(("state", "paused" if paused.is_set() else "idle"))
    menu = pystray.Menu(
        pystray.MenuItem("Open Pointy", lambda: ui.put(("open", None)), default=True),
        pystray.MenuItem("Pause listening", toggle_pause, checked=lambda _i: paused.is_set()),
        pystray.MenuItem("Quit", lambda icon: (icon.stop(), ui.put(("quit", None)))),
    )
    icon = pystray.Icon(APP, img, APP, menu)
    icon.run_detached()
    return icon


def main():
    root = tk.Tk()
    panel = Panel(root)
    overlay = Overlay(root)
    tray = tray_icon(root)

    def pump():
        while not ui.empty():
            kind, data = ui.get_nowait()
            if kind == "state":
                overlay.set_state(data)
                panel.status.config(text=STATUS[data])
            elif kind == "reply":
                overlay.show(*data)
                panel.status.config(text=STATUS["paused" if paused.is_set() else "idle"])
                panel.write(APP, data[0] + "\n\n")
            elif kind == "log":
                panel.write(data[0], data[1] + "\n\n")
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
            elif kind == "quit":
                root.destroy()
                return
        overlay.step()
        root.after(16, pump)

    sd.InputStream(samplerate=RATE, channels=1, dtype="float32", callback=on_audio).start()
    keyboard.Listener(on_press=on_press, on_release=on_release, daemon=True).start()
    threading.Thread(target=whisper, daemon=True).start()  # warm up speech model
    pump()
    root.mainloop()
    tray.stop()


if __name__ == "__main__":
    main()
