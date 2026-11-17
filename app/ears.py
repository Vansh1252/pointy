"""Speech input: the microphone stream and Whisper speech-to-text (GPU first, CPU fallback)."""
import collections
import logging
import re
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


# FunASR's SenseVoiceSmall (iic/SenseVoiceSmall) as ONNX, run by sherpa-onnx on the CPU: no PyTorch. In tests about
# 10x faster than small.en (0.4 s vs 4.8 s for a 5 s question) and as accurate, with numbers written as digits.
# (Fun-ASR-Nano, 0.8B, was tried too: its sherpa-onnx build returned nothing or Chinese for English speech.)
FUNASR = "sensevoice"
FUNASR_DIR = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
FUNASR_URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/{FUNASR_DIR}.tar.bz2"
MIN_AUDIO = RATE  # under 1 s: nothing to transcribe (it makes words up from a click)


def funasr():
    """The SenseVoiceSmall recognizer, downloaded once (about 160 MB) to Pointy's models folder."""
    import os, tarfile, urllib.request
    import sherpa_onnx
    from .config import HOME
    home = HOME / "models"
    d = home / FUNASR_DIR
    if not (d / "model.int8.onnx").exists():
        home.mkdir(parents=True, exist_ok=True)
        bus.ui.put(("notice", "Downloading the SenseVoice speech model once (about 160 MB)..."))
        part = home / (FUNASR_DIR + ".tar.bz2.part")
        urllib.request.urlretrieve(FUNASR_URL, part)
        with tarfile.open(part, "r:bz2") as t:
            t.extractall(home, filter="data")
        part.unlink()
    return sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(d / "model.int8.onnx"), tokens=str(d / "tokens.txt"),
        num_threads=max(2, min(8, (os.cpu_count() or 4) // 2)), language="en", use_itn=True)


def whisper():
    """Load (or reload after a settings change) the speech model. GPU first; CPU if the GPU can't."""
    global _whisper, _whisper_name, _whisper_cpu
    with _whisper_lock:
        name = cfg["whisper"]
        if name == FUNASR:
            if _whisper_name != name:
                _whisper, _whisper_name = funasr(), name
            return _whisper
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
    if cfg["whisper"] == FUNASR:
        audio = np.asarray(audio, np.float32).flatten()
        if len(audio) < MIN_AUDIO:
            return ""
        model = whisper()
        s = model.create_stream()
        s.accept_waveform(RATE, audio)
        model.decode_stream(s)
        return re.sub(r"<\|[^|>]+\|>", "", s.result.text).strip()  # no <|en|><|NEUTRAL|> tags
    english_only = cfg["whisper"].endswith(".en")
    opts = {"language": "en"} if english_only else {"task": "translate"}  # any language -> English text
    def run():
        # One decoding pass: Whisper's default retries at higher temperatures when unsure, which turned 13 s of
        # speech into 90 s of work on a laptop CPU (and repeated words). Not chaining segments stops loops too.
        segs, _ = whisper().transcribe(audio, vad_filter=True, hotwords=HOTWORDS, temperature=0.0,
                                       condition_on_previous_text=False, max_new_tokens=MAX_TOKENS, **opts)
        return speech_text(segs)  # segs is lazy: errors surface here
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


MAX_TOKENS = 120  # per 30 s of audio: more than anyone says, and it stops a "check, check, check..." loop early


def speech_text(segs):
    """The words of Whisper's segments, minus what it makes up from noise: a segment it thinks isn't speech,
    or one that just repeats itself ("check, check, check, ...")."""
    words = []
    for s in segs:
        if s.no_speech_prob > 0.6 and s.avg_logprob < -0.7:
            continue
        n = len(s.text.split())
        if s.compression_ratio > 2.4 or (n >= 8 and len(set(s.text.lower().replace(",", " ").split())) < n / 4):
            continue
        words.append(s.text.strip())
    return " ".join(words).strip()


WAKE = re.compile(r"\bpoint(?:y|ie|ey|i)\b", re.I)  # how Whisper writes "Pointy" (and near misses)


def wake_check(model):
    """Look at the speech heard since the last check. Returns its audio chunks if they contain "Pointy", else None.
    Checks once a burst of speech ends (or after 2.5 s of it), so only speech costs CPU, never silence."""
    recent = list(mic.recent)
    loud = [i for i, (_, is_loud) in enumerate(recent) if is_loud]
    if not loud or model is None:
        return None
    ended = time.monotonic() - mic.last_loud > 0.4
    if not ended and (loud[-1] - loud[0]) < 25:
        return None
    mic.recent.clear()
    if len(loud) < 3:  # under 0.3 s of sound: a click, a cough or a tap on the desk, not "Pointy"
        return None
    chunks = [c for c, _ in recent]
    try:
        # No hint words here: told to expect "Hey Pointy", Whisper hears it in fan noise and music.
        segs, _ = model.transcribe(np.concatenate(chunks).flatten(), language="en", beam_size=1, temperature=0.0,
                                   condition_on_previous_text=False, vad_filter=True, max_new_tokens=40)
        text = speech_text(segs)
    except Exception:
        log.exception("wake word check failed")
        return None
    # Only when it's how the sentence starts ("Hey Pointy, ...", "Pointy, ..."), not a mention in passing.
    return chunks if WAKE.search(" ".join(text.split()[:3])) else None


NOISE = {"thank", "thanks", "you", "bye", "okay", "ok", "hmm", "so", "uh", "um", "the", "a", "for", "watching"}
_interrupt = {"at": 0.0}


def own_word(word, own):
    """Pointy's own word, as a small model may mishear it from the speakers ("explain" for "explanation")."""
    return word in own or (len(word) >= 4 and any(o.startswith(word[:4]) for o in own if len(o) >= 4))


def interrupt_check(model, own):
    """While Pointy is speaking: the last moments of audio if the user has started talking over it, else None.
    The mic hears Pointy's voice from the speakers too, so what it heard is transcribed and compared with what
    Pointy has been saying (`own`, its words): mostly the same words is the echo; mostly other words is the user."""
    recent = list(mic.recent)
    now = time.monotonic()
    if (model is None or len(recent) < 8 or sum(loud for _, loud in recent[-8:]) < 6  # 0.6 s of sound in the last 0.8
            or now - mic.last_loud > 0.3 or now - _interrupt["at"] < 0.7):
        return None
    _interrupt["at"] = now
    chunks = [c for c, _ in recent[-15:]]  # the last 1.5 s
    try:
        segs, _ = model.transcribe(np.concatenate(chunks).flatten(), language="en", beam_size=1, temperature=0.0,
                                   condition_on_previous_text=False, vad_filter=True, max_new_tokens=30)
        text = speech_text(segs)
    except Exception:
        log.exception("interrupt check failed")
        return None
    words = [w for w in re.findall(r"[a-z']+", text.lower()) if w not in NOISE]
    theirs = [w for w in words if not own_word(w, own)]
    if len(theirs) < 2 or len(theirs) < 0.6 * len(words):
        return None
    log.info("heard the user talk over the answer: %r", text)
    mic.recent.clear()
    return chunks


def speech_started():
    """Follow-up listening: the audio heard so far if someone has started talking (most of the last 0.6 s was
    loud, so a click or a cough doesn't count), else None."""
    recent = list(mic.recent)
    if len(recent) < 6 or sum(loud for _, loud in recent[-6:]) < 4 or time.monotonic() - mic.last_loud > 0.3:
        return None
    mic.recent.clear()
    return [c for c, _ in recent]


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
        self.recent = collections.deque(maxlen=40)  # the last 4 s while not recording, for the wake word
        self.floor, self.last_loud = 0.003, 0.0      # background noise level; when speech was last heard
        self.input_level = 0.0
        self.taps = []  # queues that also get every block (meeting notes), whatever Pointy is doing

    @property
    def ok(self):
        return self.stream is not None and self.stream.active

    def _on_audio(self, data, *_):
        rms = float(np.sqrt(np.mean(data ** 2)))
        self.input_level = min(1.0, rms * 9)  # always, for the mic meter in Settings
        self.floor = min(rms, self.floor * 1.002 + 1e-6)  # drops to quiet at once, creeps up in steady noise
        loud = rms > max(0.01, 3.5 * self.floor)
        if loud:
            self.last_loud = time.monotonic()
        for tap in self.taps:
            tap.put(data.copy())
        if not self.recording.is_set():
            self.recent.append((data.copy(), loud))
        if self.recording.is_set():
            self.chunks.append(data.copy())
            self.level = min(1.0, float(np.sqrt(np.mean(data ** 2))) * 9)
        else:
            self.level = 0.0

    def ensure(self, can_rescan=True):
        """Keep a working input stream. With no mic (or a lost one), look for devices again, so one plugged in
        later is found. Rescanning restarts all audio, so the caller says when nothing is playing."""
        if self.ok:
            return
        if self.stream is not None:
            try:
                self.stream.close()
            except Exception:
                pass
            self.stream = None
        if can_rescan:
            sd._terminate()  # rescan devices so a newly plugged mic is found
            sd._initialize()
        try:
            stream = sd.InputStream(samplerate=RATE, channels=1, dtype="float32", blocksize=RATE // 10,
                                    callback=self._on_audio)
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
