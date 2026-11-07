"""Speech output: one warm System.Speech engine that speaks lines on request."""
import json
import queue
import subprocess
import threading
import time

from . import bus
from .config import cfg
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
        self.proc.stdin.write(json.dumps({"id": "warmup", "text": " ", "voice": cfg["voice"], "rate": 0, "volume": 0}) + "\n")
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
