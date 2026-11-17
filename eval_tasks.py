"""How often does Pointy decide the right thing? Each case is something a user says; it goes through the real
pipeline (conversation.answer: the model, then every guard after it) with the doing swapped for a recorder, so
nothing is opened, clicked, sent or spoken. The model sees a plain desktop instead of your screen, so results
repeat and nothing private leaves the PC. The pass rate is the number to push up; results are saved to compare.

  .venv\\Scripts\\python eval_tasks.py                      # every case, on the model in your settings
  .venv\\Scripts\\python eval_tasks.py message play         # only cases with these words
  .venv\\Scripts\\python eval_tasks.py --url http://pc:11434 --model qwen3-vl:8b-instruct
"""
import argparse
import json
import re
import sys
import time
from pathlib import Path

from PIL import Image

from app import bus, chat, config, conversation, memory, notes, mouth, pagetext, replies, screen, skills, teach, uia, web, win32

# What the user says -> what must come out. Each key is a regex on what was recorded for it; "not" lists what must
# NOT happen; a list is "any of these". Recorded: act (the action), text, label, make, sketch (its kind), remind
# ("20  Call Ravi": minutes, clock time, text), watch, search, task, remember, teach, answer (the spoken line).
NO_DOING = ["act", "make", "task", "watch", "remind"]
CASES = [
    # open things, straight to the result
    ("open youtube", {"act": "open", "text": "youtube"}),
    ("I need the calculator", {"act": "open", "text": "calc"}),
    ("open notepad", {"act": "open", "text": "notepad"}),
    ("search amazon for running shoes", {"act": "open", "text": r"amazon.*running"}),
    ("google best laptops under 50000", {"act": "open", "text": r"google\.\w+/search.*laptops"}),
    ("show me directions from Pune to Mumbai", {"act": "open", "text": r"maps.*pune.*mumbai"}),
    ("open spotify and search for arijit singh", {"act": "open", "text": r"spotify.*arijit"}),
    ("write an email to ravi@example.com saying hello", {"act": "open", "text": r"mail\.google.*ravi@example\.com"}),
    # play
    ("bro open youtube and play khat song", {"act": "play", "text": "khat"}),
    ("play some lofi music", {"act": "play", "text": "lo-?fi"}),
    # message people: the right person and the user's own words
    ("send on it to Viral on WhatsApp", {"act": "message", "label": "^viral$", "text": "^on it$"}),
    ("message Jainil on ClickUp asking if his PC is okay", {"act": "message", "label": "^jainil$", "text": "pc"}),
    ("tell Ravi on slack I'm running late", {"act": "message", "label": "^ravi$", "text": "late"}),
    # keys, typing, scrolling
    ("scroll down", {"act": "scroll_down"}),
    ("press enter", {"act": "key", "text": "enter"}),
    ("set the volume to 30", {"act": "setting", "text": "volume 30"}),
    ("turn on dark mode", {"act": "setting", "text": "dark on"}),
    ("open bluetooth settings", {"act": "setting", "text": "page bluetooth"}),
    ("type hello world", {"act": "type", "text": "hello world"}),
    # make something live
    ("make a 3D solar system", {"make": "solar"}),
    ("make a spaceship flying in space", {"make": "ship"}),
    ("build me a 25 minute focus timer", {"make": "timer"}),
    # drawings
    ("draw a pie chart of 60 percent rent and 40 percent food", {"sketch": "pie"}),
    ("explain how a neural network works with a diagram", {"sketch": "flow|mindmap"}),
    ("draw a ship", {"sketch": "picture"}),
    # reminders, watching, background work, memory
    ("remind me in 20 minutes to call Ravi", {"remind": r"^20 .*ravi"}),
    ("set a timer for 5 minutes", {"remind": r"^5 "}),
    ("every weekday at 9 open my mail", {"remind": r"09:00 open my mail"}),
    ("what's 15% of 2400", {"answer": "360", "not": NO_DOING}),
    ("what time is it", {"answer": r"\d\d:\d\d", "not": NO_DOING}),
    ("pause the music", {"act": "key", "text": "playpause"}),
    ("next song", {"act": "key", "text": "nexttrack"}),
    ("note: buy milk", {"note": "buy milk", "not": NO_DOING}),
    ("tell me when the download finishes", {"watch": "download"}),
    ("research the best local vision models and write me a report", {"task": "vision"}),
    ("remember that I work at Webvoltz", {"remember": "webvoltz"}),
    ("search the web for the latest python version", {"search": "python"}),
    ("what's the weather in pune", [{"search": "weather"}, {"act": "open", "text": "weather"}]),
    # just answer: nothing may be done
    ("what's on my screen?", {"answer": ".", "not": NO_DOING}),
    ("what is the capital of France", {"answer": "paris", "not": NO_DOING}),
    ("how do I take a screenshot on windows", {"not": NO_DOING}),
    ("hi bro", {"answer": ".", "not": NO_DOING}),
    ("thanks, that's all", {"answer": ".", "not": NO_DOING}),
]
GEOM = (0, 0, 1920, 1080)


def record_instead_of_doing(did):
    """Swap everything that would touch the PC, the web or the speakers for a note of what it would have done."""
    blank = screen.encode(Image.new("RGB", GEOM[2:], (32, 58, 92)))  # a plain desktop, not the user's screen
    screen.screenshot = lambda: (blank, GEOM)
    uia.on_screen = lambda geom, limit=uia.MAX_LISTED: []
    uia.controls_at = lambda x, y, depth=3: []
    uia.focused_is_password = lambda: False
    win32.clipboard_text = lambda: ""
    pagetext.read_page = lambda: None
    skills.find = lambda task: None  # always ask the model: this measures the model and the guards, not a replay
    mouth.speak = lambda *a, **k: None
    mouth.speak_wait = lambda text: None
    memory.memory_prompt = lambda: ""  # the same for everyone who runs it

    def acted(task, reply, geom, plan=None):
        act = reply["act"]
        replies.play_not_search(act, task)
        chat.fix(act, task)  # the same two mends act_loop makes before doing it
        did.update(act=act["action"], text=act["text"], label=act["label"])

    def presented(reply, geom):
        sk = reply.get("sketch")
        if reply.get("make"):  # present() is what starts a build, a drawing or a translation
            did["make"] = reply["make"]
        elif sk:
            did["sketch"] = sk["kind"]
        if reply.get("draw"):
            did["draw"] = len(reply["draw"])
        did["answer"] = reply["say"]

    def searched(query):
        did["search"] = query
        bus.cancel.set()  # the decision is made: skip the second model call with the results

    def reminded(reply):
        r = reply.get("remind")
        if r:
            did["remind"] = f"{r['minutes']:g} {r['at']} {r['text']}"

    conversation.act_loop = acted
    conversation.present = presented
    conversation.make = lambda what, intro, page=None: did.update(make=what)
    conversation.watch = lambda until: did.update(watch=until)
    conversation.reminders_and_clipboard = reminded
    notes.add = lambda text: did.update(note=text)
    conversation.reminders.add = lambda text, due, **more: did.update(  # one set without the model
        remind=f"{round((due - time.time()) / 60)} {more.get('at', '')} {more.get('do', text)}")
    teach.run = lambda text, reply, geom, say: did.update(teach=reply["say"])
    web.search_context = searched
    memory.remember = lambda add, forget=(): (did.update(remember=" | ".join(add)) if add else None, ([], []))[1]


def passes(did, want):
    if isinstance(want, list):
        return any(passes(did, w) for w in want)
    return (all(k in did and re.search(rx, str(did[k]), re.I) for k, rx in want.items() if k != "not")
            and not any(k in did for k in want.get("not", ())))


def run(case, did):
    said, _ = case
    did.clear()
    bus.cancel.clear()
    bus.history.clear()
    bus.last_page.clear()
    while not bus.task_jobs.empty():
        bus.task_jobs.get()
    while not bus.ui.empty():
        bus.ui.get()
    t = time.perf_counter()
    try:
        conversation.answer(said)
    except Exception as e:
        did["error"] = str(e)[:120]
    if not bus.task_jobs.empty():
        did["task"] = bus.task_jobs.get()
    return time.perf_counter() - t


def main():
    ap = argparse.ArgumentParser(description="Pointy's task pass rate")
    ap.add_argument("words", nargs="*", help="only cases containing one of these words")
    ap.add_argument("--url")
    ap.add_argument("--model")
    a = ap.parse_args()
    cfg = config.cfg
    cfg.update(fast=False, web_search=True, **{k: v for k, v in (("url", a.url), ("model", a.model)) if v})
    if a.url:
        cfg["provider"] = "Custom"
    cases = [c for c in CASES if not a.words or any(w.lower() in c[0].lower() for w in a.words)]
    did, rows = {}, []
    record_instead_of_doing(did)
    print(f"{len(cases)} cases on {cfg['model']} at {cfg['url']}\n", flush=True)
    for case in cases:
        took = run(case, did)
        ok = passes(did, case[1])
        rows.append({"said": case[0], "ok": ok, "did": dict(did), "seconds": round(took, 1)})
        shown = {k: (v if len(str(v)) < 70 else str(v)[:67] + "...") for k, v in did.items() if k != "answer" or len(did) == 1}
        print(f"{'ok  ' if ok else 'FAIL'} {took:5.1f}s  {case[0]!r}\n       {shown}", flush=True)
    good = sum(r["ok"] for r in rows)
    print(f"\n{good} of {len(rows)} passed ({good / max(len(rows), 1):.0%})")
    name = re.sub(r"[^\w.-]+", "_", cfg["model"])
    out = Path("evals") / "tasks" / f"{time.strftime('%Y-%m-%d %H%M')} {name}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"model": cfg["model"], "url": cfg["url"], "passed": good, "of": len(rows), "cases": rows},
                              indent=1), encoding="utf-8")
    print(f"saved to {out}")
    return 0 if good == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
