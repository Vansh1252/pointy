"""Speech input: the microphone stream and Whisper speech-to-text (GPU first, CPU fallback)."""
import logging
import threading
import time

import numpy as np
import sounddevice as sd

from . import bus
from .config import cfg

log = logging.getLogger("pointy")
RATE = 16000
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


PREVIEW_MODEL = "tiny.en"  # fast enough to re-run every second while you speak
_preview, _preview_lock = None, threading.Lock()


def preview_model():
    """The live-preview model, loaded on first use. None if it can't load: the preview is a nice-to-have."""
    global _preview
    with _preview_lock:
        if _preview is None:
            from faster_whisper import WhisperModel
            device = "cpu" if _whisper_cpu else "auto"
            try:
                try:
                    _preview = WhisperModel(PREVIEW_MODEL, device=device, compute_type="int8", local_files_only=True)
                except Exception:
                    _preview = WhisperModel(PREVIEW_MODEL, device=device, compute_type="int8")
            except Exception:
                log.exception("live preview model unavailable")
                _preview = False
        return _preview or None


def live_preview(on_text, every=1.0):
    """While the mic records, transcribe what's been said so far about once a second and pass it on.
    Runs on its own thread; stops when the recording does."""
    model = preview_model()
    last = ""
    while mic.recording.is_set():
        time.sleep(every)
        chunks = list(mic.chunks)
        if not chunks or not mic.recording.is_set():
            continue
        audio = np.concatenate(chunks).flatten()
        if len(audio) < RATE * 0.8 or model is None:
            continue
        try:
            segs, _ = model.transcribe(audio, language="en", beam_size=1, hotwords=HOTWORDS, temperature=0.0,
                                       condition_on_previous_text=False)
            text = " ".join(s.text for s in segs).strip()
        except Exception:
            log.exception("live preview failed")
            return
        if text and text != last and mic.recording.is_set():
            last = text
            on_text(text)


def transcribe(audio):
    global _whisper, _whisper_cpu
    english_only = cfg["whisper"].endswith(".en")
    opts = {"language": "en"} if english_only else {"task": "translate"}  # any language -> English text
    def run():
        # One decoding pass: Whisper's default retries at higher temperatures when unsure, which turned 13 s of
        # speech into 90 s of work on a laptop CPU (and repeated words). Not chaining segments stops loops too.
        segs, _ = whisper().transcribe(audio, vad_filter=True, hotwords=HOTWORDS, temperature=0.0,
                                       condition_on_previous_text=False, **opts)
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


# Words Pointy hears often that Whisper may not expect; listing them makes them more likely to be heard right.
HOTWORDS = ("Pointy, draw, circle, box, underline, arrow, diagram, sketch, chart, explain, summarise, "
            "screenshot, click, type, step, remember, forget, search, report, spreadsheet")
NO_MIC = "No microphone found. You can still type questions in the Pointy window."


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
                bus.ui.put(("notice", "Microphone connected."))
        except Exception as e:
            if not self.missing:
                self.missing = True
                log.warning("no usable microphone: %s", e)
                bus.ui.put(("notice", NO_MIC))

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
