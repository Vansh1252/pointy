"""Settings: defaults, validation, loading/saving, API keys, logging, and app-wide paths."""
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlparse
import ctypes
import json
import logging
import os
import sys
import threading

from pynput import keyboard
import keyring
log = logging.getLogger("pointy")
APP = "Pointy"
EXPLAIN_KEY = "Ctrl + Shift + Space"  # quick actions on selected text; with nothing selected, type a question
HOME = Path(os.environ.get("APPDATA", ".")) / APP
CONFIG = HOME / "config.json"
LOG_FILE = HOME / "pointy.log"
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
CTRL = {keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r}
SHIFT = {keyboard.Key.shift, keyboard.Key.shift_l, keyboard.Key.shift_r}
ALT = {keyboard.Key.alt, keyboard.Key.alt_l, keyboard.Key.alt_r, keyboard.Key.alt_gr}


# push-to-talk: name -> groups of keys; one key from every group must be held
HOTKEYS = {
    "Ctrl + Shift": (CTRL, SHIFT),
    "Ctrl + Alt": (CTRL, ALT),
    "Right Ctrl": ({keyboard.Key.ctrl_r},),
    "Right Alt": ({keyboard.Key.alt_r, keyboard.Key.alt_gr},),
    "F8": ({keyboard.Key.f8},),
    "Scroll Lock": ({keyboard.Key.scroll_lock},),
}
MIN_TALK = 0.35  # seconds; a shorter hold is an accidental tap, not a question


# ".en" models are English-only; the others hear any language and translate it to English
WHISPER_SIZES = ["tiny.en", "base.en", "small.en", "medium.en", "small", "medium", "large-v3",
                 "sensevoice"]  # the last isn't Whisper: FunASR's SenseVoiceSmall (ears.FUNASR)
RATE_RANGE = (-5, 5)
DEFAULTS = {"provider": "Ollama", "url": PROVIDERS["Ollama"], "model": "qwen3-vl:8b-instruct",
            "hotkey": "Ctrl + Shift", "dictate_hotkey": "Ctrl + Alt", "voice": "natural:en_US-lessac-medium", "rate": 0, "whisper": "small.en", "buddy": True,
            "confirm_actions": False, "web_search": True, "wake_word": False, "follow_up": True, "interrupt": True,
            "intro_done": False,  # the welcome tour has been shown (it runs on the first start)
            "autostart": True,    # the installed app starts with Windows
            "setup_done": False,  # the first-start questions (downloads, start with Windows, the tour) are answered
            "speech": True,       # talking to Pointy: needs the speech models (downloaded once, with permission)
            "city": None,         # for the weather: {"name", "lat", "lon"}, set the first time one is named
            "easy": False,        # Easy mode: bigger bubble text, a slower voice, simpler words
            # apps Pointy never takes a screenshot of while they're in front (Settings > Privacy)
            "private_apps": "1Password, Bitwarden, KeePass, KeePassXC, LastPass, Dashlane",
            # Fast mode: questions go to a quick online vision model instead (the main model stays for when it's off)
            "fast": False, "fast_provider": "Gemini", "fast_url": PROVIDERS["Gemini"], "fast_model": "gemini-2.5-flash"}


def setup_logging():
    HOME.mkdir(parents=True, exist_ok=True)
    handlers = [RotatingFileHandler(LOG_FILE, maxBytes=1_000_000, backupCount=2, encoding="utf-8")]
    if sys.stderr:  # None under pythonw
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(threadName)s: %(message)s")
    logging.getLogger("faster_whisper").setLevel(logging.WARNING)  # it logs every transcription, wake checks included
    sys.excepthook = lambda *exc: (log.info("stopped with Ctrl+C") if issubclass(exc[0], KeyboardInterrupt)
                                   else log.critical("uncaught error", exc_info=exc))
    threading.excepthook = lambda a: log.critical("uncaught error in %s", a.thread and a.thread.name,
                                                  exc_info=(a.exc_type, a.exc_value, a.exc_traceback))


def validate(raw):
    """Keep only well-formed values; anything missing or wrong falls back to the default."""
    c = dict(DEFAULTS)
    if not isinstance(raw, dict):
        return c
    for k in ("url", "model", "voice", "fast_url", "fast_model", "private_apps"):
        if isinstance(raw.get(k), str):
            c[k] = raw[k].strip()
    for k in ("url", "fast_url", "fast_model"):
        if not c[k]:
            c[k] = DEFAULTS[k]
    if raw.get("fast_provider") in PROVIDERS:
        c["fast_provider"] = raw["fast_provider"]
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
    for k in ("web_search", "confirm_actions", "buddy", "wake_word", "fast", "follow_up", "interrupt", "intro_done", "autostart", "easy", "setup_done", "speech"):
        if isinstance(raw.get(k), bool):
            c[k] = raw[k]
    city = raw.get("city")
    if isinstance(city, dict) and isinstance(city.get("name"), str) and all(
            isinstance(city.get(k), (int, float)) and not isinstance(city.get(k), bool) for k in ("lat", "lon")):
        c["city"] = {"name": city["name"], "lat": city["lat"], "lon": city["lon"]}
    if "setup_done" not in raw and "provider" in raw:  # set up before the first-start window existed
        c["setup_done"] = True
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


_save_lock = threading.Lock()  # Settings, the setup window and the intro can save from different threads


def save_config():
    with _save_lock:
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


def documents_folder():
    """The user's real Documents folder (it may have been moved, e.g. into OneDrive)."""
    buf = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0:  # CSIDL_PERSONAL
        return Path(buf.value)
    return Path.home() / "Documents"
TASKS_ROOT = documents_folder() / APP / "Tasks"
