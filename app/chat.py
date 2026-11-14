"""Sending a message to a person in a chat app by a fixed recipe, instead of the model clicking around: bring up
the app, search for the person, open their chat, type the message, and send it only after the user presses Enter.
Each step is checked on screen through Windows UI Automation; a step that can't be checked stops it, saying why.
After a send, "Viral is on WhatsApp." goes into memory, so next time "message Viral" knows the app."""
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


def names(person, label):
    """Whether a control's name is this person: every word of their name, as whole words."""
    words = [w for w in re.findall(r"\w+", person.lower()) if len(w) > 1]
    have = set(re.findall(r"\w+", label.lower()))
    return bool(words) and all(w in have for w in words)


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
    """Open the person's chat. Returns the message box's rect; raises RuntimeError (saying why) if a step fails."""
    name = APPS[app][0]
    bring_up(app)
    search = _wait_for(lambda cs: next((c for c in cs if c[1] == "field" and SEARCH.search(c[2])), None),
                       OPEN_WAIT, stop)
    if not search:
        raise RuntimeError(f"I couldn't find the search box in {name}, so I didn't send anything.")
    _click(search[0])
    hands.type_text(person)
    match = _wait_for(lambda cs: next((c for c in cs if c[1] != "field" and names(person, c[2])), None), STEP_WAIT, stop)
    if not match:
        raise RuntimeError(f"I couldn't find {person} in {name}, so I didn't send anything.")
    _click(match[0])
    box = _wait_for(lambda cs: next((c for c in cs if c[1] == "field" and COMPOSE.search(c[2])
                                     and not SEARCH.search(c[2])), None), STEP_WAIT, stop)
    if not box:
        raise RuntimeError(f"I opened {person} in {name}, but couldn't find where to type, so I didn't send anything.")
    return box[0]


def send(app, person, text, confirm, stop=None):
    """Type the message into the person's chat, and send it once `confirm()` says yes (the user pressed Enter).
    Returns (what to say, whether it was sent)."""
    name = APPS[app][0]
    box = open_chat(app, person, stop)
    _click(box)
    hands.type_text(text)
    time.sleep(0.8)  # the paste lands before the user is asked
    if not confirm():
        return f"I typed it in {person}'s chat on {name}, but didn't send it.", False
    hands.perform({"action": "key", "text": "enter"}, None)
    memory.remember([f"{person} is on {name}."])
    return f"Sent \"{text}\" to {person} on {name}.", True
