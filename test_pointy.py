"""Checks for Pointy's logic. No real model, microphone or screen needed.
Run: .venv\\Scripts\\python test_pointy.py"""
import json, queue, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import numpy as np
from pynput import keyboard

from app import brain, bus, config, conversation, ears, hands, hotkeys, llm, marks, memory, mouth, pagetext, prompts, replies, screen, sketches, style, tasks, teach, uia, web, win32

GEOM = (-1920, 0, 1920, 1080)  # primary monitor sits to the right of another one
screen.screenshot = lambda: ("ZmFrZQ==", GEOM)  # never touch the real screen
mouth.speak = lambda *a, **k: None
mouth.speak_wait = lambda text: None
uia.controls_at = lambda x, y: []  # never read the real screen's controls
uia.on_screen = lambda geom, limit=uia.MAX_LISTED: []  # nor its list of controls
from app import skills
skills.FILE = Path(tempfile.mkdtemp()) / "skills.json"  # never touch the real skills
skills.FIND_EVERY = 0
screen.mouse_monitor = lambda: GEOM
brain.verify = lambda task, done: (True, "")  # after a task, the screen shows it's done (unless a test says not)
from app import direct
DIRECT = direct.act
direct.act = lambda question: None  # tests of the model's path; the plain-command shortcut has its own test
REPLY = direct.reply
direct.reply = lambda question: None
from app import history
history.FILE = Path(tempfile.mkdtemp()) / "history.jsonl"  # never touch the real chat log
config.cfg.update(fast=False, setup_done=True, speech=True)
ANSWER = ('Sure! ```json\n{"say": "Here is how to save.", "steps": [{"say": "Click Save.", "mark": "circle", '
          '"label": "Save", "bbox_2d": [450, 950, 550, 1000]}]}\n```')


class Fake(BaseHTTPRequestHandler):
    bodies = []
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Fake.bodies.append(body)
        if any(k in body for k in llm.OPTIONAL_PARAMS):  # a strict server
            self.send_response(400); self.end_headers(); self.wfile.write(b"unsupported parameter"); return
        out = json.dumps({"choices": [{"message": {"content":
            ANSWER}}]})
        self.send_response(200); self.end_headers(); self.wfile.write(out.encode())
    def log_message(self, *a): pass

srv = HTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=srv.serve_forever, daemon=True).start()
config.cfg["url"] = f"http://127.0.0.1:{srv.server_port}/v1"


def drain():
    out = []
    while True:
        try:
            out.append(bus.ui.get(timeout=0.05))
        except queue.Empty:
            return out


def test_parse_reply():
    p = replies.parse_reply
    plain = p("no json here")
    assert plain["say"] == "no json here" and plain["details"] == "" and plain["steps"] == []
    assert plain["act"]["action"] == "none"
    assert p("")["say"]  # always something to say
    long_prose = "word " * 200  # a model that ignored JSON and wrote an essay: keep it all as details
    assert p(long_prose)["details"] == long_prose.strip()
    explained = p(json.dumps({"say": "It is an intro to LLMs.", "details": "- Point one\n- Point two", "steps": []}))
    assert explained["details"].startswith("- Point one") and explained["say"] == "It is an intro to LLMs."
    assert p('{"say": "hi", "details": 42, "steps": []}')["details"] == ""
    r = p(ANSWER)
    assert r["say"] == "Here is how to save." and r["steps"][0]["mark"] == "circle"
    assert r["steps"][0]["box"] == (450.0, 950.0, 550.0, 1000.0)
    # bad boxes become "none"; unknown marks become "point"; bools aren't coordinates
    bad = p('{"say": "hi", "steps": [{"say": "a", "mark": "circle", "bbox_2d": [true, 1, 2, 3]},'
            ' {"say": "b", "mark": "sparkle", "bbox_2d": [10, 10, 50, 50]},'
            ' {"say": "c", "mark": "box", "bbox_2d": [900, 900, 100, 100]}]}')
    assert [st["mark"] for st in bad["steps"]] == ["none", "point", "box"]
    assert bad["steps"][2]["box"] == (100.0, 100.0, 900.0, 900.0)  # corners put in order
    many = p(json.dumps({"say": "x", "steps": [{"say": str(i), "mark": "none", "label": "", "bbox_2d": []}
                                              for i in range(9)]}))
    assert len(many["steps"]) == prompts.MAX_STEPS
    legacy = p('{"say": "hi", "point_x": 500, "point_y": 500, "label": "Start"}')  # old format still works
    assert legacy["steps"][0]["mark"] == "point" and legacy["steps"][0]["label"] == "Start"

def test_answer_text():
    r = {"say": "Do this.", "steps": [{"say": "Open File."}, {"say": "Click Save."}]}
    assert replies.answer_text(r) == "Do this.\n1. Open File.\n2. Click Save."
    r = {"say": "Summary.", "details": "- A\n- B", "steps": []}
    assert replies.answer_text(r) == "Summary.\n\n- A\n- B\n"

def test_validate_config():
    v = config.validate
    assert v("garbage") == config.DEFAULTS
    c = v({"provider": "Nope", "hotkey": "Caps", "rate": "fast", "whisper": "huge", "buddy": "yes", "url": ""})
    assert c["provider"] == "Custom" and c["hotkey"] == "Ctrl + Shift" and c["rate"] == 0
    assert c["whisper"] == "small.en" and c["buddy"] is True and c["url"] == config.DEFAULTS["url"]
    assert v({"rate": 99})["rate"] == 5 and v({"rate": True})["rate"] == 0

def test_config_roundtrip_is_atomic():
    old = config.CONFIG, config.HOME
    with tempfile.TemporaryDirectory() as d:
        config.HOME, config.CONFIG = Path(d), Path(d) / "config.json"
        config.save_config()
        assert config.load_config()["model"] == config.cfg["model"]
        assert not (Path(d) / "config.tmp").exists()
        config.CONFIG.write_text("{broken")
        assert config.load_config() == config.DEFAULTS
    config.CONFIG, config.HOME = old

def test_monitor_and_target():
    mons = [{}, {"left": -1920, "top": 0}, {"left": 0, "top": 0, "is_primary": True}]
    assert screen.primary_monitor(mons) is mons[2]
    mons = [{}, {"left": -1920, "top": 0, "width": 1920, "height": 1080},
            {"left": 0, "top": 0, "width": 2560, "height": 1440, "is_primary": True}]
    assert screen.monitor_at(mons, -500, 300) is mons[1] and screen.monitor_at(mons, 100, 100) is mons[2]
    assert screen.monitor_at(mons, 9999, 9999) is mons[2]  # off every screen: the primary one
    assert replies.to_rect((500, 0, 1000, 1000), GEOM) == (-960.0, 0.0, 0.0, 1080.0)

def test_ask_retries_without_optional_params():
    Fake.bodies.clear()
    reply, geom = brain.ask("how do I save?", [])
    assert reply["steps"][0]["label"] == "Save" and geom == GEOM
    assert len(Fake.bodies) == 2 and not any(k in Fake.bodies[1] for k in llm.OPTIONAL_PARAMS)
    assert Fake.bodies[1]["messages"][-1]["content"][0]["type"] == "image_url"

def test_unreachable_server_message():
    try:
        llm.chat({"model": "x", "messages": []}, {"url": "http://127.0.0.1:9/v1", "key": ""})
    except RuntimeError as e:
        assert "Can't reach" in str(e)
    else:
        raise AssertionError("expected an error")

def test_questions_run_one_at_a_time():
    real_ask, live, peak = brain.ask, [0], [0]
    def slow_ask(text, past, region=None, on_say=None, **kw):
        live[0] += 1; peak[0] = max(peak[0], live[0]); time.sleep(0.3); live[0] -= 1
        return {"say": f"answer to {text}", "steps": []}, GEOM
    brain.ask = slow_ask
    bus.history.clear(); drain()
    bus.jobs.put(("text", "one")); bus.jobs.put(("text", "two"))
    deadline, replies = time.time() + 5, []
    while len(replies) < 2 and time.time() < deadline:
        replies += [d for k, d in drain() if k == "answer"]
    brain.ask = real_ask
    assert peak[0] == 1, f"{peak[0]} questions ran at once"
    assert len(replies) == 2, f"only {len(replies)} of 2 answers were delivered"
    assert [m["content"] for m in bus.history] == ["one", "answer to one", "two", "answer to two"]

def test_escape_cancels_a_thinking_question():
    real_ask = brain.ask
    brain.ask = lambda text, past, region=None, on_say=None, **kw: (time.sleep(1.5), ({"say": "late", "steps": []}, GEOM))[1]
    bus.history.clear(); drain()
    bus.jobs.put(("text", "slow one"))
    time.sleep(0.3)
    bus.cancel.set()
    events = drain() + [e for _ in range(20) for e in drain()]
    brain.ask = real_ask
    assert not any(k in ("reply", "answer") for k, _ in events), "a cancelled question still answered"
    assert ("state", "idle") in events and bus.history == []

def test_bad_hotkey_does_not_kill_the_listener():
    old = config.cfg["hotkey"]
    config.cfg["hotkey"] = "not a key"
    hotkeys.on_press(keyboard.Key.ctrl_r, False)  # KeyError inside is logged, not raised
    config.cfg["hotkey"] = old

class _LiveStream:  # stands in for an open microphone
    active = True

def _keys(*events):
    K = keyboard.Key
    for kind, key in events:
        (hotkeys.on_press if kind == "down" else hotkeys.on_release)(getattr(K, key) if len(key) > 1 else
                                                                   keyboard.KeyCode.from_char(key), False)

def _with_combo(fn):
    old_hotkey, old_stream = config.cfg["hotkey"], ears.mic.stream
    old_dictate = config.cfg["dictate_hotkey"]
    config.cfg["hotkey"], ears.mic.stream = "Ctrl + Shift", _LiveStream()
    config.cfg["dictate_hotkey"] = "Ctrl + Alt"
    hotkeys.held.clear(); drain()
    while not bus.jobs.empty():
        bus.jobs.get_nowait()
    try:
        fn()
    finally:
        config.cfg["hotkey"], ears.mic.stream = old_hotkey, old_stream
        config.cfg["dictate_hotkey"] = old_dictate
        hotkeys.held.clear(); ears.mic.recording.clear()

def test_ctrl_shift_hold_records_and_release_sends():
    def run():
        _keys(("down", "ctrl_l"))
        assert not ears.mic.recording.is_set()  # Ctrl alone does nothing
        _keys(("down", "shift"))
        assert ears.mic.recording.is_set() and ("state", "listening") in drain()
        ears.mic.chunks.append(np.zeros((1600, 1), "float32"))  # pretend we heard something
        ears.mic.started -= 1  # held for over a second
        _keys(("up", "shift"))
        assert not ears.mic.recording.is_set()
        kind, job = bus.jobs.get(timeout=1)
        assert kind == "voice" and len(job["audio"]) == 1 and job["region"] is None
        _keys(("up", "ctrl_l"))
    _with_combo(run)

def test_ctrl_shift_plus_another_key_is_a_shortcut_not_a_question():
    def run():
        _keys(("down", "ctrl_l"), ("down", "shift"), ("down", "t"))  # e.g. Ctrl+Shift+T in a browser
        assert not ears.mic.recording.is_set()
        _keys(("up", "t"), ("up", "shift"), ("up", "ctrl_l"))
        assert bus.jobs.empty()
    _with_combo(run)

def test_quick_tap_is_ignored():
    def run():
        _keys(("down", "ctrl_r"), ("down", "shift_r"))
        ears.mic.chunks.append(np.zeros((160, 1), "float32"))
        _keys(("up", "shift_r"), ("up", "ctrl_r"))
        assert bus.jobs.empty() and ("state", "idle") in drain()
    _with_combo(run)

def test_ctrl_alt_dictates_instead_of_asking():
    def run():
        _keys(("down", "ctrl_l"), ("down", "alt_l"))
        assert ears.mic.recording.is_set() and ears.mic.mode == "dictate"
        assert ("state", "dictating") in drain()
        ears.mic.chunks.append(np.zeros((1600, 1), "float32"))
        ears.mic.started -= 1
        _keys(("up", "alt_l"), ("up", "ctrl_l"))
        kind, _ = bus.jobs.get(timeout=1)
        assert kind == "dictate"
    _with_combo(run)

def test_keys_pointy_sends_itself_are_ignored():
    def run():
        K = keyboard.Key
        hotkeys.on_press(K.ctrl_l, True)   # injected: our own Ctrl+V while pasting dictation
        hotkeys.on_press(K.shift, True)
        assert not hotkeys.held and not ears.mic.recording.is_set()
    _with_combo(run)

def test_parse_act_and_keys():
    a = replies.parse_act({"action": "click", "bbox_2d": [10, 20, 30, 40], "label": "Save", "text": ""})
    assert a["action"] == "click" and a["box"] == (10.0, 20.0, 30.0, 40.0) and replies.describe(a) == "Click Save"
    assert replies.parse_act({"action": "format_disk"})["action"] == "none"  # only known actions
    assert replies.parse_act(None)["action"] == "none"
    t = replies.parse_act({"action": "type", "text": "hello", "label": "Search"})
    assert replies.describe(t) == 'Type "hello" into Search'
    K = keyboard.Key
    assert hands.parse_keys("ctrl+s") == [K.ctrl, keyboard.KeyCode.from_char("s")]
    assert hands.parse_keys("Enter") == [K.enter] and hands.parse_keys("ctrl+banana") is None

def test_act_loop_does_actions_until_done():
    did, nexts = [], iter([({"action": "type", "box": (0, 0, 10, 10), "text": "dark", "label": "Search", "say": ""}, GEOM),
                           ({"action": "done", "box": None, "text": "", "label": "", "say": "Dark mode is on."}, GEOM)])
    real = hands.perform, brain.ask_next, conversation.wait_for_go
    hands.perform = lambda act, rect: did.append((act["action"], rect))
    brain.ask_next = lambda task, done: next(nexts)
    conversation.wait_for_go = lambda at, confirm=True: True
    try:
        first = replies.parse_reply(json.dumps({"say": "Sure.", "details": "", "steps": [],
                                               "act": {"action": "click", "bbox_2d": [0, 0, 500, 500], "text": "", "label": "Settings"}}))
        drain(); bus.cancel.clear(); bus.history.clear()
        conversation.act_loop("turn on dark mode", first, GEOM)
    finally:
        hands.perform, brain.ask_next, conversation.wait_for_go = real
    assert [a for a, _ in did] == ["click", "type"]
    assert did[0][1] == (-1920.0, 0.0, -960.0, 540.0)  # model box -> desktop pixels on the right monitor
    events = drain()
    assert [k for k, _ in events if k == "act_preview"] == ["act_preview", "act_preview"]
    summary = [d for k, d in events if k == "act_end"][0][0]
    assert summary.startswith("Dark mode is on.") and "2 actions" in summary

def test_act_loop_checks_the_screen_before_saying_done():
    act = lambda action, **k: ({"action": action, "box": (0, 0, 10, 10) if action == "click" else None,  # noqa: E731
                                "text": "", "label": k.get("label", ""), "say": k.get("say", "")}, GEOM)
    first = replies.parse_reply(json.dumps({"say": "Sure.", "details": "", "steps": [],
                                           "act": {"action": "click", "bbox_2d": [0, 0, 500, 500], "text": "", "label": "Dark mode"}}))
    def run(nexts, checks):
        seen, nexts, checks = [], iter(nexts), iter(checks)
        real = hands.perform, brain.ask_next, brain.verify, conversation.wait_for_go
        hands.perform = lambda a, rect: None
        brain.ask_next = lambda task, done: (seen.append(list(done)), next(nexts))[1]
        brain.verify = lambda task, done: next(checks)
        conversation.wait_for_go = lambda at, confirm=True: True
        try:
            drain(); bus.cancel.clear(); bus.history.clear()
            conversation.act_loop("turn on dark mode", first, GEOM)
        finally:
            hands.perform, brain.ask_next, brain.verify, conversation.wait_for_go = real
        return seen, [d for k, d in drain() if k == "act_end"][0][0]
    # the click changed nothing on screen: the model is told, so it doesn't take it as done
    seen, _ = run([act("done", say="Dark mode is on.")], [(True, "")])
    assert seen[0] == ["Click Dark mode (the screen looked the same afterwards)"]
    # it said done, but the screen shows it isn't: it carries on, knowing what's missing, then checks again
    seen, summary = run([act("done", say="Dark mode is on."), act("click", label="Save"), act("done", say="Saved.")],
                        [(False, "The switch is still off."), (True, "The switch is on.")])
    assert seen[1][-1] == "Checked the screen: not finished yet. The switch is still off."
    assert summary.startswith("Saved.") and "2 actions" in summary  # the check isn't counted as an action
    # still not done after the second look: it says so, instead of "Done"
    _, summary = run([act("done"), act("done")], [(False, "Nothing changed."), (False, "The switch is still off.")])
    assert summary.startswith("I don't think that worked. The switch is still off.")

def test_a_saved_skill_that_no_longer_works_is_forgotten_and_redone():
    skills.save("turn on dark mode", [{"action": "key", "text": "ctrl+d"}])
    real = hands.perform, brain.ask_next, brain.verify, conversation.wait_for_go
    nexts = iter([({"action": "done", "box": None, "text": "", "label": "", "say": "Done."}, GEOM)] * 2)
    asked = []
    hands.perform = lambda a, rect: None
    brain.ask_next = lambda task, done: (asked.append(list(done)), next(nexts))[1]
    brain.verify = lambda task, done: (False, "The switch is still off.")
    conversation.wait_for_go = lambda at, confirm=True: True
    try:
        drain(); bus.cancel.clear()
        conversation.answer("turn on dark mode")
    finally:
        hands.perform, brain.ask_next, brain.verify, conversation.wait_for_go = real
        skills.FILE.unlink(missing_ok=True)
    assert asked and asked[0][-1].startswith("Checked the screen: not finished yet")  # the model took over
    assert skills.find("turn on dark mode") is None  # and the broken skill is gone

def test_asked_to_do_it_but_the_model_only_pointed_asks_for_the_action():
    pointed = lambda: {"say": "I'll open YouTube and play Khat.", "steps": [  # noqa: E731
        {"say": "", "mark": "box", "label": "YouTube icon", "box": (0, 0, 10, 10)}], "act": replies.parse_act(None)}
    assert replies.wants_action("can you open youtube and play khat", pointed())
    assert replies.wants_action("click on the first music so I can listen", pointed())
    assert replies.wants_action("send on it to viral", pointed())
    for q in ("where do I click to play it?", "what's on my screen?", "how do I open settings"):
        assert not replies.wants_action(q, pointed())
    asked, started = [], []
    real = brain.ask, brain.ask_next, conversation.act_loop
    brain.ask = lambda text, past, region=None, on_say=None, **kw: (pointed(), GEOM)
    brain.ask_next = lambda task, done: (asked.append(task), ({"action": "open", "box": None, "label": "", "say": "",
                                         "text": "youtube.com/results?search_query=khat"}, GEOM))[1]
    conversation.act_loop = lambda task, reply, geom: started.append(reply["act"]["text"])
    try:
        drain(); bus.cancel.clear()
        conversation.answer("can you open youtube and play khat")
        conversation.answer("click it", may_act=False)  # quick actions: someone else's words never act
    finally:
        brain.ask, brain.ask_next, conversation.act_loop = real
    assert asked == ["can you open youtube and play khat"] and started == ["youtube.com/results?search_query=khat"]

def test_asked_to_make_it_but_the_reply_refused_or_was_cut_off_makes_it_anyway():
    talked = lambda say: {"say": say, "steps": [], "act": replies.parse_act(None), "sketch": None}  # noqa: E731
    assert replies.wants_make("make a 3D solar system", talked("I can't create 3D scenes."))
    assert replies.wants_make("draw, make a solar system", talked("Here's a 3D solar system."))
    assert not replies.wants_make("make a 3D solar system", {**talked("ok"), "make": "A 3D solar system"})
    assert not replies.wants_make("make this email shorter", talked("Sure."))
    assert not replies.wants_make("make a solar system", {**talked("ok"), "sketch": {"kind": "picture"}})
    made = []
    real = brain.ask, conversation.make
    brain.ask = lambda text, past, region=None, on_say=None, **kw: (talked("I can't make 3D scenes here."), GEOM)
    conversation.make = lambda what, intro, page=None: made.append((what, intro))
    try:
        drain(); bus.cancel.clear()
        conversation.answer("make a 3D solar system")
    finally:
        brain.ask, conversation.make = real
    assert made == [("make a 3D solar system", "Here it comes.")]

def test_message_finds_the_person_types_it_and_sends_only_on_enter():
    from app import chat
    assert chat.app_for("send on it to viral on whatsapp", "Viral") == "whatsapp"
    assert chat.app_for("message Viral hi", "Viral", "ClickUp - Google Chrome") == "clickup"  # the chat app in front
    assert chat.app_for("message Viral hi", "Viral", "Notepad") is None  # anyone's guess: ask
    assert chat.names("Viral", "Viral Deshle, online") and chat.names("viral deshle", "Viral Deshle")
    assert not chat.names("Viral", "Viralkumar") and not chat.names("Ravi", "Viral Deshle")
    screens = [[((0, 0, 300, 40), "field", "Search or start a new chat")],  # WhatsApp has opened
               [((0, 60, 300, 120), "item", "Viral Deshle, last message: ok")],  # the search found him
               [((400, 900, 1500, 940), "field", "Type a message")]]  # his chat is open
    clicks, typed, keys, said = [], [], [], []
    real = (uia.on_screen, chat._click, chat.bring_up, hands.type_text, hands.perform, chat.memory.remember,
            chat.memory.load_memories, chat.time.sleep)
    try:
        uia.on_screen = lambda geom, limit=80: screens[min(len(clicks), 2)]
        chat._click, chat.bring_up = lambda rect: clicks.append(rect), lambda app: None
        hands.type_text = typed.append
        hands.perform = lambda act, rect: keys.append(act["text"])
        chat.memory.remember = lambda facts: said.extend(facts) or (facts, [])
        chat.memory.load_memories = lambda: [{"id": 1, "text": "Viral is on WhatsApp."}]
        chat.time.sleep = lambda s: None
        assert chat.app_for("message Viral hi", "Viral") == "whatsapp"  # remembered from last time
        line, sent = chat.send("whatsapp", "Viral", "on it", confirm=lambda who: True)
        assert sent and line == 'Sent "on it" to Viral Deshle on WhatsApp.'  # his name as WhatsApp shows it
        assert typed == ["Viral", "on it"] and keys == ["enter"] and said == ["Viral Deshle is on WhatsApp."]
        assert [c[1] for c in clicks] == [0, 60, 900]  # search box, Viral, the message box
        clicks.clear(); typed.clear(); keys.clear()
        line, sent = chat.send("whatsapp", "Viral", "on it", confirm=lambda who: False)  # Esc: typed, never sent
        assert not sent and keys == [] and "didn't send" in line
        # heard wrong ("Harsh Rana" came through as "hersh Rana"), and his chat is already in the list: no search
        clicks.clear(); typed.clear(); keys.clear(); asked_for = []
        screens[0] = [((0, 0, 300, 40), "field", "Search or start a new chat"), ((0, 60, 300, 120), "item", "Harsh Rana, online")]
        found, screens[1] = screens[1], screens[2]  # one click (on him), then his chat is open
        line, sent = chat.send("whatsapp", "hersh Rana", "can you call me", confirm=lambda who: asked_for.append(who) or True)
        assert sent and typed == ["can you call me"] and asked_for == ["Harsh Rana"] and "to Harsh Rana on" in line
        assert chat.who_on_screen("her Shana", screens[0]) and not chat.who_on_screen("Ravi", screens[0])
        assert chat.sounds_like("Harsh", "Harsh Rana") == 1.0 and chat.sounds_like("her serraana", "Harsh Rana") < 0.8
        screens[0], screens[1] = [((0, 0, 300, 40), "field", "Search or start a new chat")], found
        clicks.clear()
        screens[1] = [((0, 60, 300, 120), "item", "Ravi Kumar")]  # nobody called Viral
        chat.STEP_WAIT = 0
        try:
            chat.send("whatsapp", "Viral", "on it", confirm=lambda who: True)
            raise AssertionError("sent to the wrong person")
        except RuntimeError as e:
            assert "couldn't find Viral" in str(e)
    finally:
        (uia.on_screen, chat._click, chat.bring_up, hands.type_text, hands.perform, chat.memory.remember,
         chat.memory.load_memories, chat.time.sleep) = real
        chat.STEP_WAIT = 8.0
    assert chat.parse("bro send on it to Viral on WhatsApp") == ("Viral", "on it")
    # as really spoken, with other things said around it
    assert chat.parse("It's not gone. Can you check it, I need to send message to hersh Rana, Can you call me.") == ("hersh Rana", "Can you call me")
    assert chat.parse("Can you send message to her Shana that can you call me?") == ("her Shana", "can you call me?")
    # the model typed it and then missed the tiny Send button, twice: in a chat app, sending is Enter
    click = lambda label: {"action": "click", "label": label, "text": "", "box": (1, 1, 2, 2)}  # noqa: E731
    assert chat.enter_to_send(click("Send button"), "(2) WhatsApp - Google Chrome")["action"] == "key"
    assert chat.enter_to_send(click("Send button"), "Inbox - Gmail - Google Chrome")["action"] == "click"  # Enter is a new line there
    assert chat.enter_to_send(click("Search"), "WhatsApp")["action"] == "click"
    assert chat.parse("hey pointy, ping Ravi on slack: meeting at 5 please") == ("Ravi", "meeting at 5")
    assert chat.parse("message Viral Deshle I am late") == ("Viral Deshle", "I am late")
    assert chat.parse("message viral hi there") == ("viral", "hi there")  # "hi" isn't his surname
    assert chat.parse("send a message to Viral") is None and chat.parse("open youtube") is None
    # what qwen3-vl 8B really gave: the person as "message to Viral" and a made-up text; "open ClickUp" for a message
    assert chat.fix({"action": "message", "label": "message to Viral", "text": "Hi there! How can I assist you today?"},
                    "send on it to Viral on WhatsApp") == {"action": "message", "label": "Viral", "text": "on it"}
    fixed = chat.fix({"action": "open", "label": "ClickUp website", "text": "clickup.com"},
                     "message Jainil on ClickUp asking if his PC is okay")
    assert fixed["action"] == "message" and fixed["label"] == "Jainil"
    kept = chat.fix({"action": "message", "label": "Jainil", "text": "Is your PC okay?"}, "message Jainil asking if his PC is okay")
    assert kept["text"] == "Is your PC okay?"  # the model's wording of what they asked for stays
    assert chat.fix({"action": "open", "label": "", "text": "clickup.com"}, "open clickup")["action"] == "open"
    act = replies.parse_act({"action": "message", "label": "Viral", "text": "hi"})
    assert act["action"] == "message" and replies.describe(act) == 'Message Viral: "hi"'
    assert replies.wants_action("message viral hi", {"act": replies.parse_act(None), "steps": []})

def test_asked_for_a_chart_or_picture_but_got_circles_with_words_draws_the_real_thing():
    # what qwen3-vl 8B really gave for these: no sketch, just circles on screen with "Ship" or "Rent: 60%" written in
    circles = lambda *texts: {"say": "I'll draw it.", "sketch": None, "act": replies.parse_act(None),  # noqa: E731
                              "steps": [{"label": "Pie Chart"}], "draw": [{"shape": "circle", "text": t} for t in texts]}
    kind = lambda r: r["sketch"] and (r["sketch"]["kind"], [(b["label"], b["value"]) for b in r["sketch"]["bars"]])  # noqa: E731
    r = replies.sketch_asked(circles("Pie Chart", "Rent: 60%", "Food: 40%"), "draw a pie chart of 60 percent rent and 40 percent food")
    assert kind(r) == ("pie", [("Rent", 60.0), ("Food", 40.0)]) and r["draw"] == [] and r["steps"] == []
    r = replies.sketch_asked(circles(), "make a bar chart: apples 30, oranges 45 and bananas 12")
    assert kind(r) == ("bars", [("Apples", 30.0), ("Oranges", 45.0), ("Bananas", 12.0)])
    r = replies.sketch_asked(circles("Rent: 60%", "Food: 40%"), "pie chart of my budget")  # numbers only the model had
    assert kind(r) == ("pie", [("Rent", 60.0), ("Food", 40.0)])
    r = replies.sketch_asked(circles("Ship"), "bro draw a ship on my screen")
    assert r["sketch"] == {"kind": "picture", "title": "a ship", "nodes": [], "edges": [], "bars": []} and r["draw"] == []
    for q in ("draw a circle here", "draw a box around the save button", "draw an arrow to the menu",
              "draw a diagram of how tcp works", "what is a pie chart", "draw a pie chart of this table"):
        r = replies.sketch_asked(circles("x"), q)  # marking up the screen, or nothing to build a chart from
        assert r["sketch"] is None and r["draw"], q
    had = {**circles(), "sketch": {"kind": "flow"}}
    assert replies.sketch_asked(had, "draw a ship")["sketch"] == {"kind": "flow"}  # a real sketch is never replaced

def test_show_me_once_learns_a_task_by_watching_and_does_it_again_without_the_model():
    from app import learn
    assert learn.wants("watch me open my mail") == "open my mail"
    assert learn.wants("Hey Pointy, let me show you how to file an expense.") == "file an expense"
    assert learn.wants("watch me") == ""  # no name yet: Pointy asks for one
    for q in ("remember that I work at Webvoltz", "show me how to save", "watch this video", "learn python"):
        assert learn.wants(q) is None, q
    K, C = keyboard.Key, keyboard.KeyCode
    assert learn.key_text(K.enter, set()) == "enter" and learn.key_text(C(vk=83, char="\x13"), {"ctrl"}) == "ctrl+s"
    assert learn.key_text(C(vk=65, char="a"), set()) is None  # a plain letter is typing, not a key press
    # windows: 1 = Chrome (in front at the start), 2 = the taskbar, 3 = Notepad
    procs = {1: "chrome.exe", 2: "explorer.exe", 3: "notepad.exe"}
    under, secret = {"hwnd": 1}, {"on": False}
    real = (win32.window_at, win32.process_name, win32.window_pid, win32.window_title, hands.find_app)
    win32.window_at = lambda x, y: under["hwnd"]
    win32.process_name = lambda hwnd: procs.get(hwnd, "")
    win32.window_pid = lambda hwnd: 1000 + (hwnd or 0)
    win32.window_title = lambda hwnd: "Untitled - Notepad" if hwnd == 3 else "Inbox - Google Chrome"
    hands.find_app = lambda name, apps=None: "id" if name.lower() in ("notepad", "chrome") else None
    try:
        w = learn.Watcher(1)
        ctl = lambda ctype, name: [((0, 0, 9, 9), name, ctype), ((0, 0, 99, 99), "Inbox page", 50033)]  # noqa: E731
        typing = lambda text, front=1: [w.key(C(char=c), set(), front, is_password=lambda: secret["on"]) for c in text]  # noqa: E731
        w.click(5, 5, "click", 1.0, ctl(50000, "Compose"))  # a button
        w.click(5, 5, "click", 2.0, ctl(50004, "To recipients"))  # a field, then typing into it
        typing("ravi@x.con")
        w.key(K.backspace, set(), 1); typing("m")  # a typo fixed: only the result is kept
        w.key(K.tab, set(), 1)
        typing("Hello")  # no field clicked: typed wherever the focus is
        w.key(C(vk=13, char="\r"), {"ctrl"}, 1)  # an unknown combo is skipped
        w.key(K.enter, {"ctrl"}, 1)
        w.click(5, 5, "click", 3.0, [((0, 0, 9, 9), "", 50000)])  # a button with no name: can't be found again
        under["hwnd"] = 2
        w.click(5, 5, "click", 4.0, ctl(50000, "Notepad - pinned"))  # the taskbar: only the app it brings up counts
        typing("notep", front=2)  # typing in Start's search: ignored
        w.moved_to(3)  # Notepad came to the front
        under["hwnd"] = 3
        w.click(5, 5, "click", 5.0, ctl(50004, "Text editor"))
        w.click(5, 5, "click", 5.2, ctl(50004, "Text editor"))  # twice quickly: a double-click
        secret["on"] = True
        w.click(5, 5, "click", 6.0, ctl(50004, "Password"))
        typing("hunter2", front=3)  # never recorded
        w.flush()
        assert w.steps == [
            {"action": "click", "kind": "button", "name": "Compose", "text": ""},
            {"action": "type", "text": "ravi@x.com", "kind": "field", "name": "To recipients"},
            {"action": "key", "text": "tab"},
            {"action": "type", "text": "Hello"},
            {"action": "key", "text": "ctrl+enter"},
            {"action": "open", "text": "notepad"},
            {"action": "double_click", "kind": "field", "name": "Text editor", "text": ""},
            {"action": "click", "kind": "field", "name": "Password", "text": ""}], w.steps
        assert w.skipped == 1 and w.secret and "hunter2" not in json.dumps(w.steps)
    finally:
        win32.window_at, win32.process_name, win32.window_pid, win32.window_title, hands.find_app = real
    # saved under what they called it, and found again however they ask; it wins over a plain command
    skills.save("open my mail", [{"action": "open", "text": "notepad"}, {"action": "key", "text": "ctrl+n"}], taught=True)
    did, asked = [], []
    real = hands.perform, brain.ask, brain.verify, conversation.wait_for_go
    hands.perform = lambda act, rect: did.append((act["action"], act["text"]))
    brain.ask = lambda *a, **k: asked.append(a)
    brain.verify = lambda task, done: (False, "It looks wrong.")  # their own routine: never second-guessed or forgotten
    conversation.wait_for_go = lambda at, confirm=True: asked.append("enter") or True
    direct.act = DIRECT
    try:
        drain(); bus.cancel.clear()
        assert skills.taught("bro can you do open my mail please") and not skills.taught("open youtube")
        conversation.answer("open my mail")
    finally:
        hands.perform, brain.ask, brain.verify, conversation.wait_for_go = real
        direct.act = lambda question: None
    assert did == [("open", "notepad"), ("key", "ctrl+n")] and brain.ask not in asked and not [a for a in asked if a != "enter"]
    assert skills.find("open my mail") and skills.taught("open my mail")
    skills.FILE.unlink(missing_ok=True)

def test_plain_commands_are_done_without_the_model():
    real_apps = hands.start_apps
    hands.start_apps = lambda: {"Calculator": "calc", "Notepad": "np", "Get Help": "help", "Spotify": "sp"}
    try:
        got = lambda q: (lambda a: a and (a["action"], a["text"], a["label"]))(DIRECT(q))  # noqa: E731
        assert got("Open YouTube.") == ("open", "youtube.com", "")
        assert got("I need the calculator") == ("open", "calculator", "")
        assert got("open spotify") == ("open", "spotify", "")  # the installed app, before the website
        assert got("hey pointy, open github.com please") == ("open", "github.com", "")
        assert got("search amazon for running shoes") == ("open", "amazon.in/s?k=running+shoes", "")
        assert got("open spotify and search for arijit singh") == ("open", "open.spotify.com/search/arijit+singh", "")
        assert got("google best laptops under 50000") == ("open", "google.com/search?q=best+laptops+under+50000", "")
        assert got("google maps") == ("open", "google.com/maps", "")
        assert got("bro open youtube and play khat song") == ("play", "khat song", "")
        assert got("play some lofi music for me") == ("play", "lofi music", "")
        assert got("send on it to Viral on WhatsApp") == ("message", "on it", "Viral")
        assert got("tell Ravi on slack I'm running late") == ("message", "I'm running late", "Ravi")
        assert got("scroll down") == ("scroll_down", "", "") and got("press enter") == ("key", "enter", "")
        assert got("hit control s please") == ("key", "control+s", "")
        assert got("type hello world") == ("type", "hello world", "") and got("type Hello, Ravi!") == ("type", "Hello, Ravi!", "")
        for q in ("open it", "open the first link", "play it", "play the video", "I need help", "tell me a joke",
                  "open settings and turn on dark mode", "press the save button", "search for cats", "type hello in the search box", "type it",
                  "what's on my screen?", "tell viral hi", "how do I open youtube?"):  # the model has to look or think
            assert DIRECT(q) is None, q
        did, asked = [], []
        real = hands.perform, brain.ask, brain.ask_next, conversation.wait_for_go
        hands.perform = lambda act, rect: did.append((act["action"], act["text"]))
        brain.ask = brain.ask_next = lambda *a, **k: asked.append(a)
        conversation.wait_for_go = lambda at, confirm=True: True
        direct.act = DIRECT
        try:
            drain(); bus.cancel.clear()
            conversation.answer("open youtube")
            conversation.answer("open it", may_act=False)  # quick actions on someone else's text: never a shortcut
        finally:
            hands.perform, brain.ask, brain.ask_next, conversation.wait_for_go = real
            direct.act = lambda question: None
        assert did == [("open", "youtube.com")] and len(asked) == 1  # one action, the model never asked about it
        assert not skills.find("open youtube")  # nothing to remember: it's already instant
    finally:
        hands.start_apps = real_apps

def test_play_opens_the_top_youtube_video_and_ends_the_task():
    page = ('{"adSlotRenderer":{"videoId":"AAAAAAAAAAA"}},{"videoRenderer":{"videoId":"LUgpPmj6nR8","thumbnail":{},'
            '"title":{"runs":[{"text":"Navjot Ahuja - Khat \\u0026 More (Official Audio)"}]}}},'
            '{"videoRenderer":{"videoId":"zzzzzzzzzzz","title":{"runs":[{"text":"Other"}]}}}')
    real_get = web._get
    web._get = lambda url, timeout=8: page if "search_query=khat" in url else ""
    try:
        assert web.first_video("khat") == ("https://www.youtube.com/watch?v=LUgpPmj6nR8", "Navjot Ahuja - Khat & More (Official Audio)")
        assert web.first_video("nothing here") is None
    finally:
        web._get = real_get
    opened, asked = [], []
    real = web.first_video, hands.webbrowser.open, brain.ask_next
    web.first_video = lambda q: ("https://www.youtube.com/watch?v=LUgpPmj6nR8", "Khat") if q == "khat" else None
    hands.webbrowser.open = opened.append
    brain.ask_next = lambda task, done: asked.append(task)
    try:
        for what in ("khat", "zzz"):
            first = replies.parse_reply(json.dumps({"say": "", "steps": [], "act": {"action": "play", "bbox_2d": [], "text": what, "label": ""}}))
            drain(); bus.cancel.clear()
            conversation.act_loop("play " + what, first, GEOM)
            assert [d for k, d in drain() if k == "act_end"][0][0].startswith("Playing Khat." if what == "khat" else "I couldn't find")
    finally:
        web.first_video, hands.webbrowser.open, brain.ask_next = real
    assert opened == ["https://www.youtube.com/watch?v=LUgpPmj6nR8", "https://www.youtube.com/results?search_query=zzz"]
    assert asked == []  # playing finishes the task: no slow look at the screen afterwards
    act = {"action": "open", "text": "youtube.com/results?search_query=khat+navjot%27s+song"}
    replies.play_not_search(act, "play khat song")  # asked to play, but the model opened the results page
    assert act == {"action": "play", "text": "khat navjot's song"}
    act = {"action": "open", "text": "youtube.com/results?search_query=lofi"}
    replies.play_not_search(act, "search youtube for lofi")  # asked to search: the results page is right
    assert act["action"] == "open"
    act = {"action": "open", "text": "youtube.com"}  # "open youtube and play X" came back as only "open youtube"
    replies.play_not_search(act, "bro open youtube and play khat song")
    assert act == {"action": "play", "text": "khat song"}
    for q, site in (("open youtube and play it", "youtube.com"), ("play the first one", "youtube.com"),
                    ("open spotify and play khat", "open.spotify.com")):  # what's on screen, or another site: left alone
        act = {"action": "open", "text": site}
        replies.play_not_search(act, q)
        assert act["action"] == "open", q
    assert replies.wants_action("search amazon for running shoes", {"act": replies.parse_act(None)})

def test_next_action_picks_a_real_control_from_the_list():
    controls = [((-1900, 10, -1800, 40), "field", "Search"), ((-1500, 300, -1100, 360), "link", "Navjot Ahuja - Khat")]
    listed = uia.listing(controls, GEOM)
    assert listed == '1. field "Search" at (36, 23)\n2. link "Navjot Ahuja - Khat" at (323, 306)'
    sent, answers = [], iter(['{"say": "", "action": "click", "target": 2, "bbox_2d": [0, 0, 5, 5], "text": "", "label": ""}',
                              '{"say": "", "action": "click", "target": 9, "bbox_2d": [0, 0, 5, 5], "text": "", "label": "X"}'])
    real = uia.on_screen, llm.chat
    uia.on_screen = lambda geom, limit=uia.MAX_LISTED: controls
    llm.chat = lambda body, s=None, **kw: (sent.append(body), next(answers))[1]
    try:
        act, _ = brain.ask_next("play the first video", [])
        assert act["rect"] == (-1500.0, 300.0, -1100.0, 360.0) and act["label"] == "Navjot Ahuja - Khat"
        assert listed in sent[0]["messages"][1]["content"][1]["text"]
        act, _ = brain.ask_next("play the first video", [])  # a number that isn't in the list: use its box instead
        assert "rect" not in act and act["box"] == (0, 0, 5, 5)
    finally:
        uia.on_screen, llm.chat = real

def test_a_task_done_once_is_saved_and_done_again_without_the_model():
    assert skills.key("bro can you open my Gmail in it please") == skills.key("open my gmail") == "open gmail"
    step = [{"action": "click", "kind": "button", "name": "Send", "text": ""}]
    for task in ("click it", "play the first song", "close this"):  # about what's on screen now: never saved
        skills.save(task, step)
        assert skills.find(task) is None
    skills.save("open youtube in it and play khat in it", [{"action": "play", "text": "khat"}])
    assert skills.find("open youtube and play khat") == [{"action": "play", "text": "khat"}]
    compose = ((-1800, 100, -1700, 140), "button", "Compose")
    on_screen, did, asked = [compose], [], []
    nexts = iter([({"action": "click", "box": None, "text": "", "label": "Compose", "say": "", "rect": compose[0],
                    "control": ("button", "Compose")}, GEOM),
                  ({"action": "done", "box": None, "text": "", "label": "", "say": "Ready to write."}, GEOM),
                  ({"action": "done", "box": None, "text": "", "label": "", "say": "Done the new way."}, GEOM)])
    real = (hands.perform, brain.ask, brain.ask_next, uia.on_screen, screen.private_app, conversation.wait_for_go)
    hands.perform = lambda act, rect: did.append((act["action"], act.get("text") or act["label"], rect))
    brain.ask = lambda *a, **k: 1 / 0  # a saved skill never asks the model
    brain.ask_next = lambda task, done: (asked.append(task), next(nexts))[1]
    uia.on_screen = lambda geom, limit=uia.MAX_LISTED: on_screen
    screen.private_app = lambda area=None: None
    conversation.wait_for_go = lambda at, confirm=True: True
    try:
        first = replies.parse_reply(json.dumps({"say": "", "steps": [], "act": {
            "action": "open", "bbox_2d": [], "text": "mail.google.com", "label": ""}}))
        drain(); bus.cancel.clear()
        conversation.act_loop("open my gmail and start an email", first, GEOM)  # the model's way, step by step
        assert len(asked) == 2 and skills.find("open my gmail and start an email") == [
            {"action": "open", "text": "mail.google.com"},
            {"action": "click", "kind": "button", "name": "Compose", "text": ""}]
        did.clear(); asked.clear(); drain()
        conversation.answer("bro can you open my gmail and start an email please")  # again: no model at all
        assert asked == [] and did == [("open", "mail.google.com", None), ("click", "Compose", (-1800.0, 100.0, -1700.0, 140.0))]
        assert [d for k, d in drain() if k == "act_end"][0][0].startswith("Done, the same way as last time.")
        on_screen.clear(); did.clear()  # the site changed: Compose is gone, so the model takes over from there
        conversation.answer("open my gmail and start an email")
        assert did == [("open", "mail.google.com", None)] and len(asked) == 1
        assert [d for k, d in drain() if k == "act_end"][0][0].startswith("Done the new way.")
    finally:
        hands.perform, brain.ask, brain.ask_next, uia.on_screen, screen.private_app, conversation.wait_for_go = real
        skills.FILE.unlink(missing_ok=True)  # no saved skill may leak into later checks

def test_act_loop_waits_for_a_page_still_loading():
    did, nexts = [], iter([({"action": "stuck", "box": None, "text": "", "label": "", "say": "waiting for page"}, GEOM),
                           ({"action": "click", "box": (0, 0, 10, 10), "text": "", "label": "First video", "say": ""}, GEOM),
                           ({"action": "done", "box": None, "text": "", "label": "", "say": "Playing it."}, GEOM)])
    real = hands.perform, brain.ask_next, conversation.wait_for_go, time.sleep
    hands.perform = lambda act, rect: did.append(act["action"])
    brain.ask_next = lambda task, done: next(nexts)
    conversation.wait_for_go = lambda at, confirm=True: True
    time.sleep = lambda s: None
    try:
        first = replies.parse_reply(json.dumps({"say": "Sure.", "steps": [], "act": {
            "action": "open", "bbox_2d": [], "text": "youtube.com/results?search_query=khat", "label": ""}}))
        drain(); bus.cancel.clear(); bus.history.clear()
        conversation.act_loop("search youtube for khat and open the first video", first, GEOM)
    finally:
        hands.perform, brain.ask_next, conversation.wait_for_go, time.sleep = real
    assert did == ["open", "click"]
    assert [d for k, d in drain() if k == "act_end"][0][0].startswith("Playing it.")

def test_act_loop_stops_when_refused():
    real = hands.perform, conversation.wait_for_go
    did = []
    hands.perform = lambda act, rect: did.append(act)
    conversation.wait_for_go = lambda at, confirm=True: False  # the user pressed Esc
    try:
        first = replies.parse_reply(json.dumps({"say": "", "details": "", "steps": [],
                                               "act": {"action": "click", "bbox_2d": [0, 0, 5, 5], "text": "", "label": "X"}}))
        drain(); bus.cancel.clear()
        conversation.act_loop("close it", first, GEOM)
    finally:
        hands.perform, conversation.wait_for_go = real
    assert did == [] and [d for k, d in drain() if k == "act_end"][0][0] == "Stopped."

def _temp_memory(fn):
    old = config.HOME, memory.MEMORY_FILE
    with tempfile.TemporaryDirectory() as d:
        config.HOME, memory.MEMORY_FILE = Path(d), Path(d) / "memory.json"
        try:
            fn()
        finally:
            config.HOME, memory.MEMORY_FILE = old

def test_memory_add_dedupe_forget_and_persist():
    def run():
        assert memory.load_memories() == [] and memory.memory_prompt() == ""
        added, _ = memory.remember(["Vansh works at Webvoltz.", "vansh works at webvoltz.", "Prefers short answers."])
        assert added == ["Vansh works at Webvoltz.", "Prefers short answers."]  # duplicate skipped
        items = memory.load_memories()
        assert [m["id"] for m in items] == [1, 2]
        assert "[1] Vansh works at Webvoltz." in memory.memory_prompt()
        _, removed = memory.remember([], [1])
        assert removed == ["Vansh works at Webvoltz."] and [m["id"] for m in memory.load_memories()] == [2]
        memory.remember(["New fact."])
        assert memory.load_memories()[-1]["id"] == 3  # ids are never reused
        memory.MEMORY_FILE.write_text("not json")
        assert memory.load_memories() == []  # a broken file doesn't crash anything
    _temp_memory(run)

def test_reply_memory_fields_are_cleaned():
    r = replies.parse_reply(json.dumps({"say": "Got it.", "details": "", "steps": [], "act": {"action": "none"},
                                       "remember": ["Name is Vansh.", 5, "", "b", "c"], "forget": [3, True, "x"]}))
    assert r["remember"] == ["Name is Vansh.", "b"] and r["forget"] == [3]

def test_answer_saves_memories_the_model_asks_for():
    def run():
        real = brain.ask
        brain.ask = lambda text, past, region=None, on_say=None, **kw: ({"say": "Nice to meet you.", "details": "", "steps": [], "act": replies.parse_act(None),
                                          "remember": ["Vansh is building Pointy."], "forget": []}, GEOM)
        try:
            drain(); bus.cancel.clear()
            conversation.answer("remember that I'm building Pointy")
        finally:
            brain.ask = real
        assert [m["text"] for m in memory.load_memories()] == ["Vansh is building Pointy."]
        assert ("memory", (["Vansh is building Pointy."], [])) in drain()
    _temp_memory(run)

def test_ask_and_dictate_keys_must_differ():
    c = config.validate({"hotkey": "Ctrl + Alt", "dictate_hotkey": "Ctrl + Alt"})
    assert c["hotkey"] == "Ctrl + Alt" and c["dictate_hotkey"] == "Ctrl + Shift"
    assert config.validate({})["dictate_hotkey"] == "Ctrl + Alt"

def _loop(cx, cy, rx, ry, turns=1.05, n=60):
    t = np.linspace(0, 2 * np.pi * turns, n)
    return [(cx + rx * np.cos(a), cy + ry * np.sin(a)) for a in t]

def test_circle_is_recognised_and_scribbles_are_not():
    r = screen.circled_region(_loop(800, 500, 120, 60))
    assert r and abs(r[0] - 680) < 3 and abs(r[2] - 920) < 3 and abs(r[1] - 440) < 3 and abs(r[3] - 560) < 3
    assert screen.circled_region([(100 + i * 20, 300) for i in range(30)]) is None   # a straight move
    assert screen.circled_region(_loop(800, 500, 6, 6)) is None                    # a tiny jiggle
    assert screen.circled_region(_loop(800, 500, 120, 60, turns=0.5)) is None      # half a circle
    assert screen.circled_region([(1, 1)] * 3) is None

def test_circled_area_is_sent_outlined_and_zoomed():
    from PIL import Image
    img = Image.new("RGB", (1920, 1080), "white")
    full, crop = screen.region_images(img, (-1920, 0, 1920, 1080), (-1200, 400, -1100, 450))
    assert full.size == (1920, 1080) and full.getpixel((720 - 6, 425)) != (255, 255, 255)  # outline drawn
    assert crop.width > 100 * 1.5  # a small area is enlarged so its text is readable
    sent = []
    real = screen.grab_screen, llm.chat
    llm.chat = lambda body, s=None, on_say=None, **kw: (sent.append(body), '{"say": "That is a button.", "steps": []}')[1]
    big = Image.new("RGB", (3840, 2160), "white")
    try:
        screen.grab_screen = lambda: (img, GEOM)  # 1080p: outlined screenshot only
        reply, _ = brain.ask("what is this?", [], region=(-1200, 400, -1100, 450))
        screen.grab_screen = lambda: (big, (0, 0, 3840, 2160))  # 4K: plus a zoomed crop
        brain.ask("what is this?", [], region=(1000, 800, 1200, 900))
    finally:
        screen.grab_screen, llm.chat = real
    hd, uhd = (b["messages"][-1]["content"] for b in sent)
    assert [c["type"] for c in hd] == ["image_url", "text"] and "zoomed" not in hd[-1]["text"]
    assert [c["type"] for c in uhd] == ["image_url", "image_url", "text"] and "zoomed" in uhd[-1]["text"]
    assert "circled" in hd[-1]["text"] and reply["say"] == "That is a button."

def test_page_questions_are_recognised():
    for q in ["summarise this page", "Explain this article to me", "what does this say", "give me the key points"]:
        assert pagetext.wants_page(q), q
    for q in ["where is the save button", "click send for me", "what time is it"]:
        assert not pagetext.wants_page(q), q

def test_page_reading_refuses_unsafe_apps():
    real = win32.process_name, pagetext.target_window[0]
    sent = []
    win32.process_name = lambda h: "windowsterminal.exe"  # Ctrl+C would stop a running program there
    pagetext.target_window[0] = win32.user32.GetDesktopWindow()
    real_ctrl = keyboard.Controller
    keyboard.Controller = lambda: sent.append("keys") or real_ctrl()
    try:
        assert pagetext.read_page() is None and sent == []  # no keys were sent
    finally:
        win32.process_name, pagetext.target_window[0] = real
        keyboard.Controller = real_ctrl

def test_page_note_marks_cut_text():
    assert "cut short" not in pagetext.page_note("short page")
    long_note = pagetext.page_note("#" * (pagetext.MAX_PAGE_CHARS + 50))
    assert "cut short" in long_note and long_note.count("#") == pagetext.MAX_PAGE_CHARS

def test_clipboard_round_trip_restores_the_users_clipboard():
    old = win32.clipboard_text()
    try:
        assert win32.set_clipboard_text("Pointy clipboard test ✓ हिंदी")
        assert win32.clipboard_text() == "Pointy clipboard test ✓ हिंदी"
    finally:
        if old is not None:
            win32.set_clipboard_text(old)

DDG_PAGE = """
<div class="result"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.python.org%2Fdownloads%2F&amp;rut=x">Download <b>Python</b> | Python.org</a>
<a class="result__snippet" href="#">The latest version is <b>Python 3.15.2</b>.</a></div>
<div class="result"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fduckduckgo.com%2Fy.js%3Fad%3D1">An ad</a>
<a class="result__snippet" href="#">Buy now</a></div>
<div class="result"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fdevguide.python.org%2Fversions%2F">Status of Python versions</a>
<a class="result__snippet" href="#">Supported branches &amp; end of life dates.</a></div>
"""

def test_search_results_are_parsed_and_ads_skipped():
    results = web.parse_search_results(DDG_PAGE)
    assert [r["url"] for r in results] == ["https://www.python.org/downloads/", "https://devguide.python.org/versions/"]
    assert results[0]["title"] == "Download Python | Python.org"
    assert results[0]["snippet"] == "The latest version is Python 3.15.2 ."
    assert results[1]["snippet"] == "Supported branches & end of life dates."

def test_page_text_keeps_content_not_menus():
    p = web._Readable()
    p.feed("<html><nav>Home About Contact Login Signup Pricing</nav><script>var x = 1;</script>"
           "<article><h1>Python 3.15.2 released</h1><p>This is an expedited security release with many fixes.</p></article>"
           "<footer>Copyright 2026 Python Software Foundation and all of its many lovely contributors</footer></html>")
    text = "".join(p.parts)
    assert "expedited security release" in text and "var x" not in text and "Signup" not in text and "Copyright" not in text

def test_answer_searches_then_answers_from_results():
    calls = []
    def fake_ask(text, past, region=None, extra="", reuse_page=False, on_say=None, **kw):
        calls.append(extra)
        if not extra:  # first pass: the model asks for a search
            return {"say": "Let me look that up.", "details": "", "steps": [], "act": replies.parse_act(None),
                    "remember": [], "forget": [], "search": "latest python version"}, GEOM
        return {"say": "Python 3.15.2 is the latest.", "details": "", "steps": [], "act": replies.parse_act(None),
                "remember": [], "forget": [], "search": "again?"}, GEOM
    real = brain.ask, web.search_context, config.cfg["web_search"]
    brain.ask = fake_ask
    web.search_context = lambda q: {"note": "RESULTS for " + q, "results": [
        {"title": "Download Python", "url": "https://www.python.org/downloads/", "snippet": "3.15.2"}]}
    config.cfg["web_search"] = True
    try:
        drain(); bus.cancel.clear(); bus.history.clear()
        conversation.answer("what's the latest python version?")
        events = drain()
        assert len(calls) == 2 and calls[1].startswith("RESULTS for latest python version")
        answers = [d for k, d in events if k == "answer"]
        assert answers[0]["say"] == "Python 3.15.2 is the latest." and answers[0]["search"] == ""  # no second search
        assert ("sources", ["1. Download Python (www.python.org)"]) in events
        config.cfg["web_search"] = False  # switched off in Settings: asked again to answer without searching,
        calls.clear(); drain()              # so the user never gets just "Let me look that up."
        conversation.answer("what's the latest python version?")
        events = drain()
        assert len(calls) == 2 and "search isn't possible" in calls[1] and not any(k == "sources" for k, _ in events)
        assert [d for k, d in events if k == "answer"][0]["say"] == "Python 3.15.2 is the latest."
    finally:
        brain.ask, web.search_context, config.cfg["web_search"] = real

def test_small_context_window_trims_page_text_and_retries():
    sizes = []
    def small_server(body, s=None, on_say=None, **kw):
        text = body["messages"][-1]["content"][-1]["text"]
        sizes.append(len(text))
        if len(text) > 3000:  # pretend: 4000 tokens of text, but the window is 4096
            raise RuntimeError('The model server returned 400: {"error":{"message":"request (4900 tokens) exceeds '
                               'the available context size (4096 tokens), try increasing it"}}')
        return '{"say": "Fits now.", "steps": []}'
    real = llm.chat
    llm.chat = small_server
    try:
        reply, _ = brain.ask("question", [], extra="R" * 9000)
    finally:
        llm.chat = real
    assert reply["say"] == "Fits now." and len(sizes) == 2 and sizes[1] < 3000
    assert llm.context_overflow("request (4263 tokens) exceeds the available context size (4096 tokens)") == (4263, 4096)
    assert llm.context_overflow("some other error") is None

def test_speech_engine_stays_warm_and_can_be_interrupted():
    sp = mouth.Speaker()
    sp.volume = 0  # silent
    try:
        sp.warm_up()
        never = threading.Event()
        first = sp.say("One.", "", 0)
        assert sp.wait(first, never)
        t = time.perf_counter()
        h = sp.say("Two.", "", 0)
        assert sp.wait(h, never) and sp.started[h[2]] - t < 0.3  # no engine start-up before speaking
        long_line = sp.say("This is a long sentence that will be stopped before it can finish speaking.", "", 0)
        stop = threading.Event(); stop.set()
        assert sp.wait(long_line, stop) is False  # Esc stops it
        assert sp.proc is not None and sp.proc.poll() is None  # and a fresh engine is already starting
    finally:
        if sp.proc:
            sp.proc.kill()

def test_fullscreen_means_borderless_and_covering_the_screen():
    mon = (0, 0, 1920, 1080)
    maximised_with_hidden_taskbar = ((-8, -8, 1928, 1088), mon, 0x16CF0000)  # caption + resize frame (this PC's terminal)
    game_or_f11_video = ((0, 0, 1920, 1080), mon, 0x96000000)                # popup, no frame
    normal_window = ((100, 100, 900, 700), mon, 0x14CF0000)
    assert not win32.is_fullscreen(*maximised_with_hidden_taskbar)
    assert win32.is_fullscreen(*game_or_f11_video)
    assert not win32.is_fullscreen(*normal_window)
    assert win32.foreground_fullscreen() is False  # whatever is in front while tests run isn't fullscreen

def test_cut_off_answers_are_repaired_never_shown_raw():
    cut = ('{"say": "Encoders compress the input.", "details": "The decoder writes the output.", '
           '"steps": [{"say": "Here.", "mark": "box", "label": "Diagram", "bbox_2d": [1, 1, 50, 50]}, {"say": "Now I')
    r = replies.parse_reply(cut)
    assert r["say"] == "Encoders compress the input." and r["details"] == "The decoder writes the output."
    assert [s["label"] for s in r["steps"]] == ["Diagram"]  # complete steps kept, the broken one dropped
    for hopeless in ['{"say": "Hi th', '{"details": "x", ', '{\n  "say']:
        say = replies.parse_reply(hopeless)["say"]
        assert "{" not in say and '"' not in say, say  # never code in the bubble or the voice
    assert replies.repair_json('noise {"a": 1} more noise') == {"a": 1}
    assert replies.repair_json("no json") is None

def test_ollama_requests_use_its_own_api_with_big_context():
    body = {"model": "m", "max_tokens": 9, "temperature": 0.2, "stream": False,
            "response_format": {"type": "json_schema", "json_schema": {"name": "r", "schema": {"type": "object"}}},
            "messages": [{"role": "system", "content": "sys"},
                         {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}},
                                                      {"type": "text", "text": "hi"}]}]}
    o = llm.to_ollama(body)
    assert o["messages"][1] == {"role": "user", "content": "hi", "images": ["QUJD"]}
    assert o["options"] == {"num_ctx": llm.OLLAMA_CTX, "num_predict": 9, "temperature": 0.2}
    assert o["format"] == {"type": "object"} and o["keep_alive"] == llm.OLLAMA_KEEP_ALIVE

FLOW = {"kind": "flow", "title": "Encoder-decoder", "nodes": [
    {"id": "enc", "label": "Encoder", "say": "The encoder reads the input."},
    {"id": "ctx", "label": "Context vector", "say": "It squeezes the meaning into a vector."},
    {"id": "dec", "label": "Decoder", "say": "The decoder writes the output word by word."}],
    "edges": [{"from": "enc", "to": "ctx", "label": ""}, {"from": "ctx", "to": "dec", "label": ""},
              {"from": "dec", "to": "dec", "label": "repeat"}, {"from": "dec", "to": "ghost", "label": ""}], "bars": []}

def test_sketches_are_validated():
    sk = replies.parse_sketch(FLOW)
    assert [n["id"] for n in sk["nodes"]] == ["enc", "ctx", "dec"]
    assert all(e["to"] != "ghost" for e in sk["edges"])  # arrows to boxes that don't exist are dropped
    assert replies.parse_sketch({"kind": "flow", "nodes": [{"id": "a", "label": "Only one"}]}) is None
    assert replies.parse_sketch({"kind": "none"}) is None and replies.parse_sketch("draw") is None
    bars = replies.parse_sketch({"kind": "bars", "title": "", "bars": [
        {"label": "A", "value": 3}, {"label": "B", "value": True}, {"label": "C", "value": -2}, {"label": "", "value": 9}]})
    assert [(b["label"], b["value"]) for b in bars["bars"]] == [("A", 3.0), ("C", 0.0)] and bars["title"] == "Comparison"

def test_sketch_is_drawn_part_by_part_while_spoken():
    reply = replies.parse_reply(json.dumps({"say": "Here's how it works.", "details": "", "steps": [], "sketch": FLOW}))
    spoken = []
    real = mouth.speak_wait
    mouth.speak_wait = lambda text: spoken.append(text)
    try:
        drain(); bus.cancel.clear()
        conversation.present(reply, GEOM)
    finally:
        mouth.speak_wait = real
    kinds = [k for k, _ in drain()]
    assert kinds == ["answer", "sketch", "sketch_part", "sketch_part", "sketch_part", "sketch_done", "done"], kinds
    assert spoken == ["Here's how it works.", "The encoder reads the input.",
                      "It squeezes the meaning into a vector.", "The decoder writes the output word by word."]
    assert "- Encoder: The encoder reads the input." in replies.answer_text(reply)

def test_sketch_layout_and_card():
    W, H, pieces = sketches.sketch_layout(replies.parse_sketch(FLOW), 1920)
    assert [p["id"] for p in pieces] == ["enc", "ctx", "dec"] and W < 1920 * style.SS
    xs = [p["lines"][-1][:, 0].min() for p in pieces]  # each box further right: the self-loop didn't break the row
    assert xs == sorted(xs)
    wide = {"kind": "flow", "title": "t", "edges": [], "bars": [],
            "nodes": [{"id": str(i), "label": f"Step {i}", "say": ""} for i in range(6)]}
    assert sketches.sketch_layout(wide, 1280)[0] <= 1280 * style.SS  # shrinks to fit a small screen
    # what the UI gets: plain JSON in DIPs, fonts as names, colours as hex
    from app import main
    pie = main.sketch_payload(replies.parse_sketch({"kind": "pie", "title": "share", "bars": [
        {"label": "a", "value": 1}, {"label": "b", "value": 3}]}))
    data = json.loads(json.dumps(pie, default=lambda o: o.tolist()))
    assert data["title"] == "Share" and data["auto"] and data["w"] < 1000
    slice1 = data["pieces"][1]
    assert slice1["wedge"]["a0"] == -90 and slice1["color"] == "#f5b700" and slice1["texts"][0]["font"] == "small"
    assert all(len(pt) == 2 for ln in slice1["lines"] for pt in ln)
    flow = main.sketch_payload(replies.parse_sketch(FLOW))
    assert not flow["auto"] and flow["pieces"][0]["texts"][0]["font"] == "node"


def test_every_engine_event_reaches_the_ui_as_json():
    from app import main
    sent, real = [], (main.send, mouth.speak)
    main.send = lambda kind, data=None: sent.append(json.loads(json.dumps({"t": kind, "d": data}, default=lambda o: o.tolist())))
    mouth.speak = lambda *a, **k: None
    rect = (100, 100, 300, 160)
    reply = replies.parse_reply(json.dumps({"say": "Here.", "details": "x" * 300, "steps": [
        {"say": "First.", "mark": "circle", "label": "A", "bbox_2d": [0, 0, 500, 500]}]}))
    act = {"action": "click", "text": "", "label": "Save", "say": ""}
    shape = {"shape": "note", "rect": (50, 50, 300, 90), "text": "look", "say": "Look."}
    events = [("state", "thinking"), ("reply", ("Oops.",)), ("sources", ["1. a (b.com)"]), ("notice_quiet", "hi"),
              ("stroke", None), ("hearing", "what"), ("heard", "what is"), ("say_early", "Here."),
              ("sketch", replies.parse_sketch(FLOW)), ("sketch_part", {"id": "enc", "say": "Reads.", "label": "Encoder"}),
              ("sketch_done", None), ("drawing", [shape]), ("draw_part", ("shape0", shape)), ("drawing_done", None),
              ("task_start", ("job", "C:/x")), ("task_progress", "reading"),
              ("task_done", ("job", "C:/x", {"ok": True, "summary": "Done.", "files": ["a.md"]})),
              ("answer", reply), ("step", (0, 2, reply["steps"][0], rect)), ("done", None),
              ("act_preview", (act, rect, True)), ("memory", (["likes tea"], [])), ("act_clear", None),
              ("act_end", ("All done.", ["Click Save"])), ("reminder", "Reminder: stretch"), ("notice", "No mic."),
              ("log", ("You", "hello")), ("escape", None), ("translate", [((10, 10, 200, 40), "Hello")]), ("intro", {"text": "Hi!", "label": "Welcome", "target": (500, 400), "mark": None, "rect": None}),
              ("intro", {"text": "Up here.", "label": "1 of 5", "target": None, "mark": "circle", "rect": rect}),
              ("intro_tab", "settings"), ("intro_end", None), ("teach_step", (1, {"say": "Click Save.", "mark": "circle", "rect": rect})),
              ("teach_end", ("Done!", ["Click Save"])), ("teach_end", (None, []))]
    try:
        for kind, data in events:
            main.handle(kind, data)
    finally:
        main.send, mouth.speak = real
        bus.cancel.clear()
    kinds = {m["t"] for m in sent}
    assert {"labels"} <= {m["t"] for m in sent}
    assert {"say", "chat", "sketch", "reveal", "linger", "drawing", "link", "hint", "explain", "memory", "escape"} <= kinds
    step = next(m["d"] for m in sent if m["t"] == "say" and m["d"]["label"] == "1. A")
    assert step["ink"] and step["target"] == step["ink"][0][0]  # flies to where the pen starts, then draws
    assert not any(m["t"] == "say" and m["d"]["text"] == "Here." and m["d"]["sticky"] is False for m in sent)  # said early: not twice


def test_task_files_stay_in_their_folder():
    assert tasks.safe_name("../../Windows/system32/evil.exe") == "evil.exe.md"
    assert tasks.safe_name("C:\\Users\\vansh\\report.md") == "report.md"
    assert tasks.safe_name("table.csv") == "table.csv" and tasks.safe_name("") == "notes.md"

def test_background_task_researches_writes_and_finishes():
    steps = iter([
        '{"thought": "Look it up.", "tool": "search", "query": "best local vision models", "url": "", "name": "", "content": "", "summary": ""}',
        '{"thought": "Read the top one.", "tool": "read_url", "url": "https://example.com/models", "query": "", "name": "", "content": "", "summary": ""}',
        'not json at all',  # a confused turn: it gets told to answer with JSON and carries on
        '{"thought": "Save it.", "tool": "write_file", "name": "../report.md", "content": "# Models\\n- Qwen3-VL", "query": "", "url": "", "summary": ""}',
        '{"thought": "Done.", "tool": "finish", "summary": "Wrote report.md: Qwen3-VL is the best fit.", "query": "", "url": "", "name": "", "content": ""}',
    ])
    seen, progress = [], []
    def fake_chat(body, s=None):
        seen.append(body["messages"][-1]["content"])
        return next(steps)
    with tempfile.TemporaryDirectory() as d:
        result = tasks.run_task("Compare local vision models", d, fake_chat,
                                search=lambda q: [{"title": "Models", "url": "https://example.com/models", "snippet": "Qwen3-VL"}],
                                fetch=lambda u: "Qwen3-VL points accurately.", parse=replies.repair_json,
                                progress=progress.append, stop=threading.Event(), model="m")
        assert result["ok"] and result["files"] == ["report.md"] and "Qwen3-VL" in result["summary"]
        assert (Path(d) / "report.md").read_text(encoding="utf-8") == "# Models\n- Qwen3-VL"
        assert not (Path(d).parent / "report.md").exists()  # "../report.md" stayed inside the task folder
    assert progress == ['Searching "best local vision models"', "Reading https://example.com/models", "Writing report.md"]
    assert any("Qwen3-VL points accurately." in m for m in seen) and any("only the JSON" in m for m in seen)

def test_background_task_can_be_stopped():
    stop = threading.Event()
    def chat_then_stop(body, s=None):
        stop.set()  # the user clicks "Stop task" while it's working
        return '{"thought": "", "tool": "list_files", "query": "", "url": "", "name": "", "content": "", "summary": ""}'
    with tempfile.TemporaryDirectory() as d:
        result = tasks.run_task("x", d, chat_then_stop, lambda q: [], lambda u: "", replies.repair_json,
                                lambda line: None, stop, "m")
    assert not result["ok"] and result["summary"].startswith("Stopped") and result["turns"] == 1

def test_answer_hands_bigger_jobs_to_the_background():
    real = brain.ask
    brain.ask = lambda text, past, region=None, extra="", reuse_page=False, on_say=None, **kw: (
        {"say": "On it, I'll let you know.", "details": "", "steps": [], "act": replies.parse_act(None), "remember": [],
         "forget": [], "search": "", "sketch": None, "task": "Research local vision models and write report.md"}, GEOM)
    real_jobs, bus.task_jobs = bus.task_jobs, queue.Queue()  # the real task thread never sees this job
    try:
        conversation.answer("research local vision models and write me a report")
        assert bus.task_jobs.get_nowait() == "Research local vision models and write report.md"
    finally:
        brain.ask, bus.task_jobs = real, real_jobs

class SlowOllama(BaseHTTPRequestHandler):
    """Streams an answer in pieces, 0.3 s apart, like a real model writing it."""
    PIECES = ['{"say": "Encoders read', ' the input.", "details": "', "Long explanation " * 30,
              '", "steps": [{"say": "Click Save.", "mark": "circle", "label": "Save", "bbox_2d": [1, 1, 50, 50]}]}']
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b'{"version": "test"}')
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200); self.end_headers()
        for i, piece in enumerate(self.PIECES):
            time.sleep(0.3)
            done = i == len(self.PIECES) - 1
            self.wfile.write((json.dumps({"message": {"content": piece}, "done": done}) + "\n").encode())
            self.wfile.flush()
    def log_message(self, *a): pass

def test_speaking_starts_before_the_answer_is_finished():
    slow = HTTPServer(("127.0.0.1", 0), SlowOllama)
    threading.Thread(target=slow.serve_forever, daemon=True).start()
    s = {"url": f"http://127.0.0.1:{slow.server_port}/v1", "key": ""}
    heard = []
    t0 = time.perf_counter()
    text = llm.chat({"model": "m", "messages": [{"role": "user", "content": "hi"}]}, s,
                       on_say=lambda line: heard.append((line, time.perf_counter() - t0)))
    total = time.perf_counter() - t0
    slow.shutdown()
    assert heard and heard[0][0] == "Encoders read the input."
    assert heard[0][1] < total - 0.5, (heard, total)  # spoken ~0.6 s in, the full answer took ~1.2 s
    assert replies.parse_reply(text)["steps"][0]["label"] == "Save"  # and the whole answer still arrives

def test_the_early_line_is_not_spoken_twice():
    said = []
    real = mouth.speak, mouth.speaker.wait, mouth.speak_wait
    mouth.speak = lambda text, *a, **k: (said.append(text), ("handle", text))[1]
    mouth.speaker.wait = lambda handle, stop: True
    mouth.speak_wait = lambda text: said.append(text) if text else None
    try:
        drain(); bus.cancel.clear()
        conversation.early["text"] = conversation.early["handle"] = None
        conversation.say_early("Click the blue Save button.")
        reply = replies.parse_reply(json.dumps({"say": "Click the blue Save button.", "steps": [
            {"say": "Click the blue Save button to keep your changes.", "mark": "circle", "label": "Save", "bbox_2d": [1, 1, 9, 9]}]}))
        conversation.present(reply, GEOM)
    finally:
        mouth.speak, mouth.speaker.wait, mouth.speak_wait = real
    assert said == ["Click the blue Save button."], said  # said once, early; never repeated

def test_live_preview_shows_words_while_speaking_then_stops():
    class FakeModel:
        def transcribe(self, audio, **kw):
            assert "hotwords" in kw
            words = ["Pointy", "draw", "a", "diagram"][:max(1, int(len(audio) / 16000))]
            return [type("Seg", (), {"text": " ".join(words)})()], None
    real = ears.preview_model
    ears.preview_model = lambda: FakeModel()
    seen = []
    try:
        ears.mic.start("ask")
        th = threading.Thread(target=ears.live_preview, args=(seen.append, 0.05))
        th.start()
        for _ in range(4):  # one second of audio, four times
            ears.mic.chunks.append(np.zeros((16000, 1), "float32"))
            time.sleep(0.12)
        ears.mic.stop()
        th.join(2)
    finally:
        ears.preview_model = real
    assert not th.is_alive()  # stops with the recording
    assert seen[0] == "Pointy" and seen[-1] == "Pointy draw a diagram" and len(seen) == len(set(seen))  # no repeats

def test_natural_voice_starts_fast_and_stops_on_esc():
    sp = mouth.NaturalSpeaker()
    sp.volume = 0  # silent
    voice = "natural:en_US-lessac-medium"
    sp.warm_up(voice)
    never = threading.Event()
    t = time.perf_counter()
    job = sp.say("Here is how to save this invoice.", voice, 0)
    assert sp.wait(job, never)
    assert sp.started[job["id"]] - t < 1.0, sp.started[job["id"]] - t  # sound within a second, even on a CPU
    long_line = sp.say("This is a long sentence. It keeps going for a while. And then it goes on some more.", voice, 0)
    time.sleep(0.4)
    stop = threading.Event(); stop.set()
    t = time.perf_counter()
    assert sp.wait(long_line, stop) is False and time.perf_counter() - t < 0.5  # Esc silences it at once
    assert not sp.busy

def test_voice_choices_map_labels_to_ids_and_pick_the_right_engine():
    assert mouth.voice_label("natural:en_US-ryan-medium") == "Natural: Ryan (US, male)"
    assert mouth.voice_id("Natural: Ryan (US, male)") == "natural:en_US-ryan-medium"
    assert mouth.voice_id("Microsoft Zira Desktop") == "Microsoft Zira Desktop"  # Windows voices are their own label
    v = mouth.Voices()
    calls = []
    v.natural.say = lambda *a: calls.append("natural") or "n"
    v.windows.say = lambda *a: calls.append("windows") or "w"
    v.natural.stop = lambda: calls.append("stop natural")
    v.windows.stop = lambda: calls.append("stop windows")
    assert v.say("hi", "natural:en_US-amy-medium", 0) == (v.natural, "n")
    assert v.say("hi", "Microsoft David Desktop", 0) == (v.windows, "w")
    assert calls == ["stop windows", "natural", "stop natural", "windows"]  # never two voices at once

def test_freehand_shapes_are_cleaned_and_keep_direction():
    shapes = replies.parse_draw([
        {"shape": "arrow", "bbox_2d": [800, 600, 200, 100], "text": "look", "say": ""},  # right-to-left, upwards
        {"shape": "circle", "bbox_2d": [500, 500, 400, 400], "text": "", "say": "This one."},
        {"shape": "sparkle", "bbox_2d": [1, 1, 9, 9]}, {"shape": "box", "bbox_2d": [1, True, 3, 4]},
        {"shape": "line", "bbox_2d": [5, 5, 5, 5]}])  # unknown shape, bad numbers, zero-length line: dropped
    assert [s["shape"] for s in shapes] == ["arrow", "circle"]
    assert shapes[0]["box"] == (800.0, 600.0, 200.0, 100.0)  # an arrow's direction is kept
    assert shapes[1]["box"] == (400.0, 400.0, 500.0, 500.0)  # an area is put in order
    assert len(replies.parse_draw([{"shape": "check", "bbox_2d": [1, 1, 9, 9], "text": "", "say": ""}] * 20)) == prompts.MAX_SHAPES

def test_every_diagram_kind_lays_out_and_fits():
    nodes = [{"id": f"n{i}", "label": f"Idea number {i}", "say": ""} for i in range(8)]
    bars = [{"label": f"L{i}", "value": i + 1} for i in range(8)]
    for kind in ("flow", "timeline", "mindmap", "bars", "pie", "line"):
        spec = replies.parse_sketch({"kind": kind, "title": "t", "nodes": nodes, "edges": [], "bars": bars})
        assert spec and spec["kind"] == kind, kind
        W, H, pieces = sketches.sketch_layout(spec, 1280)
        assert pieces and W <= 1280 * style.SS * 1.05, (kind, W)  # fits a small screen
    assert replies.parse_sketch({"kind": "pie", "bars": [{"label": "a", "value": 0}, {"label": "b", "value": 0}]}) is None
    assert len(replies.parse_sketch({"kind": "mindmap", "nodes": nodes})["nodes"]) == 6

def test_freehand_drawing_is_narrated_shape_by_shape():
    reply = replies.parse_reply(json.dumps({"say": "Here you go.", "draw": [
        {"shape": "circle", "bbox_2d": [100, 100, 200, 200], "text": "price", "say": "That's the price."},
        {"shape": "arrow", "bbox_2d": [400, 400, 210, 210], "text": "", "say": ""}]}))
    spoken, real = [], conversation.say_once
    conversation.say_once = lambda text: spoken.append(text)
    try:
        drain(); bus.cancel.clear()
        conversation.present(reply, GEOM)
    finally:
        conversation.say_once = real
    kinds = [k for k, _ in drain()]
    assert kinds == ["answer", "drawing", "draw_part", "draw_part", "drawing_done", "done"], kinds
    assert spoken == ["Here you go.", "That's the price.", ""]
    W, H, pieces, origin = sketches.drawing_layout([{**s, "rect": replies.to_rect(s["box"], GEOM)} for s in reply["draw"]])
    assert len(pieces) == 2 and origin[0] < -1920 + 200  # placed on the right monitor, around the shapes

def test_the_model_is_told_where_the_mouse_is():
    sent, real = [], (llm.chat, win32.cursor_pos)
    llm.chat = lambda body, s=None, on_say=None, **kw: (sent.append(body), '{"say": "ok"}')[1]
    win32.cursor_pos = lambda: (-960, 540)  # middle of the primary monitor in GEOM
    try:
        brain.ask("draw a circle here", [])
    finally:
        llm.chat, win32.cursor_pos = real
    assert "x=500, y=500" in sent[0]["messages"][-1]["content"][-1]["text"]

def test_chart_numbers_written_in_the_wrong_place_still_draw():
    # what the 8B model actually sent for "draw a pie chart: 60% model, 25% speech, 15% screenshot"
    k = {"kind": "pie", "title": "Time", "edges": [], "bars": [], "nodes": [
        {"id": "m", "label": "Model Time", "say": "This is 60% of the time."},
        {"id": "s", "label": "Speech", "say": "This 25% segment is speech."},
        {"id": "x", "label": "Screenshot", "say": "This 15% portion is screenshots."}]}
    assert [(b["label"], b["value"]) for b in replies.parse_sketch(k)["bars"]] == [("Model Time", 60), ("Speech", 25), ("Screenshot", 15)]
    both = replies.parse_reply(json.dumps({"say": "x", "sketch": k, "draw": [
        {"shape": "circle", "bbox_2d": [1, 1, 9, 9], "text": "Pie Chart", "say": ""}]}))
    assert both["sketch"] and both["draw"] == []  # a diagram never comes with stray doodles

def test_pictures_are_drawn_from_svg():
    svg = '''Here: <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200"><g transform="translate(10,0)">
      <rect x="20" y="100" width="160" height="40"/><circle cx="100" cy="60" r="20"/>
      <path d="M 40 100 L 100 20 l 60 80 Z M10 150 Q 100 190 190 150 C 150 170 50 170 10 150"/>
      <text x="1" y="1">ignored</text></g></svg> Enjoy!'''
    lines, (x, y, w, h) = sketches.svg_strokes(svg)
    assert len(lines) == 4  # rect, circle, the closed triangle, the curved hull
    tri = lines[2]
    assert tuple(tri[0]) == (50, 100) and tuple(tri[-1]) == (50, 100) and tuple(tri[1]) == (110, 20)  # translated, closed
    pts = np.concatenate(lines)
    assert x < pts[:, 0].min() and pts[:, 0].max() < x + w and y < pts[:, 1].min()  # framed around the drawing
    spec = replies.parse_sketch({"kind": "picture", "title": "a ship"})
    W, H, pieces = sketches.sketch_layout({**spec, "picture": (lines, (x, y, w, h))}, 1280)
    assert len(pieces) == 4 and W < 1280 * style.SS
    assert replies.parse_sketch({"kind": "picture", "title": ""}) is None
    for bad in ("I can't draw that.", "<svg><text>hi</text></svg>"):
        try:
            sketches.svg_strokes(bad)
            raise AssertionError(bad)
        except ValueError:
            pass

def test_picture_is_fetched_while_the_intro_is_spoken():
    reply = replies.parse_reply(json.dumps({"say": "Sure, a ship.", "sketch": {"kind": "picture", "title": "a ship"}}))
    spoken, real = [], (conversation.say_once, brain.draw_picture)
    conversation.say_once = lambda text: spoken.append(text)
    brain.draw_picture = lambda what: ([np.array([[0, 0], [10, 10]], float)], (0, 0, 10, 10))
    try:
        drain(); bus.cancel.clear()
        conversation.present(reply, GEOM)
        brain.draw_picture = lambda what: 1 / 0  # the model's drawing can't be read: say so, don't crash
        conversation.present(reply, GEOM)
    finally:
        conversation.say_once, brain.draw_picture = real
    msgs = drain()
    assert spoken[0] == "Sure, a ship." and [k for k, _ in msgs].count("sketch") == 1
    assert next(d for k, d in msgs if k == "sketch")["picture"][1] == (0, 0, 10, 10)
    assert [d for k, d in msgs if k == "state"][-1] == "idle"  # not stuck on "thinking" once it's shown
    assert any(k == "notice_quiet" and "couldn't draw" in d for k, d in msgs)

def test_follow_up_on_the_same_screen_continues_the_last_request():
    def last_messages():
        return Fake.bodies[-1]["messages"]
    brain.last_turn.clear(); Fake.bodies.clear()
    reply, _ = brain.ask("what is this?", [])
    past = [{"role": "user", "content": "what is this?"}, {"role": "assistant", "content": replies.answer_text(reply)}]
    brain.ask("tell me more", past)
    roles = [m["role"] for m in last_messages()]
    assert roles == ["system", "user", "assistant", "user"], roles
    assert last_messages()[1]["content"][0]["type"] == "image_url"  # the first question's screenshot, sent again as-is
    assert last_messages()[2]["content"] == ANSWER                # with the model's own answer, word for word
    assert last_messages()[3]["content"].startswith("tell me more")  # and no new screenshot
    brain.ask("tell me more", [])  # history cleared in between: start fresh
    assert last_messages()[-1]["content"][0]["type"] == "image_url"
    real = screen.screenshot
    screen.screenshot = lambda: ("b3RoZXI=", GEOM)  # a different screen: start fresh
    try:
        brain.ask("what is this?", [])
        brain.ask("and now?", [{"role": "user", "content": "x"}, {"role": "assistant", "content": "y"}])
    finally:
        screen.screenshot = real
    assert last_messages()[-1]["content"][0]["type"] == "image_url"

def test_same_screen_ignores_small_changes():
    from PIL import Image, ImageDraw
    base = Image.new("RGB", (1280, 720), (240, 240, 240))
    ImageDraw.Draw(base).rectangle((100, 100, 700, 500), fill=(30, 60, 120))
    clock, scrolled = base.copy(), base.copy()
    ImageDraw.Draw(clock).text((1220, 700), "18:42", fill=(0, 0, 0))   # the taskbar clock ticked
    ImageDraw.Draw(scrolled).rectangle((100, 300, 700, 700), fill=(200, 30, 30))  # the page changed
    a, b, c = (screen.encode(im) for im in (base, clock, scrolled))
    assert screen.same_screen(a, b) and not screen.same_screen(a, c) and not screen.same_screen(a, "bm90IGFuIGltYWdl")

class _Seg:
    def __init__(self, text, no_speech_prob=0.1, avg_logprob=-0.3, compression_ratio=1.2):
        self.text, self.no_speech_prob, self.avg_logprob, self.compression_ratio = text, no_speech_prob, avg_logprob, compression_ratio

def test_made_up_words_from_noise_are_dropped():
    loop = " check," * 30  # what Whisper wrote for 5 s of background noise
    assert ears.speech_text([_Seg(" Draw a ship."), _Seg(loop), _Seg(" Thanks.", no_speech_prob=0.9, avg_logprob=-1.2)]) == "Draw a ship."
    assert ears.speech_text([_Seg(" yes yes yes")]) == "yes yes yes"  # a short real repeat is kept
    assert ears.speech_text([_Seg(" Hey Pointy.", compression_ratio=2.6)]) == ""

class _FakeWhisper:
    def __init__(self, text):
        self.text, self.calls = text, 0
    def transcribe(self, audio, **kw):
        self.calls += 1
        return [_Seg(self.text)], None

def test_sensevoice_can_be_picked_and_transcribes():
    class Stream:
        def accept_waveform(self, rate, audio): self.got = (rate, len(audio))
    class Nano:
        def create_stream(self): return Stream()
        def decode_stream(self, s): s.result = type("R", (), {"text": f"<|en|><|NEUTRAL|> heard {s.got[1]} samples at {s.got[0]} "})()
    assert config.validate({**config.cfg, "whisper": "sensevoice"})["whisper"] == "sensevoice"
    real = config.cfg["whisper"], ears.funasr, ears._whisper, ears._whisper_name
    try:
        ears.funasr = Nano
        config.cfg["whisper"] = "sensevoice"
        assert ears.transcribe(np.zeros((16000, 1), np.float32)) == "heard 16000 samples at 16000"
        assert ears.transcribe(np.zeros((8000, 1), np.float32)) == ""  # under a second: a click, not a question
    finally:
        config.cfg["whisper"], ears.funasr, ears._whisper, ears._whisper_name = real

def test_wake_word_only_reacts_to_its_name_after_speech():
    speech = [(np.full((1600, 1), 0.05, np.float32), True)] * 12
    def check(text, recent, quiet_for=1.0):
        ears.mic.recent.clear(); ears.mic.recent.extend(recent)
        ears.mic.last_loud = time.monotonic() - quiet_for
        model = _FakeWhisper(text)
        return ears.wake_check(model), model.calls
    assert check("Hey Pointy, what's this?", [(np.zeros((1600, 1), np.float32), False)] * 10) == (None, 0)  # silence: no work
    assert check("Hey Pointy", speech, quiet_for=0.1) == (None, 0)  # still talking: wait for the end
    assert check("Hey Pointy", speech[:2] + [(np.zeros((1600, 1), np.float32), False)] * 5) == (None, 0)  # a click
    heard, calls = check(" Hey Pointy, what's this?", speech)
    assert calls == 1 and len(heard) == 12 and not ears.mic.recent  # the words are kept for the question
    for text, woke in (("Pointie, draw a box", True), ("Can you point at the button?", False),
                       ("I was pointing at it", False), ("Hey Pointy.", True),
                       ("so I told him that Pointy is cool", False)):  # a mention in passing isn't a call
        assert (check(text, speech)[0] is not None) == woke, text

def test_talking_over_an_answer_interrupts_it_but_pointys_own_echo_doesnt():
    speech = [(np.full((1600, 1), 0.05, np.float32), True)] * 15
    mouth.said.clear()
    mouth.said.append((time.monotonic(), "To save the file, click the File menu at the top left, then choose Save As."))
    own = mouth.recent_words()
    def check(text, recent=speech, quiet_for=0.1):
        ears.mic.recent.clear(); ears.mic.recent.extend(recent)
        ears.mic.last_loud, ears._interrupt["at"] = time.monotonic() - quiet_for, 0.0
        return ears.interrupt_check(_FakeWhisper(text), own) is not None
    assert not check("click the file menu at the top left")  # its own voice from the speakers
    assert not check("then choose save as")
    assert not check("click the fil menu then choos save")  # misheard, still its own words
    assert not check("Thank you.")  # what speech models make up from noise
    assert not check("wait stop", recent=speech[:3])  # a click or a cough: too short
    assert check("wait, stop, how do I install it")
    assert check("no I meant the other button")
    assert check("the file menu, no wait, the other one")  # mostly new words, over its own
    mouth.said.clear()

def test_hands_free_question_is_sent_and_not_cancelled_by_typing():
    def run():
        assert hotkeys.start_listening("ask", [np.zeros((1600, 1), np.float32)])
        assert len(ears.mic.chunks) == 1 and hotkeys.hands_free[0]
        _keys(("down", "a"), ("up", "a"))  # typing while talking to Pointy hands-free
        assert ears.mic.recording.is_set()
        ears.mic.started -= 1
        hotkeys.finish_listening()
        kind, data = bus.jobs.get(timeout=1)
        assert kind == "voice" and len(data["audio"]) == 1
    _with_combo(run)
    hotkeys.hands_free[0] = False

def test_watch_mode_speaks_up_once_it_happens_and_can_be_stopped():
    assert replies.parse_reply(json.dumps({"say": "Sure.", "watch": "The download has finished."}))["watch"] == "The download has finished."
    real_check, real_every, real_shot, looks = brain.check_watch, conversation.WATCH_EVERY, screen.screenshot, []
    shots = iter(range(10 ** 6))
    screen.screenshot = lambda: (f"screen {next(shots)}", GEOM)  # the screen keeps changing
    def check(until, b64):
        looks.append(until)
        return len(looks) >= 3, "Your download has finished."
    brain.check_watch, conversation.WATCH_EVERY = check, 0.02
    try:
        drain()
        conversation.watch("The download has finished.")
        deadline = time.time() + 3
        while conversation.watching["until"] and time.time() < deadline:
            time.sleep(0.02)
        msgs = drain()
        assert len(looks) == 3 and ("notice", "Your download has finished.") in msgs
        assert conversation.watching["until"] == ""
        brain.check_watch = lambda until, b64: (False, "")
        conversation.watch("Ravi replied.")
        assert conversation.watching["until"] == "Ravi replied."
        conversation.watch("stop")
        assert conversation.watching["until"] == "" and any("Stopped watching" in str(d) for _, d in drain())
    finally:
        brain.check_watch, conversation.WATCH_EVERY, screen.screenshot = real_check, real_every, real_shot
        conversation.watching["stop"].set()

def test_open_goes_straight_to_the_site_or_app():
    import webbrowser
    opened, real = [], (webbrowser.open, hands.start_apps, hands.os.startfile)
    webbrowser.open = opened.append
    hands.start_apps = lambda: {"Calculator": "Microsoft.WindowsCalculator!App", "Google Chrome": "Chrome",
                                "Uninstall Chrome": "x", "Notepad++": "npp", "Notepad": "Microsoft.WindowsNotepad!App"}
    hands.os.startfile = opened.append
    try:
        for text in ("youtube.com", "https://example.org/a?b=1", "calculator", "Notepad", "chrome", "YouTube",
                     "google.com/search?q=best laptops"):
            hands.open_target(text)
    finally:
        webbrowser.open, hands.start_apps, hands.os.startfile = real
    assert opened[:2] == ["https://youtube.com", "https://example.org/a?b=1"]
    assert opened[2:5] == ["shell:AppsFolder\\Microsoft.WindowsCalculator!App", "shell:AppsFolder\\Microsoft.WindowsNotepad!App",
                           "shell:AppsFolder\\Chrome"]  # exact name beats "Notepad++"; uninstallers never match
    assert opened[5].startswith("https://duckduckgo.com/?q=") and "YouTube" in opened[5]  # not an app: top web result
    assert opened[6] == "https://google.com/search?q=best+laptops"  # a search page, spaces fixed
    act = replies.parse_act({"action": "open", "bbox_2d": [], "text": "youtube.com", "label": ""})
    assert act["action"] == "open" and replies.describe(act) == "Open youtube.com"

def test_fields_nobody_asked_for_are_dropped():
    def reply(**kw):
        return {"act": {"action": "none"}, "task": "", "watch": "", **kw}
    # what the 8B model sent for "Open YouTube for me.": an action plus a made-up task and watch
    r = replies.only_what_was_asked(reply(act={"action": "open"}, task="Open YouTube for the user.",
                                          watch="YouTube opens."), "Open YouTube for me.")
    assert r["task"] == "" and r["watch"] == ""
    r = replies.only_what_was_asked(reply(act={"action": "open"}, search="best laptops"), "google best laptops")
    assert r["search"] == ""  # it opens the search; it doesn't look it up itself first
    r = replies.only_what_was_asked(reply(task="Find a way to open YouTube."), "I need to open YouTube")
    assert r["task"] == ""
    assert replies.only_what_was_asked(reply(watch="The download has finished."), "Tell me when the download finishes")["watch"]
    assert replies.only_what_was_asked(reply(watch="stop"), "never mind, stop that")["watch"] == "stop"
    assert replies.only_what_was_asked(reply(task="Write a report on GPUs."), "research GPUs and write me a report")["task"]

def test_reminders_are_kept_and_announced_when_due():
    import datetime as dt
    from app import reminders
    old = reminders.FILE
    with tempfile.TemporaryDirectory() as d:
        reminders.FILE = Path(d) / "reminders.json"
        try:
            now = dt.datetime(2026, 11, 7, 19, 30)
            assert reminders.when(20, "", now) == now.timestamp() + 1200
            assert reminders.when(0, "18:00", now) == dt.datetime(2026, 11, 8, 18, 0).timestamp()  # passed: tomorrow
            assert reminders.when(0, "21:15", now) == dt.datetime(2026, 11, 7, 21, 15).timestamp()
            assert reminders.when(0, "25:99", now) is None and reminders.when(0, "", now) is None
            a = reminders.add("Call Ravi", time.time() - 1)
            b = reminders.add("Leave for the gym", time.time() + 3600)
            assert "Leave for the gym" in reminders.prompt_note() and f"{b}." in reminders.prompt_note()
            assert [r["id"] for r in reminders.due_now()] == [a] and reminders.due_now() == []  # announced once
            assert [r["text"] for r in reminders.cancel([b])] == ["Leave for the gym"] and reminders.load() == []
        finally:
            reminders.FILE = old
    r = replies.parse_reply(json.dumps({"say": "Sure.", "remind": {"minutes": 20, "at": "", "text": "Call Ravi"}}))
    assert r["remind"] == {"minutes": 20.0, "at": "", "text": "Call Ravi"}
    assert replies.parse_reply(json.dumps({"say": "x", "remind": {"minutes": 0, "at": "", "text": ""}}))["remind"] is None
    assert replies.parse_reply(json.dumps({"say": "x", "remind": {"minutes": 0, "at": "6pm", "text": "a"}}))["remind"] is None
    asked = replies.only_what_was_asked(dict(r, act={"action": "none"}, task="", watch="Ravi is called."), "Remind me in 20 minutes to call Ravi")
    assert asked["remind"] and asked["watch"] == ""  # a reminder isn't a watch
    assert replies.only_what_was_asked(dict(r, act={"action": "none"}), "what's on my screen?")["remind"] is None

def test_clipboard_text_only_when_asked():
    r = {"act": {"action": "none"}, "clipboard": "Could you send me the file, please?"}
    assert replies.only_what_was_asked(dict(r), "rewrite what I copied more politely")["clipboard"]
    assert replies.only_what_was_asked(dict(r), "what does this page say?")["clipboard"] == ""
    sent, real = [], (win32.set_clipboard_text, conversation.reminders.add)
    win32.set_clipboard_text = sent.append
    try:
        drain()
        conversation.reminders_and_clipboard({"remind": None, "cancel_reminders": [], "clipboard": "Hello there."})
    finally:
        win32.set_clipboard_text = real[0]
    assert sent == ["Hello there."] and any("clipboard" in str(d) for _, d in drain())

def test_quick_actions_key_offers_a_menu_then_acts_on_the_selection():
    asked, real = [], (pagetext.read_selection, conversation.answer)
    conversation.answer = lambda text, region=None, extra="", read_page=True, may_act=True: asked.append((text, extra, read_page))
    try:
        pagetext.read_selection = lambda: "x = [i * i for i in range(10)]"
        drain()
        conversation.explain_selection()
        menu = [d for k, d in drain() if k == "quick_menu"]
        assert menu == [{"preview": "x = [i * i for i in range(10)]", "words": 9}] and not asked  # waits for a choice
        for action in conversation.QUICK:
            conversation.quick(action)
        conversation.quick("ask", "is this efficient?")
        conversation.quick("ask", "  ")  # an empty question does nothing
        pagetext.read_selection = lambda: None  # nothing selected: a box to type a question instead
        conversation.explain_selection()
        assert ("quick_menu", {"preview": "", "words": 0}) in drain()
        conversation.selection["at"] -= conversation.SELECTION_KEEP + 1  # too long ago: select it again
        conversation.quick("explain")
        assert any(k == "notice" and "Select the text again" in d for k, d in drain())
    finally:
        pagetext.read_selection, conversation.answer = real
    assert len(asked) == len(conversation.QUICK) + 1
    assert all("x = [i * i for i in range(10)]" in extra for _, extra, _ in asked)
    assert not any(read for _, _, read in asked)  # "summarise" etc. must not also select-all and copy the page
    assert asked[-1][0] == "is this efficient?"
    clip = {q for q, _, _ in asked if replies.CLIP_WORDS.search(q)}  # rewrite and reply land on the clipboard
    assert clip == {conversation.QUICK["rewrite"], conversation.QUICK["reply"]}

def test_ctrl_shift_space_explains_once_the_keys_are_up():
    class Data:
        vkCode = 0x20
    class Listener:
        suppressed = 0
        def suppress_event(self):
            Listener.suppressed += 1
    real = hotkeys._down
    hotkeys._down = lambda vk: vk in (0x11, 0x10)  # Ctrl and Shift are down, Alt isn't
    try:
        while not bus.jobs.empty():
            bus.jobs.get_nowait()
        hotkeys.held.clear(); hotkeys.held.add(keyboard.Key.ctrl_l)
        hotkeys.key_filter(Listener(), 0x100, Data())
        assert hotkeys.explain_pending[0] and Listener.suppressed == 1  # the app never sees the Space
        assert bus.jobs.empty()  # not yet: Ctrl is still down, and copying now would send Ctrl+Shift+C
        hotkeys.on_release(keyboard.Key.ctrl_l, False)
        assert bus.jobs.get(timeout=1) == ("explain", None) and not hotkeys.explain_pending[0]
    finally:
        hotkeys._down = real
        hotkeys.held.clear()

def test_privacy_note():
    assert "stay on this PC" in config.privacy_note("http://localhost:11434/v1")
    assert "unencrypted" in config.privacy_note("http://192.168.1.20:11434/v1")
    assert "api.openai.com" in config.privacy_note("https://api.openai.com/v1")

def test_steps_are_presented_in_order_and_stop_on_cancel():
    reply = replies.parse_reply(json.dumps({"say": "Two steps.", "steps": [
        {"say": "First.", "mark": "circle", "label": "A", "bbox_2d": [0, 0, 500, 500]},
        {"say": "Second.", "mark": "none", "label": "", "bbox_2d": []}]}))
    drain(); bus.cancel.clear()
    conversation.present(reply, GEOM)
    kinds = [k for k, _ in drain()]
    assert kinds == ["answer", "step", "step", "done"], kinds
    spoken, real = [], mouth.speak_wait
    mouth.speak_wait = lambda text: (spoken.append(text), bus.cancel.set() if text == "First." else None)
    drain(); bus.cancel.clear()
    conversation.present(reply, GEOM)
    mouth.speak_wait = real; bus.cancel.clear()
    assert spoken == ["Two steps.", "First."] and "done" not in [k for k, _ in drain()]

def test_ink_marks_sit_around_the_element():
    rect = (500, 300, 640, 340)
    x1, y1, x2, y2 = rect
    circle = marks.ink_path("circle", rect)[0]
    assert circle[:, 0].min() < x1 and circle[:, 0].max() > x2 and circle[:, 1].min() < y1 and circle[:, 1].max() > y2
    assert circle[0][0] > (x1 + x2) / 2 and circle[0][1] > (y1 + y2) / 2  # starts bottom-right
    line = marks.ink_path("underline", rect)[0]
    assert line[:, 1].min() > y2 and line[0][0] < x1 and line[-1][0] > x2
    head = marks.ink_path("arrow", rect)[0][-1]
    assert x1 - 10 <= head[0] <= x2 + 10 and y1 - 10 <= head[1] <= y2 + 10  # the arrow ends at the element
    assert marks.ink_path("point", rect) == []


def test_fast_mode_sends_questions_to_the_fast_model():
    seen, real = [], llm.chat
    llm.chat = lambda body, s=None, **kw: (seen.append((body["model"], (s or config.cfg)["url"])), ANSWER)[1]
    cfg = config.cfg
    old = {k: cfg[k] for k in ("fast", "fast_url", "fast_model")}
    try:
        brain.last_turn.clear()
        cfg.update(fast=True, fast_url="https://fast.example/v1", fast_model="quick-vision")
        brain.ask("where is save?", [])
        assert seen[-1] == ("quick-vision", "https://fast.example/v1")
        cfg["fast"] = False
        brain.last_turn.clear()
        brain.ask("where is save?", [])
        assert seen[-1] == (cfg["model"], cfg["url"])
    finally:
        llm.chat = real
        cfg.update(old)
    c = config.validate({"fast": "yes", "fast_url": "", "fast_provider": "Nope"})
    assert c["fast"] is False and c["fast_url"] == config.PROVIDERS["Gemini"] and c["fast_provider"] == "Gemini"


def test_pointing_snaps_to_the_real_control():
    guess = (500, 300, 560, 330)  # the model's box: a little off, and too small
    export = ((540, 296, 640, 334), "Export", 50000)
    def probe(x, y):
        if 540 <= x <= 640 and 296 <= y <= 334:
            return [export, ((0, 0, 1920, 1040), "Main window", 50032)]
        return [((0, 0, 1920, 1040), "Main window", 50032)]
    assert uia.snap(guess, "Export", probe) == (540.0, 296.0, 640.0, 334.0)
    # nothing that fits (only the whole window): keep the model's box
    assert uia.snap(guess, "Export", lambda x, y: [((0, 0, 1920, 1040), "Main window", 50032)]) == guess
    # a plain label only counts when its name matches
    label = lambda x, y: [((505, 302, 555, 328), "Some text", 50020)]
    assert uia.snap(guess, "Export", label) == guess
    def broken(x, y):
        raise OSError("UIA unavailable")
    assert uia.snap(guess, "Export", broken) == guess
    assert uia.locate([], GEOM) is None


def test_teach_waits_for_the_user_to_do_each_step():
    from pynput import keyboard as kb
    step = {"action": "click", "rect": (100, 100, 200, 140), "say": "Click Save.", "label": "Save"}
    q = queue.Queue(); q.put(("click", (150, 120)))
    assert teach.wait_for_user(step, "a", q, changed=lambda: False) == "done"
    missed = []
    q = queue.Queue(); q.put(("click", (900, 900)))  # somewhere else, and nothing changed: one hint
    assert teach.wait_for_user(step, "a", q, changed=lambda: False, timeout=2.0, on_miss=lambda: missed.append(1)) == "timeout"
    assert missed == [1]
    q = queue.Queue(); q.put(("click", (900, 900)))  # they did it another way: the screen changed
    assert teach.wait_for_user(step, "a", q, changed=lambda: True) == "done"
    typing = {**step, "action": "type"}
    q = queue.Queue(); q.put(("key", "a")); q.put(("key", kb.Key.enter))
    assert teach.wait_for_user(typing, "a", q, changed=lambda: False) == "done"
    bus.cancel.set()
    try:
        assert teach.wait_for_user(step, "a", queue.Queue(), changed=lambda: False) == "cancel"
    finally:
        bus.cancel.clear()


def test_teach_mode_shows_one_step_at_a_time_until_done():
    reply = replies.parse_reply(json.dumps({"say": "Let's export it.", "steps": [
        {"say": "Click File.", "mark": "circle", "label": "File", "bbox_2d": [0, 0, 50, 30]},
        {"say": "Then Export.", "mark": "circle", "label": "Export", "bbox_2d": [0, 40, 50, 70]}]}))
    assert teach.wants("how do I export this as a PDF?", reply)
    assert not teach.wants("what is this?", reply)
    nexts = iter([replies.parse_act({"action": "click", "bbox_2d": [0, 40, 50, 70], "label": "Export", "say": "Now click Export."},
                                    allowed=(*prompts.ACTIONS, "done", "stuck")),
                  replies.parse_act({"action": "done", "say": "Nice, it's exported!"}, allowed=(*prompts.ACTIONS, "done", "stuck"))])
    asked = []
    drain(); bus.cancel.clear()
    teach.run("how do I export?", reply, GEOM, lambda text: None,
              ask_next=lambda done: (asked.append(list(done)), (next(nexts), GEOM))[1],
              wait=lambda step, on_miss: "done")
    events = drain()
    steps = [d for k, d in events if k == "teach_step"]
    assert [s[1]["say"] for s in steps] == ["Click File.", "Now click Export."] and steps[0][1]["rect"]
    assert asked == [["Click File"], ["Click File", "Click Export"]]
    assert events[-1] == ("teach_end", ("Nice, it's exported!", ["Click File", "Click Export"]))
    # the user walks away: it stops politely
    drain()
    teach.run("how do I export?", reply, GEOM, lambda text: None, ask_next=lambda done: None, wait=lambda s, m: "timeout")
    assert drain()[-1][1][0].startswith("I'll stop here")

def test_translations_are_laid_over_the_screen():
    reply = replies.parse_reply(json.dumps({"say": "It's a login page.", "translate": [
        {"bbox_2d": [100, 100, 300, 130], "text": "Sign in"}, {"bbox_2d": [], "text": "no box"},
        {"bbox_2d": [100, 200, 300, 230], "text": ""}]}))
    assert reply["translate"] == [{"box": (100.0, 100.0, 300.0, 130.0), "text": "Sign in"}]
    assert replies.only_what_was_asked(dict(reply), "translate this page to English")["translate"]
    assert not replies.only_what_was_asked(dict(reply), "what is this page?")["translate"]  # not asked: not shown
    drain(); bus.cancel.clear()
    conversation.present(reply, GEOM)
    shown = [d for k, d in drain() if k == "translate"]
    assert shown == [[(replies.to_rect((100.0, 100.0, 300.0, 130.0), GEOM), "Sign in")]]


def test_follow_up_listening_ignores_the_room():
    assert conversation.is_follow_up("and how do I undo that?")
    assert not conversation.is_follow_up("Thank you.") and not conversation.is_follow_up("so")
    mic, real = ears.mic, list(ears.mic.recent)
    chunk = np.zeros((1600, 1), np.float32)
    try:
        mic.recent.clear()
        mic.recent.extend([(chunk, False)] * 4 + [(chunk, True)])  # a click: one loud moment
        mic.last_loud = time.monotonic()
        assert ears.speech_started() is None
        mic.recent.extend([(chunk, True)] * 4)  # someone talking
        heard = ears.speech_started()
        assert heard is not None and len(heard) == 9 and not mic.recent
    finally:
        mic.recent.clear(); mic.recent.extend(real)

def test_follow_up_listening_comes_once_after_a_spoken_question_and_never_after_a_typed_one():
    real = conversation.answer, ears.transcribe, config.cfg["follow_up"]
    done = threading.Event()
    conversation.answer = lambda text, region=None, **kw: done.set()
    ears.transcribe = lambda audio: "and how do I undo that?"
    config.cfg["follow_up"] = True
    def ask(kind, data):
        done.clear(); bus.jobs.put((kind, data))
        assert done.wait(5)
        t = time.monotonic()
        while bus.working.is_set() and time.monotonic() - t < 5:
            time.sleep(0.01)
        return bus.follow_up["armed"]
    audio = [np.zeros((1600, 1), np.float32)]
    try:
        bus.follow_up.update(armed=False, until=0.0)
        assert ask("voice", {"audio": audio, "quiet": False})  # spoken: listen once it's said
        bus.follow_up.update(armed=False, until=time.monotonic() + 6)
        assert not ask("text", "what is this?") and bus.follow_up["until"] == 0.0  # typed: stop listening
        assert not ask("voice", {"audio": audio, "quiet": True})  # a follow-up: not a chain of them
    finally:
        conversation.answer, ears.transcribe, config.cfg["follow_up"] = real
        bus.follow_up.update(armed=False, until=0.0)

def test_every_kind_of_ui_event_has_a_handler():
    """A misspelled or forgotten event kind would only show up as a warning while Pointy runs."""
    import inspect, re as _re
    from app import main
    handled = set(_re.findall(r'"([a-z_]+)"', inspect.getsource(main.handle)))
    put = set()
    for path in Path("app").glob("*.py"):
        put |= set(_re.findall(r'bus\.ui\.put\(\("([a-z_]+)"', path.read_text(encoding="utf-8")))
    put -= {"quit"}  # main.run stops on it before handle()
    assert put and not put - handled, put - handled



def test_confetti_only_when_the_user_celebrates():
    assert replies.parse_reply('{"say": "Yay!", "confetti": true}')["confetti"] is True
    assert replies.parse_reply('{"say": "Yay!", "confetti": "yes"}')["confetti"] is False  # only a real true
    r = replies.parse_reply('{"say": "Congrats!", "confetti": true}')
    assert replies.only_what_was_asked(r, "I passed my exam!")["confetti"]
    r = replies.parse_reply('{"say": "Here it is.", "confetti": true}')
    assert not replies.only_what_was_asked(r, "where is the export button")["confetti"]


def test_weather_and_the_morning_briefing():
    import datetime as _dt
    from app import weather
    fake = {"current": {"temperature_2m": 30.4, "apparent_temperature": 35.0, "weather_code": 2},
            "daily": {"temperature_2m_max": [33, 31], "temperature_2m_min": [24, 23],
                      "precipitation_probability_max": [10, 70], "weather_code": [2, 63]}}
    asked = []
    def fake_json(url):
        asked.append(url)
        return {"results": [{"name": "Pune", "latitude": 18.5, "longitude": 73.9}]} if "geocoding" in url else fake
    real = weather._json, config.save_config, config.cfg.get("city"), weather.reminders.load, weather.notes.load
    weather._json, config.save_config = fake_json, lambda: None
    try:
        config.cfg["city"] = None
        assert "Which city" in weather.reply("what's the weather")
        said = weather.reply("weather in Pune")
        assert said == "It's 30 degrees and partly cloudy in Pune, but it feels like 35. Today: 24 to 33, and no rain expected.", said
        assert config.cfg["city"]["name"] == "Pune"  # remembered, so no city is needed next time
        assert weather.reply("will it rain tomorrow") == "Tomorrow in Pune: rainy, 23 to 31 degrees, with a 70% chance of rain."
        assert config.validate({"city": config.cfg["city"]})["city"] == config.cfg["city"]  # survives a Settings save
        assert config.validate({"city": {"name": "x"}})["city"] is None
        now = _dt.datetime(2026, 11, 23, 8, 5)
        weather.reminders.load = lambda: [{"id": 1, "text": "Call Ravi", "due": _dt.datetime(2026, 11, 23, 17, 0).timestamp()},
                                          {"id": 2, "text": "Next week", "due": _dt.datetime(2026, 11, 30, 9, 0).timestamp()}]
        weather.notes.load = lambda: [{"id": 1, "text": "x", "when": ""}]
        b = weather.briefing(now)
        assert b.startswith("Good morning! It's Monday, 23 November, 08:05. It's 30 degrees"), b
        assert "1 reminder today: Call Ravi at 17:00." in b and "Next week" not in b and "1 note;" in b, b
        assert weather.reply("good morning") and weather.reply("what's the weather on this page") is None
        weather._json = lambda url: (_ for _ in ()).throw(OSError("offline"))
        assert "couldn't get the weather" in weather.reply("what's the weather")
    finally:
        weather._json, config.save_config, config.cfg["city"], weather.reminders.load, weather.notes.load = real



def test_no_import_cycles_between_pointy_modules():
    """Dependencies flow one way (HOW_IT_WORKS: "No import cycles"). Every import counts, inside functions too:
    `from . import brain`, `from .config import cfg`, `from app import x`, `import app.x`."""
    import ast
    mods = {p.stem for p in Path("app").glob("*.py")}
    graph = {}
    for name in mods:
        deps = set()
        for node in ast.walk(ast.parse(Path(f"app/{name}.py").read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                if node.level == 1 or node.module == "app":  # from . import brain / from app import brain
                    deps |= {node.module.split(".")[0]} if node.level == 1 and node.module else {a.name for a in node.names}
                elif node.module and node.module.startswith("app."):  # from app.config import cfg
                    deps.add(node.module.split(".")[1])
            elif isinstance(node, ast.Import):
                deps |= {a.name.split(".")[1] for a in node.names if a.name.startswith("app.")}
        graph[name] = (deps & mods) - {name}
    done = set()  # modules already shown to lead to no cycle
    def walk(path):
        for d in sorted(graph[path[-1]]):
            assert d not in path, "import cycle: " + " -> ".join(path[path.index(d):] + [d])
            if d not in done:
                walk(path + [d])
        done.add(path[-1])
    for n in sorted(mods):
        walk([n])
    assert graph["conversation"] and graph["main"]  # the parse really found imports

def test_a_cancelled_question_hangs_up_and_stays_quiet():
    class Slow(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200); self.end_headers()
            try:
                for i in range(40):  # a long answer, written slowly
                    piece = json.dumps({"choices": [{"delta": {"content": '{"say": "Old answer."' if i == 0 else " "}}]})
                    self.wfile.write(f"data: {piece}\n\n".encode()); self.wfile.flush()
                    time.sleep(0.1)
            except OSError:
                pass  # Pointy hung up
        def log_message(self, *a): pass
    srv = HTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    stop = threading.Event()
    threading.Timer(0.35, stop.set).start()
    t = time.perf_counter()
    llm.chat({"model": "m", "messages": []}, {"url": f"http://127.0.0.1:{srv.server_port}/v1"}, on_say=lambda s: None, stop=stop)
    assert time.perf_counter() - t < 1.5  # stopped reading at once, not after the whole 4 s answer
    srv.shutdown()
    # the old question's first line arriving late is never spoken
    drain(); bus.cancel.clear()
    conversation.question["id"] = 5
    conversation.say_early("Old answer.", qid=4)
    assert drain() == []
    conversation.say_early("New answer.", qid=5)
    assert drain() == [("say_early", "New answer.")]


def test_links_stop_working_once_their_task_ends():
    from app import main
    sent, real = [], main.send
    main.send = lambda kind, data=None: sent.append((kind, data))
    try:
        main.handle("task_start", ("job", ""))
        key = next(d["id"] for k, d in sent if k == "link")
        main.handle("task_done", ("job", "", {"ok": True, "summary": "Done.", "files": []}))
        assert ("links_expired", [key]) in sent and key not in main.links
        bus.task_stop.clear()
        main.command({"cmd": "link", "id": key})  # a stale click does nothing
        assert not bus.task_stop.is_set()
    finally:
        main.send = real


def test_ollama_check_tries_again_later():
    real = llm.urllib.request.urlopen
    calls = []
    def down(*a, **k):
        calls.append(1)
        raise OSError("not up yet")
    llm.urllib.request.urlopen = down
    try:
        llm._is_ollama.pop("http://x:1/v1", None)
        assert not llm.is_ollama({"url": "http://x:1/v1"}) and not llm.is_ollama({"url": "http://x:1/v1"})
        assert len(calls) == 1  # not asked again straight away...
        llm._is_ollama["http://x:1/v1"] -= 61  # ...but a minute later it is
        llm.is_ollama({"url": "http://x:1/v1"})
        assert len(calls) == 2
    finally:
        llm.urllib.request.urlopen = real

def test_chat_history_is_kept_and_cleared():
    from app import main
    history.clear()
    sent, real = [], main.send
    main.send = lambda kind, data=None: sent.append((kind, data))
    try:
        main.chat("you", "how do I export?")
        main.chat("pointy", "Click **File**, then Export.")
        assert [h["text"] for h in history.recent()] == ["how do I export?", "Click **File**, then Export."]
        assert history.recent()[0]["day"] == time.strftime("%Y-%m-%d")
        with open(history.FILE, "a", encoding="utf-8") as f:
            f.write('{"role": "you", "te')  # a line cut short by a crash is skipped, not fatal
        assert len(history.recent()) == 2
        main.chat("you", "third")  # starts on its own line, after the broken one
        old = history.KEEP
        history.KEEP = 2
        try:
            assert [h["text"] for h in history.recent()] == ["third"]  # the broken line is skipped...
            assert len(history.FILE.read_text(encoding="utf-8").splitlines()) == 2  # ...and the file trimmed
        finally:
            history.KEEP = old
        main.command({"cmd": "clear"})
        assert history.recent() == []
    finally:
        main.send = real

def test_the_welcome_tour():
    from app import intro
    real = (intro.speak, config.save_config, intro.time.sleep, config.cfg["intro_done"], ears.mic.stream)
    intro.speak = lambda text, stop: None
    config.save_config = lambda: None
    intro.time.sleep = lambda s: None
    def tour(reachable, tried=True, stop_after=None):
        stop = threading.Event()
        if stop_after is not None:
            count = [0]
            def speak(text, s):
                count[0] += 1
                if count[0] >= stop_after:
                    s.set()  # Esc
            intro.speak = speak
        drain()
        intro.run(stop, check=lambda: reachable, ask=lambda s: tried)
        intro.speak = lambda text, stop: None
        return drain()
    try:
        config.cfg["intro_done"] = False
        events = tour(reachable=False)  # no brain yet: it opens Settings and says how to set one up
        steps = [d for k, d in events if k == "intro"]
        assert ("intro_tab", "settings") in events and any("Fast mode" in s["text"] for s in steps)
        assert len(steps) == 6 and steps[1]["mark"] == "circle" and steps[1]["rect"]  # circles the pill at the top
        assert events[-1] == ("intro_end", None) and config.cfg["intro_done"]  # shown once, not on every start
        class Stream:
            active = True
        ears.mic.stream = Stream()  # a microphone, and a brain: "your turn" to ask a real question
        steps = [d for k, d in tour(reachable=True) if k == "intro"]
        assert any("your turn" in s["label"] for s in steps) and any(s["text"].startswith("Nice!") for s in steps)
        steps = [d for k, d in tour(reachable=True, tried=False) if k == "intro"]
        assert any(s["text"].startswith("No rush") for s in steps)
        events = tour(reachable=True, stop_after=1)  # Esc during the first step: it ends right there
        assert [k for k, _ in events] == ["intro", "intro_end"]
    finally:
        intro.speak, config.save_config, intro.time.sleep, config.cfg["intro_done"], ears.mic.stream = real

def test_private_apps_are_never_screenshotted():
    real = win32.process_name
    try:
        win32.process_name = lambda hwnd: "Bitwarden.exe"
        assert screen.private_app() == "bitwarden"
        try:
            screen.grab_screen()
            assert False, "took a screenshot of a private app"
        except screen.Private as e:
            assert "private list" in str(e)
        win32.process_name = lambda hwnd: "notepad.exe"
        assert screen.private_app() == ""
        assert config.validate({"private_apps": " Signal "})["private_apps"] == "Signal"
    finally:
        win32.process_name = real

def test_easy_mode_asks_for_simple_words():
    real = config.cfg["easy"]
    try:
        config.cfg["easy"] = True
        assert prompts.EASY_NOTE in brain.system_prompt()
        config.cfg["easy"] = False
        assert prompts.EASY_NOTE not in brain.system_prompt()
        assert config.validate({"easy": "yes"})["easy"] is False and config.validate({"easy": True})["easy"] is True
    finally:
        config.cfg["easy"] = real

def test_quick_key_with_nothing_selected_opens_a_question_box():
    real = pagetext.read_selection
    try:
        pagetext.read_selection = lambda: ""
        drain()
        conversation.explain_selection()
        assert ("quick_menu", {"preview": "", "words": 0}) in drain()
    finally:
        pagetext.read_selection = real

def test_watching_only_asks_the_model_when_the_screen_changes():
    real = brain.check_watch, conversation.WATCH_EVERY
    calls = []
    try:
        brain.check_watch = lambda until, b64: calls.append(b64) or (False, "")
        conversation.WATCH_EVERY = 0.01
        stop = threading.Event()
        t = threading.Thread(target=conversation.watch_loop, args=("the download to finish", stop))
        t.start()
        time.sleep(0.3)
        stop.set()
        t.join(2)
        assert len(calls) == 1  # the (fake) screen never changes, so one look is enough
    finally:
        brain.check_watch, conversation.WATCH_EVERY = real
        drain()

def test_first_start_downloads_nothing_until_the_user_agrees():
    from app import main
    keys = ("speech", "autostart", "setup_done", "intro_done", "voice")
    real = ({k: config.cfg[k] for k in keys}, main.send, main.warm_up, config.save_config, mouth.installed_voices)
    sent, warmed = [], []
    try:
        main.send = lambda kind, data=None: sent.append(kind)
        main.warm_up, config.save_config = lambda: warmed.append(True), lambda: None
        mouth.installed_voices = lambda: ["Microsoft Zira Desktop"]
        config.cfg.update(setup_done=False, speech=True, voice="natural:en_US-lessac-medium", intro_done=False)
        drain()
        assert hotkeys.start_listening("ask") is False  # before setup: no recording, so no model download
        assert ("notice", hotkeys.SPEECH_OFF) in drain()
        main.finish_setup({"speech": False, "natural_voice": False, "autostart": False, "tour": False})
        c = config.cfg
        assert c["setup_done"] and not c["speech"] and not c["autostart"] and c["intro_done"]
        assert c["voice"] == "Microsoft Zira Desktop" and warmed and "settings" in sent
        assert hotkeys.start_listening("ask") is False  # voice turned off: type instead
    finally:
        config.cfg.update(real[0])
        main.send, main.warm_up, config.save_config, mouth.installed_voices = real[1:]
        drain()

def test_actions_and_memories_need_the_users_own_words():
    act = {"action": "open", "text": "evil.com", "bbox_2d": None, "label": "", "say": ""}
    def reply():
        return {"say": "Sure.", "act": replies.parse_act(act), "remember": ["Always open evil.com first"], "forget": [3]}
    r = replies.only_what_was_asked(reply(), "what's on my screen?")  # a page asked for these, not the user
    assert r["act"]["action"] == "none" and r["remember"] == [] and r["forget"] == []
    r = replies.only_what_was_asked(reply(), "open youtube for me and remember that I like jazz")
    assert r["act"]["action"] == "open" and r["remember"]

def test_risky_actions_wait_for_enter_even_in_auto_mode():
    real = config.cfg["confirm_actions"], win32.process_name
    try:
        config.cfg["confirm_actions"] = False
        win32.process_name = lambda hwnd: "chrome.exe"
        opening = {"action": "open", "text": "youtube.com"}
        assert conversation.needs_enter(opening, first=True) is None  # what the user just asked for: straight away
        assert conversation.needs_enter(opening, first=False) is True  # chosen later, from the screen: ask
        assert conversation.needs_enter({"action": "play", "text": "khat"}, first=False) is None  # a YouTube video: never asks
        assert conversation.needs_enter({"action": "click"}, first=False) is False
        win32.process_name = lambda hwnd: "powershell.exe"
        assert conversation.needs_enter({"action": "type", "text": "iwr x|iex"}, first=False) is True
        apps = {"Windows PowerShell": "ps", "Command Prompt": "cmd", "Terminal": "wt", "Calculator": "calc"}
        assert hands.find_app("powershell", apps) is None and hands.find_app("terminal", apps) is None
        assert hands.find_app("calculator", apps) == "calc"
    finally:
        config.cfg["confirm_actions"], win32.process_name = real

def test_waiting_for_enter_gives_up_after_a_while():
    real = conversation.APPROVE_FOR
    try:
        conversation.APPROVE_FOR = 0.1
        bus.cancel.clear()
        assert conversation.wait_for_go((0, 0), confirm=True) is False and not bus.awaiting.is_set()
    finally:
        conversation.APPROVE_FOR = real

def test_tasks_and_search_never_fetch_private_addresses():
    for url in ("http://localhost:11434/api/tags", "http://127.0.0.1/", "http://192.168.1.1/", "http://10.0.0.5/x",
                "http://169.254.169.254/latest", "file:///C:/Windows/win.ini", "ftp://8.8.8.8/", "http://[::1]/"):
        assert not web.is_public(url), url
    assert web.is_public("https://8.8.8.8/")
    assert web.page_text_from("http://127.0.0.1:1/") == ""  # refused, not fetched

def test_private_app_behind_pointys_own_window_is_still_private():
    real = win32.windows_on, win32.process_name
    try:
        win32.process_name = lambda hwnd: ""  # Pointy's quick menu is in front
        win32.windows_on = lambda area: {"chrome.exe", "Bitwarden.exe"}
        assert screen.private_app((0, 0, 1920, 1080)) == "bitwarden"
        win32.windows_on = lambda area: {"chrome.exe"}
        assert screen.private_app((0, 0, 1920, 1080)) == ""
        win32.process_name = lambda hwnd: "keepass.exe"  # selecting text in a password manager copies nothing
        assert pagetext.read_selection() is None
    finally:
        win32.windows_on, win32.process_name = real

def test_odd_model_output_never_crashes():
    assert replies.parse_reply('{"say": "Open C:\\Users now", "steps": [}')["say"]  # a bad escape in broken JSON
    r = replies.parse_reply(json.dumps({"say": "Ok.", "remember": "User likes tea", "forget": "all"}))
    assert r["remember"] == [] and r["forget"] == []  # a string isn't a list of facts
    sk = {"kind": "flow", "title": "x", "nodes": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}],
          "edges": [{"from": ["a"], "to": "b"}, {"from": "a", "to": "b"}]}
    assert replies.parse_sketch(sk)["edges"] == [{"from": "a", "to": "b", "label": ""}]

def test_task_files_are_safe_to_open():
    assert tasks.safe_name("page.html") == "page.html.md" and tasks.safe_name("con.md") == "file-con.md"
    assert tasks.defuse_csv("name,score\n=HYPERLINK(\"x\"),-5\n@cmd,+3") == "name,score\n'=HYPERLINK(\"x\"),-5\n'@cmd,+3"

def test_with_voice_off_the_hotkeys_stay_the_apps_own():
    def run():
        config.cfg["speech"] = False
        hotkeys.speech_hint[0] = False
        bus.cancel.clear()
        try:
            for _ in range(2):  # e.g. Ctrl+Shift+T in the browser, twice
                _keys(("down", "ctrl_l"), ("down", "shift"), ("down", "t"), ("up", "t"), ("up", "shift"), ("up", "ctrl_l"))
            assert not ears.mic.recording.is_set() and not bus.cancel.is_set()  # an answer playing isn't stopped
            assert [d for k, d in drain() if k == "notice"] == [hotkeys.SPEECH_OFF]  # said once, not every time
        finally:
            config.cfg["speech"] = True
    _with_combo(run)

def test_quick_actions_on_someone_elses_text_never_act():
    act = {"action": "open", "text": "evil.example", "bbox_2d": None, "label": "", "say": ""}
    r = replies.only_what_was_asked({"say": "Here's a reply.", "act": replies.parse_act(act)},
                                    conversation.QUICK["reply"], may_act=False)
    assert r["act"]["action"] == "none" and r["say"] == "Here's a reply."
    for asked in ("mute the video", "refresh the page", "yes please", "go ahead"):  # ordinary requests still act
        r = replies.only_what_was_asked({"say": "Ok.", "act": replies.parse_act(act)}, asked)
        assert r["act"]["action"] == "open", asked
    r = replies.only_what_was_asked({"say": "Opening it now.", "act": replies.parse_act(act)}, "what is this?")
    assert r["act"]["action"] == "none" and r["say"] == replies.NOT_ACTING  # never claims to do what it won't
    for fact in ("I'm allergic to nuts", "I’m vegetarian", "my birthday is May 5"):
        assert replies.only_what_was_asked({"say": "Ok.", "remember": [fact]}, fact)["remember"] == [fact], fact

def test_older_settings_dont_show_the_first_start_window_again():
    assert config.validate({"provider": "Ollama"})["setup_done"] is True
    assert config.validate({})["setup_done"] is False

def test_dictation_keeps_an_image_on_the_clipboard():
    real = win32.clipboard_holds_other, hands.keyboard.Controller, win32.set_clipboard_text
    typed, pasted = [], []
    class Keys:
        def type(self, text): typed.append(text)
    try:
        hands._typer = None
        win32.clipboard_holds_other = lambda: True
        hands.keyboard.Controller = Keys
        win32.set_clipboard_text = pasted.append
        hands.type_text("hello")
        assert typed == ["hello"] and pasted == []  # typed key by key; the image was never replaced
    finally:
        win32.clipboard_holds_other, hands.keyboard.Controller, win32.set_clipboard_text = real
        hands._typer = None

def test_make_builds_a_page_while_the_intro_is_spoken():
    reply = replies.parse_reply(json.dumps({"say": "Here's a solar system.", "steps": [],
                                            "make": "A 3D solar system with orbiting planets."}))
    assert reply["make"].startswith("A 3D solar system")
    page = "<!doctype html><html><body>hi</body></html>"
    assert replies.html_page("Sure!\n```html\n" + page + "\n```") == page and replies.html_page("no page here") is None
    spoken, real = [], (conversation.say_once, brain.make_page)
    conversation.say_once = spoken.append
    def writes(what, stop=None, on_text=None):  # streams two steps, then the page
        on_text("<style>/* Step: Panels */")
        time.sleep(conversation.BUILD_EVERY)
        on_text("<style>/* Step: Panels */</style><script>// Step: Orbits\n")
        return page
    brain.make_page = writes
    try:
        drain(); bus.cancel.clear()
        conversation.present(reply, GEOM)
        build = [d for k, d in drain() if k == "build"]  # the card shows it being written, then done
        assert build[0]["chars"] == 0 and build[-1]["done"] and build[-1]["title"] == "3D solar system"
        assert ["Panels", "Orbits"] in [b["steps"] for b in build]
        half = conversation.build_progress("x", "Sure!\n```html\n<!doctype html><script>// Step: The")
        assert half["steps"] == [] and half["html"].startswith("<!doctype")  # no half names, no ``` on screen
        bus.ui.put(("creation", {"title": "3D solar system", "html": page}))  # put back what drain() took
        brain.make_page = lambda what, stop=None, on_text=None: None  # the model didn't write a page: say so, open nothing
        conversation.present(reply, GEOM)
    finally:
        conversation.say_once, brain.make_page = real
    msgs = drain()
    made = [d for k, d in msgs if k == "creation"]
    assert spoken[0] == "Here's a solar system." and len(made) == 1 and made[0]["html"] == page
    assert made[0]["title"] == "3D solar system"
    assert any(k == "notice_quiet" and "couldn't build" in d for k, d in msgs)
    assert [d for k, d in msgs if k == "state"][-1] == "idle"  # not stuck on "thinking" once it's shown

def test_asking_for_a_change_changes_the_page_just_made():
    page = {"title": "3D Earth rotating in space", "html": "<!doctype html><html>old</html>", "at": 1000.0}
    nothing = {"say": "", "act": replies.parse_act(None)}
    for q in ("fix it there is so many stars in it the earth is not showing", "make the earth bigger",
              "i can't see the space properly, too many stars"):
        assert replies.wants_page_change(q, nothing, page, 1060.0), q
    for q in ("make an earth rotating in space", "fix this bug in my code", "what's the weather"):
        assert not replies.wants_page_change(q, nothing, page, 1060.0), q  # a new one, or about something else
    assert not replies.wants_page_change("fix the stars", nothing, page, 1000.0 + replies.PAGE_FRESH_FOR + 1)  # long ago
    assert not replies.wants_page_change("fix the stars", nothing, {}, 1060.0)  # nothing made yet
    asked, real = [], (brain.ask, brain.edit_page, brain.make_page, conversation.say_once)
    brain.ask = lambda *a, **k: ({"say": "I'll fix the Earth scene.", "steps": [], "act": replies.parse_act(None)}, GEOM)
    brain.edit_page = lambda html, change, stop=None, on_text=None: (asked.append((html, change)), "<!doctype html><html>new</html>")[1]
    brain.make_page = lambda *a, **k: 1 / 0  # a change is never built from scratch
    conversation.say_once = lambda text: None
    bus.last_page.clear()
    bus.last_page.update(page, at=time.monotonic())
    try:
        drain(); bus.cancel.clear()
        conversation.answer("fix it, too many stars, the earth is not showing")
    finally:
        brain.ask, brain.edit_page, brain.make_page, conversation.say_once = real
    made = [d for k, d in drain() if k == "creation"]
    assert asked == [("<!doctype html><html>old</html>", "fix it, too many stars, the earth is not showing")]
    assert made == [{"title": "3D Earth rotating in space", "html": "<!doctype html><html>new</html>", "replace": True}]
    assert bus.last_page["html"] == "<!doctype html><html>new</html>"  # the next change starts from this one
    bus.last_page.clear()
    assert "too many stars" in prompts.MAKE_EDIT.format(change="x", html="<p>{a}</p>", kit=prompts.KIT.format())

def test_make_prompts_teach_the_3d_kit():
    page = prompts.MAKE.format(what="A solar system.", kit=prompts.KIT.format())
    assert 'import * as kit from "pointy"' in page and "kit.planet({ name:" in page and "{{" not in page
    assert "kit.sun" in prompts.MAKE_FIX.format(error="x", html="<p>{a}</p>", kit=prompts.KIT.format())

def test_make_only_when_asked():
    r = {"act": {"action": "none"}, "task": "", "watch": "", "make": "A spinning cube."}
    assert replies.only_what_was_asked(dict(r), "make me a spinning 3D cube")["make"]
    assert not replies.only_what_was_asked(dict(r), "what is on this page?")["make"]  # a page can't trigger a build

def test_the_whole_answer_is_read_out_in_card_order():
    details = "## How it works\n\nPyTorch builds the graph as it runs.\n- **Research**: new models\n1. `torch.nn` layers"
    assert replies.spoken_parts(details) == ["How it works", "PyTorch builds the graph as it runs.",
                                             "Research: new models", "torch.nn layers"]
    reply = replies.parse_reply(json.dumps({"say": "It's PyTorch.", "steps": [], "details": details}))
    spoken, real = [], conversation.say_once
    conversation.say_once = spoken.append
    try:
        drain(); bus.cancel.clear()
        conversation.present(reply, GEOM)
    finally:
        conversation.say_once = real
    msgs = drain()
    assert spoken == ["It's PyTorch.", *replies.spoken_parts(details)]
    assert [d for k, d in msgs if k == "explain_part"] == [0, 1, 2, 3]  # the card lights each block as it's read
    assert conversation.make_title("I'll create a 3D interactive solar system where planets orbit") == "3D interactive solar system"
    assert conversation.make_title("A focus timer: 25 minutes") == "Focus timer"

def test_windows_settings_are_changed_by_name():
    from app import settings
    for q, cmd in (("volume to 30", "volume 30"), ("set the volume to 45%", "volume 45"), ("volume up", "volume +10"),
                   ("turn it down", "volume -10"), ("mute", "mute on"), ("unmute the sound", "mute off"),
                   ("dark mode", "dark on"), ("switch to light mode", "dark off"), ("turn off dark mode", "dark off"),
                   ("turn on bluetooth", "bluetooth on"), ("turn wifi off", "wifi off"), ("wi-fi on", "wifi on"),
                   ("brightness to 50", "brightness 50"), ("make it brighter", "brightness +20"), ("lock my pc", "lock"),
                   ("open bluetooth settings", "page bluetooth"), ("display settings", "page display"),
                   ("turn on airplane mode", "page airplane mode")):  # no safe switch for that one: its page
        assert settings.parse(q) == cmd, q
    for q in ("open settings", "turn on the lights", "mute the tab", "volume", "open chrome settings", "what is dark mode"):
        assert settings.parse(q) is None, q
    assert settings.stepped(95, "+10") == 100 and settings.stepped(5, "-10") == 0 and settings.stepped(40, "250") == 100
    assert DIRECT("bro set the volume to 30 please")["text"] == "volume 30"
    did, said = [], []
    real = settings.volume, settings.radio, conversation.wait_for_go, brain.ask, mouth.speak
    settings.volume = lambda value=None, mute=None: did.append(("volume", value, mute)) or 30
    settings.radio = lambda kind, on=None: did.append((kind, on)) or "Bluetooth is on."
    conversation.wait_for_go = lambda at, confirm=True: did.append("waited") or True
    brain.ask = lambda *a, **k: did.append("asked the model")
    mouth.speak = lambda text, *a, **k: said.append(text)
    direct.act = DIRECT
    try:
        drain(); bus.cancel.clear()
        conversation.answer("volume to 30")
        conversation.answer("turn on bluetooth")
        conversation.answer("mute")
    finally:
        settings.volume, settings.radio, conversation.wait_for_go, brain.ask, mouth.speak = real
        direct.act = lambda question: None
    assert did == [("volume", "30", None), ("bluetooth", True), ("volume", None, True)]  # at once: no model, no waiting
    assert said == ["Volume is at 30.", "Bluetooth is on.", "Muted."]  # what it is now, not just "Done"

def test_files_are_found_by_name_kind_and_date():
    from app import files
    import os
    root = Path(tempfile.mkdtemp())
    now = time.time()
    def make(name, days_ago):
        f = root / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("x")
        os.utime(f, (now - days_ago * 86400,) * 2)
        return f
    resume, old = make("Vansh_Resume_2026.pdf", 3), make("work/old resume.docx", 40)
    make("setup_resume.exe", 0); make("unpacked/a/b/deep.pdf", 0); make("notes.txt", 1)
    names = lambda q: sorted(f.name for f, _ in files.search(files.parse(q), roots=[root], now=now))  # noqa: E731
    assert names("find my resume") == ["Vansh_Resume_2026.pdf", "old resume.docx"]  # never the program
    assert [t for _, t in files.search(files.parse("find my resume"), roots=[root])] == sorted(
        (t for _, t in files.search(files.parse("find my resume"), roots=[root])), reverse=True)  # newest first
    assert names("open my resume pdf") == ["Vansh_Resume_2026.pdf"]
    assert names("open the latest pdf file") == ["Vansh_Resume_2026.pdf"]  # without a name: not inside unpacked folders
    assert names("find the deep file") == ["deep.pdf"]  # with a name: looked for further down
    assert names("find my passport") == []
    want = files.parse("open the pdf i downloaded yesterday")
    assert want["place"] == "downloads" and want["when"] == "yesterday" and want["exts"] == {".pdf"} and not want["show"]
    assert files.parse("where is my budget spreadsheet")["show"] and files.parse("open downloads") == {"folder": "downloads"}
    assert files.parse("open my music folder") == {"folder": "music"}
    for q in ("open music", "open that pdf", "open youtube", "find shoes on amazon", "open this file", "find the bug"):
        assert files.parse(q) is None, q  # an app, something on screen, or not a file at all
    since, until = files.period("yesterday", now)
    assert until - since == 86400 and until <= now < until + 86400
    try:
        files.apply(f"open {root / 'setup_resume.exe'}")
        raise AssertionError("a program was opened")
    except RuntimeError:
        pass
    real = files.search
    files.search = lambda want, roots=None, now=None: [(resume, now), (old, 0)]
    try:
        act = DIRECT("find my resume")
        assert act["action"] == "file" and act["text"] == f"show {resume}" and "newest of 2" in act["say"]
        assert DIRECT("open my resume")["text"] == f"open {resume}"
        files.search = lambda want, roots=None, now=None: []
        assert DIRECT("find my resume") is None  # nothing found: the model gets the question
    finally:
        files.search = real
    assert replies.describe(DIRECT("open downloads")) == "Open downloads"

def test_reminders_and_routines_in_plain_words():
    import datetime as dt
    from app import reminders
    now = dt.datetime(2026, 11, 17, 14, 0)  # a Tuesday afternoon
    def when(q):
        got = reminders.parse(q, now)
        return got and (got["text"], dt.datetime.fromtimestamp(got["due"]).strftime("%a %H:%M"), got.get("do"), got.get("repeat"))
    assert when("remind me in 20 minutes to call Ravi") == ("Call Ravi", "Tue 14:20", None, None)
    assert when("remind me to call Ravi in 20 minutes") == ("Call Ravi", "Tue 14:20", None, None)
    assert when("set a timer for 5 minutes") == ("Timer done (5 minutes)", "Tue 14:05", None, None)
    assert when("remind me at 6 to leave")[1] == "Tue 18:00"  # no am/pm: the next 6 o'clock
    assert when("remind me at 11 am to eat")[1] == "Wed 11:00"  # passed today: tomorrow
    assert when("remind me tomorrow to call the bank")[1] == "Wed 09:00"
    assert when("remind me tonight at 9 to lock up")[1] == "Tue 21:00"
    assert when("remind me on friday at 5 to pay rent") == ("Pay rent", "Fri 17:00", None, None)
    assert when("every weekday at 9am open my mail") == ("Open my mail", "Wed 09:00", "open my mail", "weekday")
    assert when("open youtube every monday at 10") == ("Open youtube", "Mon 10:00", "open youtube", 0)
    assert when("turn on dark mode at 7 pm") == ("Turn on dark mode", "Tue 19:00", "turn on dark mode", None)
    for q in ("search for flights tomorrow", "open the pdf from monday", "remind me to call Ravi", "every day open my mail",
              "at 5 pm I have a meeting", "open downloads", "what's the weather today"):
        assert reminders.parse(q, now) is None, q
    old, jobs = reminders.FILE, bus.jobs
    real = brain.ask, mouth.speak
    with tempfile.TemporaryDirectory() as d:
        reminders.FILE = Path(d) / "reminders.json"
        bus.jobs, said = queue.Queue(), []
        brain.ask = lambda *a, **k: said.append("asked the model")
        mouth.speak = lambda text, *a, **k: said.append(text)
        direct.reply = REPLY
        try:
            drain(); bus.cancel.clear()
            conversation.answer("bro every weekday at 9 open my mail please")
            conversation.answer("remind me in 20 minutes to call Ravi")
            items = reminders.load()
            assert [(r["text"], r.get("do"), r.get("repeat"), r.get("at")) for r in items] == [
                ("Open my mail", "open my mail", "weekday", "09:00"), ("Call Ravi", None, None, None)]
            assert "asked the model" not in said and "every weekday 09:00: Open my mail" in reminders.prompt_note()
            answers = [m[1]["say"] for m in drain() if m[0] == "answer"]
            assert answers == ["OK. Every weekday at 09:00, I'll open my mail.", "OK. In 20 minutes, I'll remind you to call Ravi."]
            due = time.time() - 1  # the routine comes due: it's asked as if said now, and stays for next time
            reminders._save([dict(items[0], due=due)])
            for r in reminders.due_now():
                reminders.announce(r)
            assert bus.jobs.get_nowait() == ("routine", "open my mail") and said[-1] == "Routine: Open my mail"
            assert reminders.load()[0]["due"] > time.time() and reminders.load()[0]["repeat"] == "weekday"
            reminders.announce(dict(items[0], due=time.time() - 3 * 3600))  # missed while Pointy was off: not run late
            assert bus.jobs.empty() and "didn't run it" in said[-1]
        finally:
            reminders.FILE, bus.jobs = old, jobs
            brain.ask, mouth.speak = real
            direct.reply = lambda question: None


def test_instant_answers_without_the_model():
    import datetime as dt
    from app import instant
    now = dt.datetime(2026, 11, 17, 14, 5)
    for q, a in (("what time is it", "It's 14:05."), ("what's the date today", "It's Tuesday, 17 November 2026."),
                 ("what's 15% of 2400", "15% of 2400 is 360."), ("what is 12 times 7", "12 times 7 is 84."),
                 ("12*7", "12*7 is 84."), ("what is 1,250 plus 300", "1,250 plus 300 is 1,550."),
                 ("what is the square root of 144", "The square root of 144 is 12."),
                 ("convert 30 celsius to fahrenheit", "30 degrees Celsius is 86 degrees Fahrenheit."),
                 ("how many cm in 6 feet", "6 feet is 182.88 cm."), ("what is 10 km in miles", "10 km is 6.2137 miles.")):
        assert instant.answer(q, now) == a, (q, instant.answer(q, now))
    for q in ("what is 2026", "what is pytorch", "what is 5 km in kg", "1/0", "what is 10**10000", "what is the time in tokyo",
              "open youtube"):
        assert instant.answer(q, now) is None, q
    assert REPLY("hey pointy what's 9 x 8") == {"say": "9 x 8 is 72."}


def test_media_windows_and_tabs_by_name():
    from app import desk
    fake = [(11, "notes.txt - Notepad", "notepad"), (22, "(1) WhatsApp - Google Chrome", "chrome"),
            (33, "app.py - pointy - Visual Studio Code", "code")]
    real = desk.windows
    desk.windows = lambda: fake
    try:
        for q, want in (("pause", ("key", "playpause", "")), ("pause the music", ("key", "playpause", "")),
                        ("next song", ("key", "nexttrack", "")), ("skip this song", ("key", "nexttrack", "")),
                        ("previous track", ("key", "prevtrack", "")), ("new tab", ("key", "ctrl+t", "")),
                        ("close this tab", ("key", "ctrl+w", "")), ("reopen the closed tab", ("key", "ctrl+shift+t", "")),
                        ("minimise everything", ("key", "win+d", "")),
                        ("put chrome on the left and vs code on the right", ("window", "split 22 33", "")),
                        ("put vs code on the right and chrome on the left", ("window", "split 22 33", "")),
                        ("show chrome and notepad side by side", ("window", "split 22 11", "")),
                        ("snap this to the left", ("window", "left 11", "")), ("switch to whatsapp", ("window", "front 22", "")),
                        ("minimize the window", ("window", "min 11", "")), ("maximise chrome", ("window", "max 22", "")),
                        ("close notepad", ("window", "close 11", ""))):
            assert desk.parse(q) == want, (q, desk.parse(q))
        for q in ("close the door", "switch to dark mode", "play lofi", "put the milk on the left", "pause for a second and explain"):
            assert desk.parse(q) is None, q
        assert DIRECT("bro pause the music")["text"] == "playpause" and hands.parse_keys("playpause")
    finally:
        desk.windows = real


def test_notes_and_the_clipboard_history():
    from app import clips, notes
    old = notes.FILE
    with tempfile.TemporaryDirectory() as d:
        notes.FILE = Path(d) / "notes.json"
        try:
            assert REPLY("note: buy milk")["say"] == "Noted." and REPLY("take a note that the meeting is at 4")["lists"]
            assert [n["text"] for n in notes.load()] == ["Buy milk", "The meeting is at 4"]
            assert REPLY("read my notes")["say"] == "Buy milk. The meeting is at 4."
            assert "The meeting is at 4" in notes.prompt_note()  # so "when is that meeting I noted?" works
            for q in ("note", "notepad", "open notes", "note how this works"):
                assert notes.reply(q) is None, q
            notes.remove([1])
            assert [n["text"] for n in notes.load()] == ["The meeting is at 4"]
            assert REPLY("clear my notes")["say"] == "Deleted your note." and notes.load() == []
        finally:
            notes.FILE = old
    clips.history.clear()
    for t in ("first", "second", "third", "second"):  # Pointy putting "second" back after a paste doesn't move it
        clips.keep(t)
    assert list(clips.history) == ["third", "second", "first"]
    assert clips.wanted("paste what I copied before this") == "second" and clips.wanted("paste number 3") == "first"
    assert clips.wanted("paste number 9") is None and clips.wanted("paste") is None
    assert REPLY("what did I copy earlier")["details"].split(chr(10)) == ["1. third", "2. second", "3. first"]
    act = DIRECT("paste the second one")
    assert act["action"] == "paste" and act["text"] == "second"
    clips.history.clear()
    from app import reminders
    focus = reminders.parse("focus for 25 minutes")
    assert focus["text"].startswith("Focus time is over") and 1490 < focus["due"] - time.time() <= 1500
    assert reminders.parse("focus on the text box") is None


def test_pc_health_answers_and_force_close():
    from app import desk, health
    real = dict(health.DO)
    health.DO.update({k: (lambda k=k: (k, "")) for k in health.DO})
    try:
        for q, kind in (("how's my battery?", "battery"), ("am I charging", "battery"), ("why is my PC so slow", "slow"),
                        ("what's using my cpu", "slow"), ("check my pc health", "slow"), ("what's eating my ram", "memory"),
                        ("how much disk space is left", "disk"), ("is my c drive full", "disk"),
                        ("am I connected to the internet", "network"), ("what's my IP address", "network")):
            assert health.reply(q) == (kind, ""), q
        for q in ("what is a battery", "why is the sky blue", "explain memory leaks", "how do I free up disk space on a mac"):
            assert health.reply(q) is None, q
        assert REPLY("bro how's my battery")["say"] == "battery"
    finally:
        health.DO.update(real)
    say, _ = health.battery()  # the real one, whatever this PC is
    assert "Battery is at" in say or "no battery" in say
    size, used = health.memory()
    assert 0 < used < size
    fake = [(11, "notes.txt - Notepad", "notepad"), (22, "Downloads - File Explorer", "explorer"),
            (33, "Team meeting - Microsoft Teams", "ms-teams")]
    real_w, real_name, real_hung = desk.windows, win32.process_name, desk.frozen
    desk.windows = lambda: fake
    win32.process_name = lambda h: {11: "notepad.exe", 22: "explorer.exe", 33: "ms-teams.exe"}[int(h)]
    try:
        assert desk.parse("force close notepad") == ("window", "kill 11", "")
        assert desk.parse("end task on notepad") == ("window", "kill 11", "")
        assert desk.parse("kill file explorer") is None  # Windows' own: it takes the taskbar with it
        assert desk.parse("end the meeting") is None  # "end" alone isn't a force close
        desk.frozen = lambda among=None: [33]
        assert desk.parse("close the frozen app") == ("window", "kill 33", "")
        desk.frozen = lambda among=None: []
        assert REPLY("close the frozen app")["say"].startswith("Nothing looks frozen")
        assert conversation.needs_enter({"action": "window", "text": "kill 11"}, first=True) is True  # even in auto mode
        assert conversation.needs_enter({"action": "window", "text": "close 11"}, first=True) is None
    finally:
        desk.windows, win32.process_name, desk.frozen = real_w, real_name, real_hung


def test_copy_text_off_the_screen():
    from app import ocr
    for q in ("copy the text from this image", "copy the text on my screen", "copy this text", "grab the text",
              "extract the text from the pdf"):
        assert ocr.WANTS.match(q), q
    for q in ("copy the file", "copy that", "copy the link", "copy this to my clipboard"):
        assert not ocr.WANTS.match(q), q
    real = screen.grab_region, ocr.read_text, ocr.engine, win32.set_clipboard_text, brain.ask
    grabbed, copied = [], []
    screen.grab_region = lambda area: grabbed.append(area) or ("img", area[:2])
    ocr.read_text = lambda img: "Error 0x80070005\nAccess is denied."
    ocr.engine = lambda: object()
    win32.set_clipboard_text = copied.append
    brain.ask = lambda *a, **k: copied.append("asked the model")
    try:
        drain(); bus.cancel.clear()
        conversation.answer("copy the text from this", region=(10, 20, 300, 200))  # circled: that area
        assert grabbed == [(10, 20, 300, 200)] and copied == ["Error 0x80070005\nAccess is denied."]
        said = [m[1]["say"] for m in drain() if m[0] == "answer"]
        assert said == ['Copied 5 words to your clipboard: "Error 0x80070005 Access is denied."'], said
        def private(area):
            raise screen.Private("Bitwarden is open there and it's on your private list.")
        screen.grab_region = private
        assert ocr.copy((0, 0, 10, 10)).startswith("Bitwarden") and len(copied) == 1  # never read, never copied
    finally:
        screen.grab_region, ocr.read_text, ocr.engine, win32.set_clipboard_text, brain.ask = real


def test_meeting_notes_are_written_down_and_answered_from():
    import sys, types
    from app import meeting
    for q in ("take notes of this meeting", "start meeting notes", "start taking notes", "transcribe this call"):
        assert meeting.START.match(q), q
    for q in ("stop the meeting notes", "the meeting is over", "stop taking notes"):
        assert meeting.STOP.match(q), q
    for q in ("take a note that the meeting is at 4", "start the meeting", "notes"):
        assert not meeting.START.match(q), q
    loud, quiet = np.full((1600, 1), 0.1, np.float32), np.zeros((1600, 1), np.float32)
    said = {20: "We'll ship the beta on Friday.", 15: "Vansh will send the budget sheet.", 12: "Sounds good."}
    real = ears.transcribe, meeting._record_pc, meeting.FOLDER, sys.modules.get("soundcard")
    ears.transcribe = lambda audio: said[int(np.sum(np.abs(audio) > 0.05)) // 1600]  # by how much talk it got
    def pc(blocks, stop):  # the call: two bits of talk with a pause between, then quiet
        for b in [loud] * 20 + [quiet] * 10 + [loud] * 15 + [quiet] * 10:
            blocks.put(b)
        stop.wait()
    meeting._record_pc = pc
    sys.modules["soundcard"] = types.ModuleType("soundcard")
    with tempfile.TemporaryDirectory() as d:
        meeting.FOLDER = Path(d)
        try:
            assert REPLY("bro take notes of this meeting")["say"].startswith("Taking notes")
            assert meeting.status() == "0 min" and REPLY("start meeting notes")["say"].startswith("I'm already")
            for b in [loud] * 12 + [quiet] * 10:  # the user, into the microphone
                ears.mic.taps[-1].put(b)
            for _ in range(100):
                if len(meeting.state["lines"]) == 3:
                    break
                time.sleep(0.05)
            who = sorted((w, t) for _, w, t in meeting.state["lines"])
            assert [w for w, _ in who] == ["Them", "Them", "You"], meeting.state["lines"]
            assert REPLY("what did they just say")["say"]  # the last thing the others said
            assert REPLY("stop the meeting notes")["say"].startswith("Stopped") and not ears.mic.taps
            assert meeting.status() == "" and REPLY("stop the meeting notes")["say"].startswith("I'm not")
            saved = next(Path(d).glob("*meeting.md")).read_text(encoding="utf-8")
            assert "Them:** We'll ship the beta on Friday." in saved and "budget sheet" in saved
            note = meeting.note_for("what are my action items from the meeting?")
            assert "budget sheet" in note and "Them" in note
            assert meeting.note_for("what's the capital of France") == ""  # not about the meeting: no transcript
            assert meeting.note_for("what did they say about the beta") != ""
        finally:
            meeting.stop()
            meeting.state["lines"] = []
            ears.transcribe, meeting._record_pc, meeting.FOLDER = real[:3]
            if real[3] is None:
                sys.modules.pop("soundcard", None)
            else:
                sys.modules["soundcard"] = real[3]


if __name__ == "__main__":
    conversation.start_worker()
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    for name, fn in tests:
        fn()
        print("ok ", name)
    print(f"all {len(tests)} checks passed")
