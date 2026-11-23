"""Commands clear enough to do without asking the model: "open youtube", "press enter", "scroll down", "play lofi",
"search amazon for shoes", "volume to 30", "find my resume", "send on it to Viral on WhatsApp". Done at once (a model call is 5-30 s, and a small model
gets these wrong surprisingly often: it opens a site's home page for a search, or says "I pressed Enter" and
doesn't). Anything not exactly one of these shapes goes to the model as before."""
import re
import urllib.parse

from . import chat, clips, desk, files, hands, health, instant, meeting, notes, reminders, replies, settings, weather, win32

LEAD = re.compile(r"^(?:(?:hey |ok |okay )?pointy[,.!]?\s*|bro[,.!]?\s*|please\s+|(?:can|could|will|would) you\s+|"
                  r"just\s+|now\s+)+", re.I)
TRAIL = re.compile(r"(?:\s+|,\s*)(?:please|bro|for me|in it|now|right now|quickly)$", re.I)
# Where a search goes on each site ({q} is the words, joined with +).
SEARCH = {
    "google": "google.com/search?q={q}", "youtube": "youtube.com/results?search_query={q}",
    "amazon": "amazon.in/s?k={q}", "flipkart": "flipkart.com/search?q={q}", "github": "github.com/search?q={q}",
    "spotify": "open.spotify.com/search/{q}", "wikipedia": "en.wikipedia.org/w/index.php?search={q}",
    "maps": "google.com/maps/search/{q}", "google maps": "google.com/maps/search/{q}",
    "reddit": "reddit.com/search/?q={q}", "bing": "bing.com/search?q={q}", "images": "google.com/search?tbm=isch&q={q}",
    "google images": "google.com/search?tbm=isch&q={q}", "twitter": "x.com/search?q={q}", "x": "x.com/search?q={q}",
    "linkedin": "linkedin.com/search/results/all/?keywords={q}", "stackoverflow": "stackoverflow.com/search?q={q}",
    "stack overflow": "stackoverflow.com/search?q={q}", "npm": "npmjs.com/search?q={q}", "pypi": "pypi.org/search/?q={q}",
    "myntra": "myntra.com/{q}", "netflix": "netflix.com/search?q={q}", "duckduckgo": "duckduckgo.com/?q={q}",
}
HOME = {**{name: url.split("/")[0] for name, url in SEARCH.items()},
        "maps": "google.com/maps", "google maps": "google.com/maps", "images": "images.google.com",
        "google images": "images.google.com", "gmail": "mail.google.com", "whatsapp": "web.whatsapp.com", "chatgpt": "chatgpt.com", "instagram": "instagram.com",
        "facebook": "facebook.com", "calendar": "calendar.google.com", "drive": "drive.google.com",
        "google docs": "docs.google.com", "google sheets": "sheets.google.com", "claude": "claude.ai"}
SITE = "|".join(sorted(map(re.escape, SEARCH), key=len, reverse=True))
SEARCHES = [re.compile(p, re.I) for p in (
    rf"^(?:open (?:{SITE}) and )?(?:search|look up|find)(?: for)? (?P<q>.+?) (?:on|in|at) (?P<site>{SITE})$",
    rf"^(?:search|check) (?P<site>{SITE}) for (?P<q>.+)$",
    rf"^(?:open|go to) (?P<site>{SITE}) and (?:search|look)(?: up)?(?: for)? (?P<q>.+)$",
    r"^(?P<site>google) (?P<q>.+)$",
)]
OPEN = re.compile(r"^(?:open(?: up)?|launch|start|go to|goto|take me to|bring up|pull up|i need|i want|get me|show me)"
                  r" (?:the |my |a )?(?P<what>[\w .+-]{2,40}?)(?: app| website| site| page)?$", re.I)
SCROLL = re.compile(r"^scroll (?:(?:a bit|a little|more|further) )?(down|up)(?: (?:a bit|a little|more|further))?$", re.I)
PRESS = re.compile(r"^(?:press|hit|tap)(?: the)? (?P<keys>[\w+ ]{1,30}?)(?: key| button)?$", re.I)
TYPE = re.compile(r"^type(?: out)? (?P<text>.+)$", re.I | re.S)
TYPE_WHERE = re.compile(r"^(it|this|that|them)$|\b(in|into|on|at)\s+(the|my|this|that|a)\b", re.I)  # needs a look
PLAY = re.compile(r"^(?:(?:open|go to) youtube and )?play\b", re.I)
ON_SCREEN = re.compile(r"\b(it|this|that|these|those|them|here|there|first|second|third|last|next|link|tab|file|"
                       r"folder|video|result|one)\b", re.I)  # about what's on screen now: the model has to look


def _act(action, text="", say="", label=""):
    return {"action": action, "box": None, "text": text, "label": label, "say": say, "direct": True}


def clean(question):
    """The command without "hey pointy", "bro", "please", "for me" and the like."""
    q = question.strip().strip(" .!?")
    for _ in range(3):
        q = TRAIL.sub("", LEAD.sub("", q)).strip(" .!?,")
    return q


def reply(question):
    """A question answered without the model: {"say", "details", "remind" (a reminder to set), "lists" (notes
    changed)}, or None. The time, a sum, a unit conversion, notes, the clipboard history; "remind me in 20 minutes to
    call Ravi", "every weekday at 9 open my mail", "focus for 25 minutes"."""
    q = clean(question)
    said = instant.answer(q)
    if said:
        return {"say": said}
    got = meeting.reply(q)  # "take notes of this meeting", "what did they just say"
    if got:
        return {"say": got[0], "details": got[1]}
    said = weather.reply(q)  # "what's the weather", "will it rain tomorrow", "good morning"
    if said:
        return {"say": said}
    got = health.reply(q)  # "how's my battery", "why is my pc slow"
    if got:
        return {"say": got[0], "details": got[1]}
    if desk.FROZEN.match(q) and not desk.frozen():
        return {"say": "Nothing looks frozen right now: every window is answering Windows."}
    got = notes.reply(q)
    if got:
        return {"say": got[0], "details": got[1], "lists": True}
    got = clips.reply(q)
    if got:
        return {"say": got[0], "details": got[1]}
    got = reminders.parse(q)
    return {"say": got["say"], "remind": got} if got else None


def act(question):
    """The action for a plain command, or None when the model should work it out."""
    q = clean(question)
    if not q or "\n" in q or len(q) > 120:
        return None
    m = SCROLL.match(q)
    if m:
        return _act("scroll_" + m.group(1).lower())
    setting = settings.parse(q)  # "volume to 30", "dark mode", "turn on bluetooth"
    if setting:
        return _act("setting", setting)
    got = desk.parse(q)  # "pause", "next song", "new tab", "put chrome on the left and vs code on the right"
    if got:
        return _act(got[0], got[1], say=got[2])
    pasted = clips.wanted(q)  # "paste what I copied before this", "paste number 3"
    if pasted:
        return _act("paste", pasted)
    m = PRESS.match(q)
    if m:
        keys = re.sub(r"\s*(?:\+|\bplus\b|\s)\s*", "+", m.group("keys").strip().lower())
        if hands.parse_keys(keys):
            return _act("key", keys, say=f"Pressing {keys}.")
    m = TYPE.match(question.strip())  # their exact words, typed where the cursor is
    if m and not TYPE_WHERE.search(m.group("text")):
        return _act("type", m.group("text").strip(), say="Typing it.")
    got = chat.parse(question)  # only with an app to send it in: named, or remembered for this person
    if got and chat.app_for(question, got[0], win32.window_title(win32.user32.GetForegroundWindow())):
        return _act("message", got[1], label=got[0])
    if " " in q and q.lower() in HOME:  # "google maps", "google docs": the site itself, not a search for "maps"
        return _act("open", HOME[q.lower()], say=f"Opening {q}.")
    for pat in SEARCHES:
        m = pat.match(q)
        if m and not ON_SCREEN.search(m.group("q")):
            url = SEARCH[m.group("site").lower()].format(q=urllib.parse.quote_plus(m.group("q")))
            return _act("open", url, say=f"Searching {m.group('site')} for {m.group('q')}.")
    if PLAY.match(q) and " and " not in PLAY.sub("", q):
        what = replies.PLAY_WHAT.search(q)
        if what and not ON_SCREEN.search(what.group(1)) and not re.match(r"(the|my|our)\b", what.group(1), re.I):
            return _act("play", what.group(1).strip(" .!?"))
    want = files.parse(q)  # "open downloads", "find my resume", "open the pdf I downloaded yesterday"
    if want and "folder" in want:
        return _act("file", *files.find(want))
    m = OPEN.match(q)
    if m and " and " not in q and not ON_SCREEN.search(m.group("what")):
        what = m.group("what").strip()
        sure = re.match(r"open|launch|go ?to", q, re.I)  # "I need help" isn't "open the Get Help app"
        apps = hands.start_apps()
        if hands.find_app(what) if sure else any(n.casefold() == what.casefold() for n in apps):
            return _act("open", what, say=f"Opening {what}.")  # an installed app first ("spotify"), else its site
        if what.lower() in HOME:
            return _act("open", HOME[what.lower()], say=f"Opening {what}.")
        if hands.SITE.match(what.replace(" ", "")) and "." in what:
            return _act("open", what.replace(" ", ""), say=f"Opening {what}.")
    found = want and files.find(want)  # after apps and sites: "open my spotify" is the app, not a file named so
    return _act("file", *found) if found else None
