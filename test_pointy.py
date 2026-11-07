"""Checks for Pointy's logic. No real model, microphone or screen needed.
Run: .venv\\Scripts\\python test_pointy.py"""
import json, queue, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import numpy as np
from pynput import keyboard

from app import brain, buddy, bus, config, conversation, ears, hands, hotkeys, llm, marks, memory, mouth, pagetext, prompts, replies, screen, sketches, style, tasks, web, win32

GEOM = (-1920, 0, 1920, 1080)  # primary monitor sits to the right of another one
screen.screenshot = lambda: ("ZmFrZQ==", GEOM)  # never touch the real screen
mouth.speak = lambda *a, **k: None
mouth.speak_wait = lambda text: None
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
    def slow_ask(text, past, region=None, on_say=None):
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
    brain.ask = lambda text, past, region=None, on_say=None: (time.sleep(1.5), ({"say": "late", "steps": []}, GEOM))[1]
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
    conversation.wait_for_go = lambda at: True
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

def test_act_loop_stops_when_refused():
    real = hands.perform, conversation.wait_for_go
    did = []
    hands.perform = lambda act, rect: did.append(act)
    conversation.wait_for_go = lambda at: False  # the user pressed Esc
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
        brain.ask = lambda text, past, region=None, on_say=None: ({"say": "Nice to meet you.", "details": "", "steps": [], "act": replies.parse_act(None),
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
    llm.chat = lambda body, s=None, on_say=None: (sent.append(body), '{"say": "That is a button.", "steps": []}')[1]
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
    def fake_ask(text, past, region=None, extra="", reuse_page=False, on_say=None):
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
        config.cfg["web_search"] = False  # switched off in Settings: answer without searching
        calls.clear(); drain()
        conversation.answer("what's the latest python version?")
        assert len(calls) == 1 and not any(k == "sources" for k, _ in drain())
    finally:
        brain.ask, web.search_context, config.cfg["web_search"] = real

def test_small_context_window_trims_page_text_and_retries():
    sizes = []
    def small_server(body, s=None, on_say=None):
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
    import tkinter as tk
    root = tk.Tk(); root.withdraw()
    try:
        sk = sketches.Sketch(root)
        sk.start(replies.parse_sketch({"kind": "bars", "title": "t", "bars": [{"label": "a", "value": 1}, {"label": "b", "value": 2}]}))
        frame = sk.render(time.perf_counter() + 5)
        assert frame.getpixel((frame.width // 2, frame.height - 40))[3] >= 250  # a solid card, no see-through holes
    finally:
        root.destroy()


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
    brain.ask = lambda text, past, region=None, extra="", reuse_page=False, on_say=None: (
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
    llm.chat = lambda body, s=None, on_say=None: (sent.append(body), '{"say": "ok"}')[1]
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
    assert any(k == "notice_quiet" and "couldn't draw" in d for k, d in msgs)

def test_privacy_note():
    assert "stay on this PC" in config.privacy_note("http://localhost:11434/v1")
    assert "unencrypted" in config.privacy_note("http://192.168.1.20:11434/v1")
    assert "api.openai.com" in config.privacy_note("https://api.openai.com/v1")

def test_bubble_is_capped():
    b = buddy.Bubble("word " * 400, "Label")
    assert len(b.lines) <= buddy.Bubble.MAX_LINES and b.words[-1] == "…"
    assert b.size[1] < 400 * style.DPI * style.SS

def test_bubble_flips_at_screen_edges():
    W, H, screen = style.px(400), style.px(300), (1920, 1080)
    _, fx, fy = buddy.layout((300, 300), W, H, True, screen)
    assert (fx, fy) == (False, False)
    _, fx, fy = buddy.layout((1850, 1040), W, H, True, screen)
    assert (fx, fy) == (True, True)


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


if __name__ == "__main__":
    conversation.start_worker()
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    for name, fn in tests:
        fn()
        print("ok ", name)
    print(f"all {len(tests)} checks passed")
