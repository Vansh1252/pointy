"""Sending a message to a person in a chat app by a fixed recipe, instead of the model clicking around: bring up
the app, search for the person, open their chat, type the message, and send it only after the user presses Enter.
Each step is checked on screen through Windows UI Automation; a step that can't be checked stops it, saying why.
After a send, "Viral is on WhatsApp." goes into memory, so next time "message Viral" knows the app."""
import difflib
import os
import re
import time
import webbrowser

from . import hands, memory, uia, win32

APPS = {  # what the user says -> (its name, and its web address when it isn't installed as an app)
    "whatsapp": ("WhatsApp", "web.whatsapp.com"),
    "slack": ("Slack", "app.slack.com"),
    "clickup": ("ClickUp", "app.clickup.com"),
    "teams": ("Teams", "teams.microsoft.com"),
    "discord": ("Discord", "discord.com/app"),
    "telegram": ("Telegram", "web.telegram.org"),
    "messenger": ("Messenger", "www.messenger.com"),
    "instagram": ("Instagram", "www.instagram.com/direct/inbox/"),
}
NAMED = re.compile(r"\b(" + "|".join(APPS) + r")\b", re.I)
EVERYWHERE = (-100000, -100000, 200000, 200000)  # every monitor: the app may open on another screen
SEARCH = re.compile(r"\b(search|find|jump to|go to|new chat)\b", re.I)
COMPOSE = re.compile(r"\b(message|type|write|reply|compose|chat)\b", re.I)
OPEN_WAIT = 20.0  # a web app can take a while to load
STEP_WAIT = 8.0


def app_for(question, person, front_title=""):
    """Which chat app to use: the one named in the question, else the one remembered for this person, else the
    chat app already in front. None when it's anyone's guess."""
    m = NAMED.search(question)
    if m:
        return m.group(1).lower()
    known = re.compile(rf"\b{re.escape(person)}\b.*?\b({'|'.join(APPS)})\b", re.I)
    for fact in memory.load_memories():
        m = known.search(fact["text"])
        if m:
            return m.group(1).lower()
    m = NAMED.search(front_title or "")
    return m.group(1).lower() if m else None


APP_WORDS = "|".join(APPS)
FILLER = re.compile(r"^(hey point\w*,?|point(y|ie|ing),?|bro,?|please|can (you|i)|could you|will you|just|now|"
                    r"(i|you) (need|have|want) to|\s)+", re.I)
# Spoken, with other things said around it: "It's not gone, I need to send message to Harsh Rana, can you call me."
SAID = re.compile(r"\bsend (?:a |the )?(?:message|msg|text|dm) to (?P<who>\w+(?:\s+(?-i:[A-Z])\w+)?)"
                  r"\s*(?:,|:|\bthat\b|\bsaying\b|\band say\b|\bto say\b)\s*(?P<text>[^.!?]+[?]?)", re.I)
ON_APP = re.compile(rf"\s+(?:on|in|via|over|through)\s+(?:{APP_WORDS})\b", re.I)
TAIL = re.compile(r"\s+(?:please|bro|in it|now)\s*[.!?]*$", re.I)
SEND = re.compile(r"^(?:send|write)\s+(?:a\s+message\s+)?(?:saying\s+)?(?P<text>.+?)\s+to\s+(?P<who>\w+(?:\s+(?-i:[A-Z])\w+)?)$", re.I)
TO_WHO = re.compile(rf"^(?:message|text|tell|ping|dm|reply to|send|write to|{APP_WORDS})\s+(?P<who>\w+(?:\s+(?-i:[A-Z])\w+)?)"
                    r"(?:\s+(?:that|saying|to say|and say))?[\s,:]+(?P<text>.+)$", re.I)
NOT_A_NAME = {"a", "the", "message", "him", "her", "them", "to", "my", "this", "that", "it", "hi", "hello", "me",
              "us", "everyone", "you", "someone", "an", "some"}
GREETINGS = {"hey", "please", "can", "are", "is", "what", "when", "where", "why", "how", "good", "thanks", "thank",
             "sorry", "yes", "no", "ok", "okay", "call", "let", "will", "meeting", "happy"}


def parse(question):
    """("Viral", "on it") from "bro send on it to Viral on WhatsApp" or "message Viral hi"; None when the
    sentence isn't one of those simple shapes (then the model's reading is used)."""
    q = ON_APP.sub("", FILLER.sub("", question.strip()))
    for _ in range(2):  # "... on WhatsApp please"
        q = TAIL.sub("", q).strip(" .!?")
    for pat in (SAID, SEND, TO_WHO):
        m = pat.search(ON_APP.sub("", question)) if pat is SAID else pat.match(q)
        if not m:
            continue
        who, text = m.group("who"), m.group("text")
        first, _, second = who.partition(" ")
        if second and (len(second) < 3 or second.lower() in NOT_A_NAME | GREETINGS):  # "Viral Hello there", "Ravi I'm late"
            who, text = first, f"{second} {text}" if pat is TO_WHO else text
            text = re.sub(r"^(I) (['’]\w+)", r"\1\2", text)
        if (who.lower() not in NOT_A_NAME and text.strip()
                and text.lower().strip(" .") not in ("a message", "message", "a text", "a msg", "a dm")):
            return who, text.strip(" .\"'")
    return None


def _words(text):
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2}


def fix(act, question):
    """Small models get the message action half right: "message to Viral" as the person, a made-up text ("Hi there!
    How can I assist you?") instead of the user's own words, or "open ClickUp" instead of the message. Mends it
    from the question, in place."""
    got = parse(question)
    if act["action"] == "open" and got and NAMED.search(f"{act['text']} {act['label']}") and NAMED.search(question):
        act.update(action="message", label="", text="")  # asked to message someone: the recipe opens the app itself
    if act["action"] != "message":
        return act
    label = re.sub(r"\b(message|send|to|chat|with|dm|on|" + APP_WORDS + r")\b", " ", act["label"], flags=re.I)
    act["label"] = " ".join(label.split())
    if got:
        who, text = got
        if not act["label"] or not names(act["label"], who) and not names(who, act["label"]):
            act["label"] = who
        q = _words(question)
        if not act["text"] or len(_words(act["text"]) & q) < len(_words(act["text"])) / 2:  # not what they said
            act["text"] = text
    return act


def enter_to_send(act, front_title):
    """In a chat app, "click the Send button" becomes Enter: the button is a small icon a model's guessed spot
    misses (the message stayed typed and unsent), and Enter sends in every one of these apps."""
    if act["action"] == "click" and re.search(r"\bsend\b", act["label"], re.I) and NAMED.search(front_title or ""):
        act.update(action="key", text="enter", box=None, rect=None, control=None)
    return act


def names(person, label):
    """Whether a control's name is this person: every word of their name, as whole words."""
    words = [w for w in re.findall(r"\w+", person.lower()) if len(w) > 1]
    have = set(re.findall(r"\w+", label.lower()))
    return bool(words) and all(w in have for w in words)


def _letters(text):
    return re.sub(r"[^a-z0-9]", "", text.lower())


def sounds_like(person, label):
    """How well a control's name fits the person as heard, 0-1. Speech-to-text mangles names ("Harsh Rana" came
    through as "hersh Rana" and "her Shana"), so the heard name is compared, letters only, with the start of the
    control's name. 1.0 for an exact match; under 0.8 isn't them."""
    if names(person, label):
        return 1.0
    said, words = _letters(person), re.findall(r"\w+", label)
    if len(said) < 4:
        return 0.0
    n = len(person.split())
    return max((difflib.SequenceMatcher(None, said, _letters("".join(words[:k]))).ratio()
                for k in {n, n + 1, max(n - 1, 1)} if words[:k]), default=0.0)


def who_on_screen(person, controls):
    """The control that is this person (a chat in the list, a search result), best fit first; None under 0.8."""
    scored = [(sounds_like(person, c[2]), c) for c in controls if c[1] != "field"]
    score, best = max(scored, key=lambda s: s[0], default=(0, None))
    return best if score >= 0.8 else None


def _wait_for(pick, timeout, stop):
    t = time.monotonic()
    while True:
        if stop is not None and stop.is_set():
            raise RuntimeError("Stopped.")
        found = pick(uia.on_screen(EVERYWHERE, 400))
        if found or time.monotonic() - t > timeout:
            return found
        time.sleep(0.5)


def _click(rect):
    from pynput import mouse
    m = mouse.Controller()
    m.position = (round((rect[0] + rect[2]) / 2), round((rect[1] + rect[3]) / 2))
    time.sleep(0.08)
    m.click(mouse.Button.left)
    time.sleep(0.3)


def bring_up(app):
    """The app's window to the front if it's open; otherwise open it (installed app first, else the website)."""
    name, url = APPS[app]
    hwnd = win32.find_window(name)
    if hwnd:
        win32.bring_to_front(hwnd)
        time.sleep(0.4)
        return
    appid = hands.find_app(name)
    if appid:
        os.startfile("shell:AppsFolder\\" + appid)
    else:
        webbrowser.open("https://" + url)


def open_chat(app, person, stop=None):
    """Open the person's chat. Returns (the message box's rect, their name as the app shows it); raises
    RuntimeError (saying why) if a step fails."""
    name = APPS[app][0]
    bring_up(app)
    find_box = lambda cs: next((c for c in cs if c[1] == "field" and SEARCH.search(c[2])), None)  # noqa: E731
    # their chat already in the list (or open): click it, no search needed, and a misheard name still finds them
    ready = _wait_for(lambda cs: who_on_screen(person, cs) or find_box(cs), OPEN_WAIT, stop)
    if not ready:
        raise RuntimeError(f"I couldn't find the search box in {name}, so I didn't send anything.")
    match = ready if ready[1] != "field" else None
    if not match:
        _click(ready[0])
        hands.type_text(person)
        match = _wait_for(lambda cs: who_on_screen(person, cs), STEP_WAIT, stop)
    if not match:
        raise RuntimeError(f"I couldn't find {person} in {name}, so I didn't send anything.")
    shown = re.split(r"[,\n(]| - ", match[2])[0].strip()  # "Harsh Rana, online": the name the app shows
    _click(match[0])
    box = _wait_for(lambda cs: next((c for c in cs if c[1] == "field" and COMPOSE.search(c[2])
                                     and not SEARCH.search(c[2])), None), STEP_WAIT, stop)
    if not box:
        raise RuntimeError(f"I opened {person} in {name}, but couldn't find where to type, so I didn't send anything.")
    return box[0], shown if sounds_like(person, shown) >= 0.8 else person


def send(app, person, text, confirm, stop=None):
    """Type the message into the person's chat, and send it once `confirm()` says yes (the user pressed Enter).
    Returns (what to say, whether it was sent)."""
    name = APPS[app][0]
    box, person = open_chat(app, person, stop)  # their name as the app shows it, not as it was heard
    _click(box)
    hands.type_text(text)
    time.sleep(0.8)  # the paste lands before the user is asked
    if not confirm(person):
        return f"I typed it in {person}'s chat on {name}, but didn't send it.", False
    hands.perform({"action": "key", "text": "enter"}, None)
    memory.remember([f"{person} is on {name}."])
    return f"Sent \"{text}\" to {person} on {name}.", True
