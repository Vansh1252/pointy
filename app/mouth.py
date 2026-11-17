"""Speech output. Two engines behind one `speaker`:
- Natural voices (Piper): neural voices that run on the CPU, no internet. Each sentence is made into
  audio and played as soon as it's ready, so speech starts after the first sentence.
- Windows voices (System.Speech): one PowerShell engine kept running, so the voice starts at once.
The voice id says which engine: "natural:en_US-lessac-medium" or a Windows voice name like "Microsoft Zira Desktop"."""
import collections
import json
import logging
import queue
import re
import subprocess
import threading
import time
import urllib.request

import numpy as np
import sounddevice as sd

from . import bus
from . import config
from .config import cfg

log = logging.getLogger("pointy")

# ---------- natural voices (Piper) ----------
NATURAL = "natural:"
NATURAL_VOICES = {  # id -> label in Settings. Each downloads once (about 63 MB) the first time it's used.
    "natural:en_US-lessac-medium": "Natural: Lessac (US, female)",
    "natural:en_US-ryan-medium": "Natural: Ryan (US, male)",
    "natural:en_US-amy-medium": "Natural: Amy (US, female)",
    "natural:en_GB-jenny_dioco-medium": "Natural: Jenny (UK, female)",
    "natural:en_GB-alan-medium": "Natural: Alan (UK, male)",
}
# A fixed commit of the voice collection, not the moving "main" branch: the files can never change under us.
VOICES_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/cf910fb59f1d79ab3b625a63993a108751c6c25d"


def is_natural(voice):
    return (voice or "").startswith(NATURAL)


def voice_file(voice):
    """The voice's model file, downloaded on first use into %APPDATA%\\Pointy\\voices."""
    name = voice[len(NATURAL):]
    code, speaker_name, quality = name.split("-")  # e.g. en_US, lessac, medium
    folder = config.HOME / "voices"
    folder.mkdir(parents=True, exist_ok=True)
    model = folder / f"{name}.onnx"
    for path in (model, folder / f"{name}.onnx.json"):
        if path.exists() and path.stat().st_size > 1000:
            continue
        url = f"{VOICES_URL}/{code.split('_')[0]}/{code}/{speaker_name}/{quality}/{path.name}"
        log.info("downloading voice %s", path.name)
        tmp = path.with_suffix(path.suffix + ".part")
        with urllib.request.urlopen(url, timeout=120) as r, open(tmp, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        tmp.replace(path)  # only a complete download gets the real name
    return model


class NaturalSpeaker:
    """Plays Piper voices. say() returns at once; the audio is made and played on a helper thread."""

    def __init__(self):
        self.voices, self.load_lock = {}, threading.Lock()
        self.job, self.volume, self.next_id = None, 100, 0
        self.started = {}  # line id -> when sound started (for measuring delay)

    def load(self, voice):
        with self.load_lock:
            if voice not in self.voices:
                from piper import PiperVoice
                self.voices[voice] = PiperVoice.load(str(voice_file(voice)))
            return self.voices[voice]

    def warm_up(self, voice):
        """Load the voice and make one word silently: the first sentence is several times slower otherwise."""
        try:
            for _ in self.load(voice).synthesize("Ready."):
                pass
        except Exception:
            log.exception("couldn't load natural voice %s", voice)

    def say(self, text, voice, rate):
        self.stop()
        self.next_id += 1
        job = {"id": str(self.next_id), "stop": threading.Event(), "done": threading.Event(), "stream": None}
        self.job = job
        threading.Thread(target=self._play, args=(job, text, voice, rate), daemon=True, name="natural-voice").start()
        return job

    def _play(self, job, text, voice, rate):
        from piper import SynthesisConfig
        stream = None
        try:
            settings = SynthesisConfig(length_scale=1 / (1 + 0.1 * rate))  # Settings speed -5..5 -> slower..faster
            for chunk in self.load(voice).synthesize(text, settings):
                if job["stop"].is_set():
                    break
                if stream is None:
                    stream = sd.OutputStream(samplerate=chunk.sample_rate, channels=1, dtype="int16")
                    stream.start()
                    job["stream"] = stream
                    self.started[job["id"]] = time.perf_counter()
                audio = chunk.audio_int16_array
                if self.volume < 100:
                    audio = (audio * (self.volume / 100)).astype(np.int16)
                stream.write(audio.reshape(-1, 1))  # blocks while it plays, so sentences stay in order
        except Exception:
            if not job["stop"].is_set():  # stopping mid-sentence aborts the stream on purpose
                log.exception("natural voice failed")
        finally:
            if stream is not None:
                try:
                    if not job["stop"].is_set():
                        stream.stop()  # let the last sound finish playing (a stopped line was aborted already)
                    stream.close()
                except Exception:
                    pass
            job["done"].set()

    def wait(self, job, stop_event):
        while not job["done"].wait(0.05):
            if stop_event.is_set():
                self.stop()
                return False
        return not job["stop"].is_set()

    def stop(self):
        job = self.job
        if job and not job["done"].is_set():
            job["stop"].set()
            if job["stream"] is not None:
                try:
                    job["stream"].abort()  # silence now, not at the end of the sentence
                except Exception:
                    pass

    @property
    def busy(self):
        """Speaking right now. A line that's been told to stop no longer counts, even while its thread winds down."""
        job = self.job
        return bool(job and not job["done"].is_set() and not job["stop"].is_set())


# ---------- Windows voices (System.Speech) ----------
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
    """The Windows engine."""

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
                    continue
                if ln.startswith("done ") and ln != "done warmup":
                    with self.lock:  # finished, whether or not anyone waited for it
                        if self.proc is proc:
                            self.busy = max(0, self.busy - 1)
                lines.put(ln)
        threading.Thread(target=read, daemon=True, name="speech-reader").start()
        self.lines, self.busy = lines, 0
        # A fresh engine loads the voice on its first sentence: do that now, silently, not on the user's answer.
        voice = "" if is_natural(cfg["voice"]) else cfg["voice"]
        self.proc.stdin.write(json.dumps({"id": "warmup", "text": " ", "voice": voice, "rate": 0, "volume": 0}) + "\n")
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
                self.proc.stdin.write(msg + "\n")
                self.proc.stdin.flush()
            except OSError:  # the engine died: start a fresh one and try once more
                self._start()
                self.proc.stdin.write(msg + "\n")
                self.proc.stdin.flush()
            self.busy += 1
            return self.proc, self.lines, line_id

    def wait(self, handle, stop_event):
        proc, lines, line_id = handle
        while True:
            try:
                if lines.get(timeout=0.05) == "done " + line_id:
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


# ---------- one speaker for the rest of Pointy ----------
class Voices:
    """Sends each line to the engine that owns the chosen voice; the rest of Pointy only sees this."""

    def __init__(self):
        self.windows, self.natural = Speaker(), NaturalSpeaker()

    def say(self, text, voice, rate):
        engine, other = (self.natural, self.windows) if is_natural(voice) else (self.windows, self.natural)
        other.stop()  # switching voices mid-answer: never two voices at once
        return engine, engine.say(text, voice, rate)

    def wait(self, handle, stop_event):
        engine, inner = handle
        return engine.wait(inner, stop_event)

    def stop(self):
        self.windows.stop()
        self.natural.stop()

    @property
    def busy(self):
        return bool(self.windows.busy) or self.natural.busy

    def warm_up(self):
        if is_natural(cfg["voice"]):
            self.natural.warm_up(cfg["voice"])
        self.windows.warm_up()  # the fallback if a natural voice can't load


speaker = Voices()


def stop_speaking():
    speaker.stop()


said = collections.deque(maxlen=20)  # (when, line): what Pointy said lately, to tell its own echo from the user


def recent_words(seconds=30.0):
    """The words Pointy has said in the last half minute."""
    now = time.monotonic()
    return {w for t, line in list(said) if now - t < seconds for w in re.findall(r"[a-z']+", line.lower())}


def speak(text, voice=None, rate=None):
    said.append((time.monotonic(), text))
    if voice is None:  # before the first-start setup is answered, Windows' own voice: a natural one is a download
        voice = cfg["voice"] if cfg["setup_done"] or not is_natural(cfg["voice"]) else ""
    if rate is None:  # Easy mode talks a little slower than the chosen speed
        rate = max(config.RATE_RANGE[0], cfg["rate"] - 2) if cfg["easy"] else cfg["rate"]
    return speaker.say(text, voice, rate)


def speak_wait(text):
    """Speak and block until done, Esc, or a new question (both set `cancel`)."""
    if not text:
        return
    speaker.wait(speak(text), bus.cancel)


def installed_voices():
    out = subprocess.run(["powershell", "-NoProfile", "-Command",
                          _PS + "; $s.GetInstalledVoices() | % { $_.VoiceInfo.Name }"],
                         capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW).stdout
    return [v for v in out.splitlines() if v.strip()]


def voice_choices():
    """Labels for the Settings list: natural voices first, then the Windows ones."""
    return list(NATURAL_VOICES.values()) + installed_voices()


def voice_label(voice_id):
    return NATURAL_VOICES.get(voice_id, voice_id)


def voice_id(label):
    return next((vid for vid, lbl in NATURAL_VOICES.items() if lbl == label), label)
