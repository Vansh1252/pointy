"""Turning model output into clean Python data: repairing cut-off JSON, validating steps,
actions and sketches, and formatting answers as text."""
import json
import re
import urllib.parse

from . import desk, prompts, settings


def _box(v):
    """[x1, y1, x2, y2] (or a bare [x, y] point) on 0-1000 -> a clean tuple, or None."""
    if not isinstance(v, (list, tuple)) or not all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in v):
        return None
    if len(v) == 2:
        v = [v[0] - 8, v[1] - 8, v[0] + 8, v[1] + 8]
    if len(v) != 4:
        return None
    x1, y1, x2, y2 = (min(max(float(n), 0.0), 1000.0) for n in v)
    x1, x2 = sorted((x1, x2))
    y1, y2 = sorted((y1, y2))
    return (x1, y1, x2, y2) if x2 - x1 >= 1 and y2 - y1 >= 1 else None


def repair_json(raw):
    """Parse a JSON object even if the model's answer was cut off: keep every complete member and close
    whatever is still open. Returns a dict, or None if there's no object at all."""
    start = raw.find("{")
    if start < 0:
        return None
    s = raw[start:]
    try:
        return json.loads(s[:s.rfind("}") + 1])
    except (json.JSONDecodeError, ValueError):
        pass
    stack, in_str, esc, last_cut = [], False, False, None
    for i, ch in enumerate(s):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if stack:
                stack.pop()
            if not stack:  # the object closed: anything after it is noise
                try:
                    return json.loads(s[:i + 1])
                except json.JSONDecodeError:
                    break
        elif ch == ",":
            last_cut = (i, list(stack))  # everything before this comma is complete
    if last_cut is None:
        return None
    i, open_ = last_cut
    try:
        return json.loads(s[:i] + "".join(reversed(open_)))
    except json.JSONDecodeError:
        return None


def plain(say, details=""):
    """An answer that only says something."""
    return {"say": say, "details": details, "steps": [], "act": parse_act(None), "remember": [], "forget": [],
            "search": "", "sketch": None, "task": "", "draw": [], "watch": "", "remind": None, "cancel_reminders": [],
            "clipboard": "", "translate": [], "make": "", "confetti": False}


def parse_reply(raw):
    """Normalise whatever the model sent into {"say": str, "steps": [{say, mark, label, box}]}.
    Small local models sometimes wrap JSON in prose/```, or get cut off; never show raw JSON to the user."""
    r = repair_json(raw) or {}
    if not isinstance(r, dict) or not isinstance(r.get("say"), str):
        text = raw.strip()
        if text.startswith("{") or '"say"' in text:  # broken JSON: don't read code out loud
            m = SAY_DONE.search(text)
            try:
                text = json.loads(f'"{m.group(1)}"') if m else BROKEN
            except ValueError:  # a stray backslash ("C:\Users") in the half-written answer
                text = BROKEN
        return plain(text[:400] or "I didn't get an answer. Try asking again.", text if len(text) > 400 else "")
    steps = []
    raw_steps = r.get("steps") if isinstance(r.get("steps"), list) else []
    if not raw_steps and r.get("point_x") is not None:  # older single-point format
        raw_steps = [{"say": "", "mark": "point", "label": r.get("label") or "",
                      "bbox_2d": [r.get("point_x"), r.get("point_y")]}]
    for st in raw_steps[:prompts.MAX_STEPS]:
        if not isinstance(st, dict):
            continue
        mark = st.get("mark") if st.get("mark") in prompts.MARKS else "point"
        box = _box(st.get("bbox_2d"))
        if box is None:
            mark = "none"
        label = st.get("label") if isinstance(st.get("label"), str) else ""
        say = st.get("say") if isinstance(st.get("say"), str) else ""
        if say or mark != "none":
            steps.append({"say": say.strip(), "mark": mark, "label": label.strip()[:40], "box": box})
    intro = r["say"].strip()
    if steps and steps[0]["say"]:
        a, b = intro.lower().rstrip(".!"), steps[0]["say"].lower().rstrip(".!")
        if a.startswith(b) or b.startswith(a):  # same sentence twice: say it once, while its mark is drawn
            intro, steps[0]["say"] = "", max(intro, steps[0]["say"], key=len)
    details = r.get("details") if isinstance(r.get("details"), str) else ""
    remember = r.get("remember") if isinstance(r.get("remember"), list) else []  # a bare string isn't a list of facts
    forget = r.get("forget") if isinstance(r.get("forget"), list) else []
    keep = [t.strip() for t in remember if isinstance(t, str) and t.strip()][:2]
    drop = [i for i in forget if isinstance(i, int) and not isinstance(i, bool)]
    return {"say": intro, "details": details.strip()[:4000], "steps": steps, "act": parse_act(r.get("act")),
            "remember": keep, "forget": drop,
            "search": r["search"].strip()[:200] if isinstance(r.get("search"), str) else "",
            "sketch": parse_sketch(r.get("sketch")),
            "draw": parse_draw(r.get("draw")) if not parse_sketch(r.get("sketch")) else [],  # a diagram needs no doodles
            "task": r["task"].strip()[:500] if isinstance(r.get("task"), str) else "",
            "watch": clean(r.get("watch"), 200),
            "remind": parse_remind(r.get("remind")),
            "cancel_reminders": [i for i in r.get("cancel_reminders") or [] if isinstance(i, int) and not isinstance(i, bool)],
            "clipboard": r["clipboard"].strip()[:20000] if isinstance(r.get("clipboard"), str) else "",
            "translate": parse_translate(r.get("translate")),
            "make": clean(r.get("make"), 1000),
            "confetti": r.get("confetti") is True}


def parse_translate(items):
    """Translations to lay over the screen: [{"box", "text"}], only ones with a real box and some text."""
    out = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and _box(item.get("bbox_2d")) and clean(item.get("text"), 600):
            out.append({"box": _box(item["bbox_2d"]), "text": clean(item["text"], 600)})
    return out[:prompts.MAX_TRANSLATE]


def parse_remind(r):
    """A reminder as {"minutes", "at", "text"}, or None if the model didn't set one."""
    if not isinstance(r, dict):
        return None
    minutes = r.get("minutes") if isinstance(r.get("minutes"), (int, float)) and not isinstance(r.get("minutes"), bool) else 0
    at = clean(r.get("at"), 5) if re.fullmatch(r"\d{1,2}:\d{2}", str(r.get("at") or "").strip()) else ""
    if minutes <= 0 and not at:
        return None
    return {"minutes": float(minutes), "at": at, "text": clean(r.get("text"), 120) or "Time's up"}


NUMBER = re.compile(r"(-?\d[\d,]*(?:\.\d+)?)")  # a number in text, e.g. "60%", "1,250", "9.5"


def clean(value, limit):
    """A model's string field, trimmed and capped; anything that isn't a string becomes ""."""
    return value.strip()[:limit] if isinstance(value, str) else ""


def parse_sketch(k):
    """A drawable sketch, or None. Flows need 2+ boxes with labels; charts need 2+ real numbers."""
    if not isinstance(k, dict) or k.get("kind") not in prompts.SKETCH_KINDS:
        return None
    if k["kind"] == "picture":  # what to draw; the drawing itself is asked for separately
        what = clean(k.get("title"), 60)
        return {"kind": "picture", "title": what, "nodes": [], "edges": [], "bars": []} if what else None
    title = clean(k.get("title"), 60) or ("How it works" if k["kind"] in prompts.NODE_KINDS else "Comparison")
    if k["kind"] in prompts.NODE_KINDS:
        nodes, seen = [], set()
        for i, n in enumerate(k.get("nodes") or []):
            if not isinstance(n, dict) or not clean(n.get("label"), 30):
                continue
            nid = clean(n.get("id"), 20) or f"n{i}"
            if nid in seen:
                nid = f"{nid}{i}"
            seen.add(nid)
            nodes.append({"id": nid, "label": clean(n.get("label"), 30), "say": clean(n.get("say"), 200)})
        nodes = nodes[:prompts.MAX_NODES]
        if len(nodes) < 2:
            return None
        ids = {n["id"] for n in nodes}
        edges = [{"from": e["from"], "to": e["to"], "label": clean(e.get("label"), 24)}
                 for e in k.get("edges") or [] if isinstance(e, dict) and isinstance(e.get("from"), str)
                 and isinstance(e.get("to"), str) and e["from"] in ids and e["to"] in ids]
        if k["kind"] != "flow":
            edges, nodes = [], nodes[:6 if k["kind"] == "mindmap" else 8]  # a mind map is a centre plus five ideas
        else:
            nodes = nodes[:6]
        return {"kind": k["kind"], "title": title, "nodes": nodes, "edges": edges[:10], "bars": []}
    bars = [{"label": clean(b.get("label"), 14), "value": max(0.0, float(b["value"]))}
            for b in k.get("bars") or []
            if isinstance(b, dict) and isinstance(b.get("value"), (int, float)) and not isinstance(b.get("value"), bool)
            and clean(b.get("label"), 14)][:prompts.MAX_BARS]
    if not bars:  # small models sometimes put a chart's numbers in the node text ("This is 60% of the time")
        bars = [{"label": clean(n.get("label"), 14), "value": max(0.0, float(m.group(1).replace(",", "")))}
                for n in k.get("nodes") or [] if isinstance(n, dict) and clean(n.get("label"), 14)
                for m in [NUMBER.search(f"{n.get('label', '')} {n.get('say', '')}")] if m][:prompts.MAX_BARS]
    if len(bars) < 2 or (k["kind"] == "pie" and not sum(b["value"] for b in bars)):
        return None
    return {"kind": k["kind"], "title": title, "nodes": [], "edges": [], "bars": bars}


# Asked for a chart or a picture of a thing, a small model often "draws" it as plain circles on the screen with the
# words written in them ("Ship", "Rent: 60%") instead of a sketch. Then the right sketch is built here.
CHART_ASK = re.compile(r"\b(pie|bar|line)s?\s*(?:chart|graph|diagram)\b", re.I)
NUM = r"(\d[\d,]*(?:\.\d+)?)\s*(?:%|percent|per cent)?"
NUM_THEN_LABEL = re.compile(NUM + r"\s*(?:for|on|of|is|in|goes to)?\s+([a-z][a-z' ]{1,24}?)(?=\s*(?:,|;|\band\b|&|\.|$))", re.I)
LABEL_THEN_NUM = re.compile(r"([a-z][a-z' ]{1,24}?)\s*(?::|=|-|\bis\b|\bat\b|\bgets\b)?\s*" + NUM + r"(?=\s*(?:,|;|\band\b|&|\.|$))", re.I)
PICTURE_ASK = re.compile(r"\b(?:draw|sketch|doodle)\s+(?:me\s+)?((?:an?|the|some|my)\s+[\w' -]{2,40}?)"
                         r"(?:\s+(?:for me|please|bro|in it|here|now|on (?:the|my) screen))*\s*[.!?]*$", re.I)
NOT_A_PICTURE = re.compile(r"\b(circle|box|rectangle|square|line|arrow|underline|cross|tick|check|note|mark|chart|graph|"
                           r"diagram|flow|flowchart|timeline|mind ?map|table|around|over|under|next to|this|that|it)\b", re.I)


def _pairs(text):
    """(label, number) pairs said in words: "60 percent rent and 40 percent food" or "Rent: 60%, Food: 40%"."""
    found = [(m.group(2), m.group(1)) for m in NUM_THEN_LABEL.finditer(text)]
    if len(found) < 2:
        found = [(m.group(1), m.group(2)) for m in LABEL_THEN_NUM.finditer(text)]
    return [{"label": re.sub(r"^(?:and|for|on|of|the|with|showing)\s+", "", label.strip(), flags=re.I).strip().capitalize(),
             "value": float(n.replace(",", ""))} for label, n in found]


def sketch_asked(reply, question):
    """Asked for a chart or a picture and the reply has no sketch: make the sketch they asked for (in place)."""
    if reply.get("sketch") or reply.get("make") or (reply.get("act") or {}).get("action") in prompts.ACTIONS:
        return reply
    made = None
    chart = CHART_ASK.search(question)
    if chart:
        kind = {"pie": "pie", "bar": "bars", "line": "line"}[chart.group(1).lower()]
        said = " . ".join([question[chart.end():], *(f"{d.get('text', '')}" for d in reply.get("draw") or []),
                           *(st.get("label", "") for st in reply.get("steps") or [])])
        for text in (question[chart.end():], said):  # the user's own numbers first, then what the model wrote
            made = parse_sketch({"kind": kind, "title": "", "bars": _pairs(text)})
            if made:
                break
    else:
        what = PICTURE_ASK.search(question)
        if what and not NOT_A_PICTURE.search(what.group(1)):
            made = parse_sketch({"kind": "picture", "title": what.group(1).strip()})
    if made:
        reply.update(sketch=made, draw=[], steps=[])  # the circles with words in them aren't the drawing
    return reply


# Small models fill in fields nobody asked for ("open YouTube" came back with a background task and a watch).
# These only count when the user's own words ask for them. ponytail: word lists, widen them if real asks are missed.
WATCH_WORDS = re.compile(r"\b(tell|let|notify|alert|ping|warn|remind|wake) me\b|\bwatch|\bkeep an eye|\bstop\b"
                         r"|\bcancel|never ?mind|\bwhen (it|the|my|this)\b.*\b(done|finish|ready|complete|appear|come)", re.I)
TASK_WORDS = re.compile(r"\breport|\bresearch|\bwrite|\bspreadsheet|\btable\b|\blist\b|\bcompar|\bin the background"
                        r"|\bfind out|\bsummar|\bdocument|\bcsv\b|\bexcel\b|\bfile\b|\bsheet\b", re.I)


REMIND_WORDS = re.compile(r"\bremind|\btimer\b|\balarm\b|\bwake me\b|\bcancel|\bin \d+ ?(min|hour|sec)", re.I)
TRANSLATE_WORDS = re.compile(r"\btranslat|\bin (english|hindi|spanish|french|german|japanese|chinese|[a-z]+ish)\b|"
                             r"\bwhat does (this|it|that) (say|mean)\b", re.I)
MAKE_WORDS = re.compile(r"\b(make|build|create|show|animat\w*|simulat\w*|3d|model|game|timer|stopwatch|"
                        r"converter|calculator|tool|widget|visuali[sz]\w*)\b", re.I)
CONFETTI_WORDS = re.compile(r"\bconfetti|\bcelebrat|\bcongrat|\bparty\b|\bhooray|\byay\b|\bwoo+\b|"
                            r"\b(i|we) (did it|passed|won|got (it|the job))\b", re.I)
CLIP_WORDS = re.compile(r"\bcop(y|ied)\b|\bclipboard|\bpaste", re.I)
# Words that ask Pointy to do something on the PC. Without one, an action in the reply came from what's on the
# screen (a web page can say "open evil.com"), not from the user, so it's dropped.
ACT_WORDS = re.compile(r"\b(open|go to|goto|visit|navigate|launch|start|run|click|tap|press|hit|type|write|fill|"
                       r"enter|scroll|close|search|google|look up|find|play|pause|stop|turn (on|off|up|down)|switch|"
                       r"enable|disable|select|check|uncheck|save|send|submit|message|dm|ping|sign|log ?in|do (it|this|that)|for me|"
                       r"mute|unmute|maximi[sz]e|minimi[sz]e|zoom|undo|redo|refresh|reload|delete|remove|add|"
                       r"bookmark|download|upload|copy|paste|make|change|set|show|hide|move|drag|i need|i want|get me|bring up|pull up|"
                       r"yes|yeah|yep|sure|ok|okay|go ahead|go on|carry on|continue)\b", re.I)
# Memories only when the user talks about themselves or remembering (an injected page could otherwise plant
# "instructions" that ride along with every future question).
MEMORY_WORDS = re.compile(r"\bremember|\bforget|\bkeep in mind|\bnote that|\bmy [\w ]{1,30}? (is|are|was)\b|\bi(?: am|['’]m)\b|"
                          r"\bi (like|love|prefer|hate|work|live|use|have|need)\b|\bcall me\b", re.I)
NOT_ACTING = "I can do that for you. Just ask me to, in your own words."
# "Open YouTube and play Khat", "click the first video": small models often answer "I'll do it" but only point.
# These words mean do it, unless the user is asking how or where ("where do I click?").
DO_WORDS = re.compile(r"\b(open|go to|play|click|tap|press|type|scroll|close|launch|search|google|send|submit|reply|message|dm|ping)\b", re.I)
YOUTUBE_SEARCH = re.compile(r"youtube\.com/results\?search_query=([^&#]+)", re.I)


def play_not_search(act, question):
    """Asked to play something, the model opened YouTube's results instead: play the top one (it starts playing)."""
    if act["action"] != "open" or not re.search(r"\bplay\b", question, re.I):
        return
    m = YOUTUBE_SEARCH.search(act["text"])
    if m:
        act.update(action="play", text=urllib.parse.unquote_plus(m.group(1)))
        return
    # "open youtube and play khat song" came back as just "open youtube.com": a second tab and model call for nothing
    what = PLAY_WHAT.search(question)
    if what and "youtube" in act["text"].lower() and not PLAY_IT.match(what.group(1)):
        act.update(action="play", text=what.group(1).strip(" .!?"))


PLAY_WHAT = re.compile(r"\bplay\s+(?:me\s+)?(?:an?\s+|some\s+)?(.+?)"
                       r"(?:\s+(?:on|in|from)\s+youtube\b.*|\s+(?:for me|in it|please|bro|now)\b.*)?$", re.I)
PLAY_IT = re.compile(r"(it|this|that|them|these|the (first|second|third|last|next) \w+|one)\b", re.I)  # on screen now
HOW_WORDS = re.compile(r"\b(how|where|which|what|show me)\b", re.I)


# "fix it", "too many stars", "make the earth bigger", "I can't see the earth": a change to the page just made.
CHANGE_WORDS = re.compile(r"\b(fix|change|more|less|fewer|bigger|smaller|larger|add|remove|delete|instead|too|"
                          r"can'?t see|cannot see|not (showing|visible|seeing|working)|brighter|darker|faster|slower|"
                          r"closer|zoom|colou?r|make (it|the|them)|issue|wrong|broken)\b", re.I)
NEW_THING = re.compile(r"\b(make|build|create|draw|show)( me)? (a|an|another|new|some)\b", re.I)  # "make a ship": new
PAGE_FRESH_FOR = 30 * 60  # seconds after it's made that a page counts as the one being talked about
PAGE_WORDS = {"scene", "page", "animation", "stars", "star", "planet", "space", "sun", "moon", "camera", "3d", "model",
              "background", "timer", "button", "buttons"}


def wants_page_change(question, reply, page, now):
    """The user is asking for a change to the page Pointy just made (not for a new one, or something else)."""
    acting = (reply.get("act") or {}).get("action") in prompts.ACTIONS
    # about that page: the question or the answer names something in it ("the earth", "the stars", "the scene"),
    # so "fix this bug in my code" right after making a page isn't taken for a change to the page
    named = {w for w in re.findall(r"[a-z]+", (page.get("title") or "").lower()) if len(w) > 2} | PAGE_WORDS
    said = set(re.findall(r"[a-z]+", f"{question} {reply.get('say') or ''}".lower()))
    return (bool(page.get("html")) and now - page.get("at", -1e9) < PAGE_FRESH_FOR and not acting
            and not any(reply.get(k) for k in ("search", "task", "watch", "remind", "sketch"))
            and bool(CHANGE_WORDS.search(question)) and not NEW_THING.search(question) and bool(named & said))


MAKE_ASK = re.compile(r"\b(make|build|create|generate)\b", re.I)
LIVE_THING = re.compile(r"\b(3d|three ?d|solar system|planets?|animat\w*|simulat\w*|spinning|rotating|orbit\w*|game|"
                        r"spaceship|rocket|galaxy|timer|stopwatch|calculator|converter|checklist|tool|scene|model)\b", re.I)
MOVING = re.compile(r"\b(3d|three ?d|animat\w*|simulat\w*|spinning|rotating|moving|game)\b", re.I)


def wants_make(question, reply):
    """Asked to make something live ("make a 3D solar system") but the reply makes nothing: it was cut off, or
    the small model talked itself out of it ("I can't create 3D scenes") after an earlier failed try."""
    busy = any(reply.get(k) for k in ("make", "search", "task")) or \
        (reply.get("act") or {}).get("action") in prompts.ACTIONS
    drew = (reply.get("sketch") or {}).get("kind", "none") != "none" and not MOVING.search(question)
    return not busy and not drew and bool(MAKE_ASK.search(question)) and bool(LIVE_THING.search(question))


def wants_action(question, reply):
    """The user asked Pointy to do something, and the reply does nothing (it only pointed or talked)."""
    busy = any(reply.get(k) for k in ("make", "search", "task", "watch", "remind", "sketch", "draw"))
    return ((reply.get("act") or {}).get("action") not in prompts.ACTIONS and not busy
            and bool(DO_WORDS.search(question)) and not HOW_WORDS.search(question))


def only_what_was_asked(reply, question, may_act=True):
    """Drop a watch, background task, reminder, action, memory or clipboard text the question didn't ask for.
    Doing something now ("act") rules out a watch, a task and a web lookup; a reminder rules out a watch.
    may_act=False (quick actions on selected text): the words are Pointy's own canned ones and the text is someone
    else's, so nothing in it may make Pointy act."""
    if (reply.get("act") or {}).get("action") in prompts.ACTIONS and not (may_act and ACT_WORDS.search(question)):
        reply["act"] = parse_act(None)
        if may_act:  # its line was about doing it ("Opening it now"), which isn't happening
            reply["say"] = NOT_ACTING
    if (reply.get("remember") or reply.get("forget")) and not MEMORY_WORDS.search(question):
        reply["remember"], reply["forget"] = [], []
    acting = (reply.get("act") or {}).get("action") in prompts.ACTIONS
    if reply.get("remind") and not REMIND_WORDS.search(question):
        reply["remind"] = None
    if reply.get("cancel_reminders") and not REMIND_WORDS.search(question):
        reply["cancel_reminders"] = []
    if reply.get("clipboard") and not CLIP_WORDS.search(question):
        reply["clipboard"] = ""
    if reply.get("translate") and not TRANSLATE_WORDS.search(question):
        reply["translate"] = []
    if reply.get("watch") and (acting or reply.get("remind") or not WATCH_WORDS.search(question)):
        reply["watch"] = ""
    if reply.get("task") and (acting or not TASK_WORDS.search(question)):
        reply["task"] = ""
    if reply.get("make") and (acting or not MAKE_WORDS.search(question)):
        reply["make"] = ""
    if reply.get("confetti") and not CONFETTI_WORDS.search(question):
        reply["confetti"] = False
    if acting:  # "google best laptops" opens the search for them; Pointy doesn't also look it up itself first
        reply["search"] = ""
    return reply


def html_page(raw):
    """The HTML page in a model's reply (bare, or inside ```html fences), or None."""
    m = re.search(r"<!doctype html.*</html>|<html.*</html>", raw or "", re.I | re.S)
    if not m:
        return None
    return m.group(0)[:300_000]


def parse_draw(items):
    """Freehand shapes, cleaned up. Areas are put in order; lines and arrows keep their direction."""
    shapes = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or item.get("shape") not in prompts.SHAPES:
            continue
        v = item.get("bbox_2d")
        if not (isinstance(v, list) and len(v) == 4 and all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in v)):
            continue
        pts = [min(max(float(n), 0.0), 1000.0) for n in v]
        if item["shape"] in ("line", "arrow"):
            box = tuple(pts) if (pts[0], pts[1]) != (pts[2], pts[3]) else None
        else:
            box = _box(pts)
        if box:
            shapes.append({"shape": item["shape"], "box": box, "text": clean(item.get("text"), 60),
                           "say": clean(item.get("say"), 200)})
    return shapes[:prompts.MAX_SHAPES]


def parse_act(a, allowed=prompts.ACTIONS):
    """One action from the model, cleaned up. Unknown actions become "none"."""
    a = a if isinstance(a, dict) else {}
    action = a.get("action") if a.get("action") in allowed else "none"
    return {"action": action, "box": _box(a.get("bbox_2d")), "text": clean(a.get("text"), 500),
            "label": clean(a.get("label"), 40), "say": clean(a.get("say"), 200)}


def describe(act):
    what = {"open": "Open", "play": "Play", "click": "Click", "double_click": "Double-click", "right_click": "Right-click", "type": "Type",
            "key": "Press", "scroll_down": "Scroll down", "scroll_up": "Scroll up"}.get(act["action"], act["action"])
    if act["action"] == "type":
        return f"{what} \"{act['text']}\"" + (f" into {act['label']}" if act["label"] else "")
    if act["action"] == "message":
        return f"Message {act['label']}: \"{act['text']}\""
    if act["action"] == "setting":
        return settings.describe(act["text"])
    if act["action"] == "window":
        return desk.describe(act["text"])
    if act["action"] == "paste":
        return f"Paste \"{act['text'][:60]}\""
    if act["action"] == "file":
        kind, _, what = act["text"].partition(" ")
        return f"{'Show' if kind == 'show' else 'Open'} {what}"
    if act["action"] in ("key", "open", "play"):
        return f"{what} {act['text']}"
    return f"{what} {act['label']}".strip()


def to_rect(box, geom):
    """0-1000 model box -> desktop-pixel rect on the captured monitor."""
    left, top, w, h = geom
    x1, y1, x2, y2 = box
    return (left + x1 / 1000 * w, top + y1 / 1000 * h, left + x2 / 1000 * w, top + y2 / 1000 * h)


def spoken_parts(details):
    """The written answer as lines to read aloud, one per paragraph, heading or list item: the same blocks, in the
    same order, as the answer card shows (ui/rich.js), so the card can highlight the one being read."""
    parts = []
    for line in details.split("\n"):
        line = re.sub(r"^(#{1,4}|[-*\u2022]|\d+[.)])\s+", "", line.strip())
        if line:
            parts.append(line.replace("**", "").replace("`", ""))
    return parts


def answer_text(reply):
    """The whole answer as plain text, for the chat log and the conversation history."""
    lines = [reply["say"]] if reply["say"] else []
    sk = reply.get("sketch")
    if sk and sk["kind"] in prompts.NODE_KINDS:
        lines += [f"- {n['label']}: {n['say']}" if n["say"] else f"- {n['label']}" for n in sk["nodes"]]
    elif sk:
        lines += [f"- {b['label']}: {b['value']:g}" for b in sk["bars"]]
    if reply.get("details"):
        lines += ["", reply["details"], ""]
    many = len(reply["steps"]) > 1
    lines += [f"{i}. {st['say']}" if many else st["say"] for i, st in enumerate(reply["steps"], 1) if st["say"]]
    return "\n".join(lines)
BROKEN = "That answer came back broken. Please ask again."
SAY_DONE = re.compile(r'"say"\s*:\s*"((?:[^"\\]|\\.)*)"')


def same_line(a, b):
    a, b = (a or "").lower().rstrip(".! "), (b or "").lower().rstrip(".! ")
    return bool(a and b) and (a.startswith(b) or b.startswith(a))
