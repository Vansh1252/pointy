"""Meeting helper: "take notes of this meeting" writes down what's said in a call (Zoom, Meet, Teams, anything
playing on the PC) and what you say into the microphone, on this PC, with the same speech model as questions.
While it runs: "what did they just say?". Any time after: "summarise the meeting", "what are my action items?",
"what did they say about the budget?" (the model gets the transcript). "Stop the meeting notes" ends it. The
transcript is saved as it goes, in Documents\\Pointy\\Meetings, so a crash loses nothing."""
import logging
import queue
import re
import threading
import time
import warnings
from pathlib import Path

import numpy as np

from . import bus, ears

log = logging.getLogger("pointy")
RATE = ears.RATE
FOLDER = Path.home() / "Documents" / "Pointy" / "Meetings"
PIECE, PAUSE = 20.0, 0.8  # transcribe every 20 s of sound, or sooner at a pause in the talk (seconds)
START = re.compile(r"^(?:start|begin)(?: taking)?(?: the| my)? (?:meeting )?notes(?: for (?:this|the) (?:meeting|call))?$|"
                   r"^(?:take|make) (?:meeting )?notes(?: (?:of|for|in|during) (?:this|the|my) (?:meeting|call))?$|"
                   r"^(?:start )?(?:the )?meeting (?:helper|notes|mode)$|^(?:listen to|transcribe|record) (?:this|the|my) (?:meeting|call)$", re.I)
STOP = re.compile(r"^(?:stop|end|finish|pause)(?: taking)?(?: the| my)? (?:meeting )?(?:notes|helper|transcript)$|"
                  r"^(?:the )?(?:meeting|call) is (?:over|done|finished)$|^stop (?:listening to|recording|transcribing) "
                  r"(?:the |this )?(?:meeting|call)$", re.I)
LAST = re.compile(r"^what did (?:they|he|she|you|someone) just say$|^what (?:was|did) that(?: say)?$|^what did i miss$|"
                  r"^(?:repeat|say again) what (?:they|he|she) (?:just )?said$", re.I)
ABOUT = re.compile(r"\b(?:meeting|call|transcript|action items?|to-?dos?|minutes|decid\w*|agreed|they said|"
                   r"(?:he|she|they|someone) (?:said|say|mentioned|asked)|who said|discuss\w*)\b", re.I)

state = {"on": False, "stop": None, "started": 0.0, "file": None, "tap": None, "lines": []}  # lines: (seconds in, who, text)


def _loopback():
    """A recorder for what the PC is playing (the other people in a call)."""
    import soundcard as sc
    spk = sc.default_speaker()
    return sc.get_microphone(id=str(spk.name), include_loopback=True).recorder(samplerate=RATE, channels=1, blocksize=RATE // 10)


def _add(who, text, at):
    """One piece of the transcript: kept for questions, written to the file at once."""
    if not text:
        return
    state["lines"].append((at, who, text))
    m, s = divmod(int(at), 60)
    try:
        with open(state["file"], "a", encoding="utf-8") as f:
            f.write(f"**{m:02d}:{s:02d} {who}:** {text}\n\n")
    except OSError:
        log.exception("couldn't save the meeting transcript")


def _pieces(blocks, stop, who):
    """Cut a stream of 0.1 s blocks into pieces of talk and transcribe each: at a pause, or every PIECE seconds."""
    buf, quiet, t0 = [], 0, None
    while not stop.is_set() or not blocks.empty():
        try:
            block = blocks.get(timeout=0.5)
        except queue.Empty:
            continue
        loud = float(np.sqrt(np.mean(block ** 2))) > 0.01
        if loud and t0 is None:
            t0 = time.monotonic() - state["started"]
        buf.append(block)
        quiet = 0 if loud else quiet + 1
        if t0 is not None and (quiet * 0.1 >= PAUSE and len(buf) > 10 or len(buf) * 0.1 >= PIECE):
            try:
                _add(who, ears.transcribe(np.concatenate(buf).flatten()), t0)
            except Exception:
                log.exception("meeting transcription failed")
            buf, t0 = [], None
        elif t0 is None and len(buf) > 10:
            buf = buf[-3:]  # silence: keep only a little lead-in
    if buf and t0 is not None:
        _add(who, ears.transcribe(np.concatenate(buf).flatten()), t0)


def _record_pc(blocks, stop):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # soundcard warns about every silent gap ("data discontinuity")
        with _loopback() as rec:
            while not stop.is_set():
                blocks.put(rec.record(numframes=RATE // 10).astype(np.float32).reshape(-1, 1))


def start():
    """Start taking notes; returns what to say."""
    if state["on"]:
        return "I'm already taking notes of this meeting."
    try:
        import soundcard  # noqa: F401  only needed here
    except ImportError:
        return "To take meeting notes I need the soundcard package: run setup again, or pip install soundcard."
    FOLDER.mkdir(parents=True, exist_ok=True)
    stop, them, you = threading.Event(), queue.Queue(), queue.Queue()
    state.update(on=True, stop=stop, started=time.monotonic(), lines=[], tap=you,
                 file=FOLDER / time.strftime("%Y-%m-%d %H%M meeting.md"))
    state["file"].write_text(time.strftime("# Meeting notes, %A %d %B %Y, from %H:%M\n\n"), encoding="utf-8")
    ears.mic.taps.append(you)  # what the user says into the microphone, alongside Pointy's own listening

    def pc():
        try:
            _record_pc(them, stop)
        except Exception as e:
            log.exception("couldn't record the PC's sound")
            bus.ui.put(("notice", f"I can't hear what the PC is playing ({e}), so the notes only have what you say."))

    for target, name in ((pc, "meeting-pc"), (lambda: _pieces(them, stop, "Them"), "meeting-them"),
                         (lambda: _pieces(you, stop, "You"), "meeting-you")):
        threading.Thread(target=target, daemon=True, name=name).start()
    log.info("meeting notes started: %s", state["file"])
    return "Taking notes of this meeting. Say \"stop the meeting notes\" when it's over."


def stop():
    """Stop taking notes; returns what to say."""
    if not state["on"]:
        return "I'm not taking meeting notes right now."
    state["stop"].set()
    if state["tap"] in ears.mic.taps:
        ears.mic.taps.remove(state["tap"])
    state["on"] = False
    minutes = (time.monotonic() - state["started"]) / 60
    log.info("meeting notes stopped after %.0f min", minutes)
    return (f"Stopped. {minutes:.0f} minutes of notes are saved in Documents, Pointy, Meetings. "
            "Ask me to summarise it or list the action items.")


def status():
    """For the pill: "12 min" while notes are being taken, else ""."""
    return f"{(time.monotonic() - state['started']) / 60:.0f} min" if state["on"] else ""


def transcript(since=None):
    lines = [l for l in state["lines"] if since is None or l[0] >= since]
    return "\n".join(f"[{int(t) // 60:02d}:{int(t) % 60:02d}] {who}: {text}" for t, who, text in lines)


def reply(q):
    """(what to say, details) for starting, stopping, or "what did they just say"; None otherwise."""
    if START.match(q):
        return start(), ""
    if STOP.match(q):
        return stop(), ""
    if LAST.match(q) and (state["on"] or state["lines"]):
        recent = [text for t, who, text in state["lines"][-6:] if who == "Them"]
        if not recent:
            return "Nobody else has said anything I caught yet.", ""
        return " ".join(recent[-2:]), ""
    return None


def note_for(question):
    """The transcript, for a question about the meeting (the latest one, running or just ended); else ""."""
    if not state["lines"] or not ABOUT.search(question):
        return ""
    text = transcript()[-24000:]  # the last ~4000 words: enough for an hour of talk, within a small model's context
    return ("\n\nTranscript of the user's meeting so far, written by speech recognition (it may mishear words; "
            "\"You\" is the user, \"Them\" is everyone else on the call). Answer from it:\n" + text)
