"""Checks for Pointy's logic. No real model, microphone or screen needed.
Run: .venv\\Scripts\\python test_pointy.py"""
import json, queue, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pointy, buddy

GEOM = (-1920, 0, 1920, 1080)  # primary monitor sits to the right of another one
pointy.screenshot = lambda: ("ZmFrZQ==", GEOM)  # never touch the real screen
pointy.speak = lambda *a, **k: None
pointy.speak_wait = lambda text: None
ANSWER = ('Sure! ```json\n{"say": "Here is how to save.", "steps": [{"say": "Click Save.", "mark": "circle", '
          '"label": "Save", "bbox_2d": [450, 950, 550, 1000]}]}\n```')


class Fake(BaseHTTPRequestHandler):
    bodies = []
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Fake.bodies.append(body)
        if any(k in body for k in pointy.OPTIONAL_PARAMS):  # a strict server
            self.send_response(400); self.end_headers(); self.wfile.write(b"unsupported parameter"); return
        out = json.dumps({"choices": [{"message": {"content":
            ANSWER}}]})
        self.send_response(200); self.end_headers(); self.wfile.write(out.encode())
    def log_message(self, *a): pass

srv = HTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=srv.serve_forever, daemon=True).start()
pointy.cfg["url"] = f"http://127.0.0.1:{srv.server_port}/v1"


def drain():
    out = []
    while True:
        try:
            out.append(pointy.ui.get(timeout=0.05))
        except queue.Empty:
            return out


def test_parse_reply():
    p = pointy.parse_reply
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
    assert len(many["steps"]) == pointy.MAX_STEPS
    legacy = p('{"say": "hi", "point_x": 500, "point_y": 500, "label": "Start"}')  # old format still works
    assert legacy["steps"][0]["mark"] == "point" and legacy["steps"][0]["label"] == "Start"

def test_answer_text():
    r = {"say": "Do this.", "steps": [{"say": "Open File."}, {"say": "Click Save."}]}
    assert pointy.answer_text(r) == "Do this.\n1. Open File.\n2. Click Save."
    r = {"say": "Summary.", "details": "- A\n- B", "steps": []}
    assert pointy.answer_text(r) == "Summary.\n\n- A\n- B\n"

def test_validate_config():
    v = pointy.validate
    assert v("garbage") == pointy.DEFAULTS
    c = v({"provider": "Nope", "hotkey": "Caps", "rate": "fast", "whisper": "huge", "buddy": "yes", "url": ""})
    assert c["provider"] == "Custom" and c["hotkey"] == "Ctrl + Shift" and c["rate"] == 0
    assert c["whisper"] == "small.en" and c["buddy"] is True and c["url"] == pointy.DEFAULTS["url"]
    assert v({"rate": 99})["rate"] == 5 and v({"rate": True})["rate"] == 0

def test_config_roundtrip_is_atomic():
    old = pointy.CONFIG, pointy.HOME
    with tempfile.TemporaryDirectory() as d:
        pointy.HOME, pointy.CONFIG = Path(d), Path(d) / "config.json"
        pointy.save_config()
        assert pointy.load_config()["model"] == pointy.cfg["model"]
        assert not (Path(d) / "config.tmp").exists()
        pointy.CONFIG.write_text("{broken")
        assert pointy.load_config() == pointy.DEFAULTS
    pointy.CONFIG, pointy.HOME = old

def test_monitor_and_target():
    mons = [{}, {"left": -1920, "top": 0}, {"left": 0, "top": 0, "is_primary": True}]
    assert pointy.primary_monitor(mons) is mons[2]
    assert pointy.to_rect((500, 0, 1000, 1000), GEOM) == (-960.0, 0.0, 0.0, 1080.0)

def test_ask_retries_without_optional_params():
    Fake.bodies.clear()
    reply, geom = pointy.ask("how do I save?", [])
    assert reply["steps"][0]["label"] == "Save" and geom == GEOM
    assert len(Fake.bodies) == 2 and not any(k in Fake.bodies[1] for k in pointy.OPTIONAL_PARAMS)
    assert Fake.bodies[1]["messages"][-1]["content"][0]["type"] == "image_url"

def test_unreachable_server_message():
    try:
        pointy.chat({"model": "x", "messages": []}, {"url": "http://127.0.0.1:9/v1", "key": ""})
    except RuntimeError as e:
        assert "Can't reach" in str(e)
    else:
        raise AssertionError("expected an error")

def test_questions_run_one_at_a_time():
    real_ask, live, peak = pointy.ask, [0], [0]
    def slow_ask(text, past, region=None):
        live[0] += 1; peak[0] = max(peak[0], live[0]); time.sleep(0.3); live[0] -= 1
        return {"say": f"answer to {text}", "steps": []}, GEOM
    pointy.ask = slow_ask
    pointy.history.clear(); drain()
    pointy.jobs.put(("text", "one")); pointy.jobs.put(("text", "two"))
    deadline, replies = time.time() + 5, []
    while len(replies) < 2 and time.time() < deadline:
        replies += [d for k, d in drain() if k == "answer"]
    pointy.ask = real_ask
    assert peak[0] == 1, f"{peak[0]} questions ran at once"
    assert len(replies) == 2, f"only {len(replies)} of 2 answers were delivered"
    assert [m["content"] for m in pointy.history] == ["one", "answer to one", "two", "answer to two"]

def test_escape_cancels_a_thinking_question():
    real_ask = pointy.ask
    pointy.ask = lambda text, past, region=None: (time.sleep(1.5), ({"say": "late", "steps": []}, GEOM))[1]
    pointy.history.clear(); drain()
    pointy.jobs.put(("text", "slow one"))
    time.sleep(0.3)
    pointy.cancel.set()
    events = drain() + [e for _ in range(20) for e in drain()]
    pointy.ask = real_ask
    assert not any(k in ("reply", "answer") for k, _ in events), "a cancelled question still answered"
    assert ("state", "idle") in events and pointy.history == []

def test_bad_hotkey_does_not_kill_the_listener():
    old = pointy.cfg["hotkey"]
    pointy.cfg["hotkey"] = "not a key"
    pointy.on_press(pointy.keyboard.Key.ctrl_r, False)  # KeyError inside is logged, not raised
    pointy.cfg["hotkey"] = old

class _LiveStream:  # stands in for an open microphone
    active = True

def _keys(*events):
    K = pointy.keyboard.Key
    for kind, key in events:
        (pointy.on_press if kind == "down" else pointy.on_release)(getattr(K, key) if len(key) > 1 else
                                                                   pointy.keyboard.KeyCode.from_char(key), False)

def _with_combo(fn):
    old_hotkey, old_stream = pointy.cfg["hotkey"], pointy.mic.stream
    old_dictate = pointy.cfg["dictate_hotkey"]
    pointy.cfg["hotkey"], pointy.mic.stream = "Ctrl + Shift", _LiveStream()
    pointy.cfg["dictate_hotkey"] = "Ctrl + Alt"
    pointy.held.clear(); drain()
    while not pointy.jobs.empty():
        pointy.jobs.get_nowait()
    try:
        fn()
    finally:
        pointy.cfg["hotkey"], pointy.mic.stream = old_hotkey, old_stream
        pointy.cfg["dictate_hotkey"] = old_dictate
        pointy.held.clear(); pointy.mic.recording.clear()

def test_ctrl_shift_hold_records_and_release_sends():
    def run():
        _keys(("down", "ctrl_l"))
        assert not pointy.mic.recording.is_set()  # Ctrl alone does nothing
        _keys(("down", "shift"))
        assert pointy.mic.recording.is_set() and ("state", "listening") in drain()
        pointy.mic.chunks.append(pointy.np.zeros((1600, 1), "float32"))  # pretend we heard something
        pointy.mic.started -= 1  # held for over a second
        _keys(("up", "shift"))
        assert not pointy.mic.recording.is_set()
        kind, job = pointy.jobs.get(timeout=1)
        assert kind == "voice" and len(job["audio"]) == 1 and job["region"] is None
        _keys(("up", "ctrl_l"))
    _with_combo(run)

def test_ctrl_shift_plus_another_key_is_a_shortcut_not_a_question():
    def run():
        _keys(("down", "ctrl_l"), ("down", "shift"), ("down", "t"))  # e.g. Ctrl+Shift+T in a browser
        assert not pointy.mic.recording.is_set()
        _keys(("up", "t"), ("up", "shift"), ("up", "ctrl_l"))
        assert pointy.jobs.empty()
    _with_combo(run)

def test_quick_tap_is_ignored():
    def run():
        _keys(("down", "ctrl_r"), ("down", "shift_r"))
        pointy.mic.chunks.append(pointy.np.zeros((160, 1), "float32"))
        _keys(("up", "shift_r"), ("up", "ctrl_r"))
        assert pointy.jobs.empty() and ("state", "idle") in drain()
    _with_combo(run)

def test_ctrl_alt_dictates_instead_of_asking():
    def run():
        _keys(("down", "ctrl_l"), ("down", "alt_l"))
        assert pointy.mic.recording.is_set() and pointy.mic.mode == "dictate"
        assert ("state", "dictating") in drain()
        pointy.mic.chunks.append(pointy.np.zeros((1600, 1), "float32"))
        pointy.mic.started -= 1
        _keys(("up", "alt_l"), ("up", "ctrl_l"))
        kind, _ = pointy.jobs.get(timeout=1)
        assert kind == "dictate"
    _with_combo(run)

def test_keys_pointy_sends_itself_are_ignored():
    def run():
        K = pointy.keyboard.Key
        pointy.on_press(K.ctrl_l, True)   # injected: our own Ctrl+V while pasting dictation
        pointy.on_press(K.shift, True)
        assert not pointy.held and not pointy.mic.recording.is_set()
    _with_combo(run)

def test_parse_act_and_keys():
    a = pointy.parse_act({"action": "click", "bbox_2d": [10, 20, 30, 40], "label": "Save", "text": ""})
    assert a["action"] == "click" and a["box"] == (10.0, 20.0, 30.0, 40.0) and pointy.describe(a) == "Click Save"
    assert pointy.parse_act({"action": "format_disk"})["action"] == "none"  # only known actions
    assert pointy.parse_act(None)["action"] == "none"
    t = pointy.parse_act({"action": "type", "text": "hello", "label": "Search"})
    assert pointy.describe(t) == 'Type "hello" into Search'
    K = pointy.keyboard.Key
    assert pointy.parse_keys("ctrl+s") == [K.ctrl, pointy.keyboard.KeyCode.from_char("s")]
    assert pointy.parse_keys("Enter") == [K.enter] and pointy.parse_keys("ctrl+banana") is None

def test_act_loop_does_actions_until_done():
    did, nexts = [], iter([({"action": "type", "box": (0, 0, 10, 10), "text": "dark", "label": "Search", "say": ""}, GEOM),
                           ({"action": "done", "box": None, "text": "", "label": "", "say": "Dark mode is on."}, GEOM)])
    real = pointy.perform, pointy.ask_next, pointy.wait_for_go
    pointy.perform = lambda act, rect: did.append((act["action"], rect))
    pointy.ask_next = lambda task, done: next(nexts)
    pointy.wait_for_go = lambda at: True
    try:
        first = pointy.parse_reply(json.dumps({"say": "Sure.", "details": "", "steps": [],
                                               "act": {"action": "click", "bbox_2d": [0, 0, 500, 500], "text": "", "label": "Settings"}}))
        drain(); pointy.cancel.clear(); pointy.history.clear()
        pointy.act_loop("turn on dark mode", first, GEOM)
    finally:
        pointy.perform, pointy.ask_next, pointy.wait_for_go = real
    assert [a for a, _ in did] == ["click", "type"]
    assert did[0][1] == (-1920.0, 0.0, -960.0, 540.0)  # model box -> desktop pixels on the right monitor
    events = drain()
    assert [k for k, _ in events if k == "act_preview"] == ["act_preview", "act_preview"]
    summary = [d for k, d in events if k == "act_end"][0][0]
    assert summary.startswith("Dark mode is on.") and "2 actions" in summary

def test_act_loop_stops_when_refused():
    real = pointy.perform, pointy.wait_for_go
    did = []
    pointy.perform = lambda act, rect: did.append(act)
    pointy.wait_for_go = lambda at: False  # the user pressed Esc
    try:
        first = pointy.parse_reply(json.dumps({"say": "", "details": "", "steps": [],
                                               "act": {"action": "click", "bbox_2d": [0, 0, 5, 5], "text": "", "label": "X"}}))
        drain(); pointy.cancel.clear()
        pointy.act_loop("close it", first, GEOM)
    finally:
        pointy.perform, pointy.wait_for_go = real
    assert did == [] and [d for k, d in drain() if k == "act_end"][0][0] == "Stopped."

def _temp_memory(fn):
    old = pointy.HOME, pointy.MEMORY_FILE
    with tempfile.TemporaryDirectory() as d:
        pointy.HOME, pointy.MEMORY_FILE = Path(d), Path(d) / "memory.json"
        try:
            fn()
        finally:
            pointy.HOME, pointy.MEMORY_FILE = old

def test_memory_add_dedupe_forget_and_persist():
    def run():
        assert pointy.load_memories() == [] and pointy.memory_prompt() == ""
        added, _ = pointy.remember(["Vansh works at Webvoltz.", "vansh works at webvoltz.", "Prefers short answers."])
        assert added == ["Vansh works at Webvoltz.", "Prefers short answers."]  # duplicate skipped
        items = pointy.load_memories()
        assert [m["id"] for m in items] == [1, 2]
        assert "[1] Vansh works at Webvoltz." in pointy.memory_prompt()
        _, removed = pointy.remember([], [1])
        assert removed == ["Vansh works at Webvoltz."] and [m["id"] for m in pointy.load_memories()] == [2]
        pointy.remember(["New fact."])
        assert pointy.load_memories()[-1]["id"] == 3  # ids are never reused
        pointy.MEMORY_FILE.write_text("not json")
        assert pointy.load_memories() == []  # a broken file doesn't crash anything
    _temp_memory(run)

def test_reply_memory_fields_are_cleaned():
    r = pointy.parse_reply(json.dumps({"say": "Got it.", "details": "", "steps": [], "act": {"action": "none"},
                                       "remember": ["Name is Vansh.", 5, "", "b", "c"], "forget": [3, True, "x"]}))
    assert r["remember"] == ["Name is Vansh.", "b"] and r["forget"] == [3]

def test_answer_saves_memories_the_model_asks_for():
    def run():
        real = pointy.ask
        pointy.ask = lambda text, past, region=None: ({"say": "Nice to meet you.", "details": "", "steps": [], "act": pointy.parse_act(None),
                                          "remember": ["Vansh is building Pointy."], "forget": []}, GEOM)
        try:
            drain(); pointy.cancel.clear()
            pointy.answer("remember that I'm building Pointy")
        finally:
            pointy.ask = real
        assert [m["text"] for m in pointy.load_memories()] == ["Vansh is building Pointy."]
        assert ("memory", (["Vansh is building Pointy."], [])) in drain()
    _temp_memory(run)

def test_ask_and_dictate_keys_must_differ():
    c = pointy.validate({"hotkey": "Ctrl + Alt", "dictate_hotkey": "Ctrl + Alt"})
    assert c["hotkey"] == "Ctrl + Alt" and c["dictate_hotkey"] == "Ctrl + Shift"
    assert pointy.validate({})["dictate_hotkey"] == "Ctrl + Alt"

def _loop(cx, cy, rx, ry, turns=1.05, n=60):
    t = pointy.np.linspace(0, 2 * pointy.np.pi * turns, n)
    return [(cx + rx * pointy.np.cos(a), cy + ry * pointy.np.sin(a)) for a in t]

def test_circle_is_recognised_and_scribbles_are_not():
    r = pointy.circled_region(_loop(800, 500, 120, 60))
    assert r and abs(r[0] - 680) < 3 and abs(r[2] - 920) < 3 and abs(r[1] - 440) < 3 and abs(r[3] - 560) < 3
    assert pointy.circled_region([(100 + i * 20, 300) for i in range(30)]) is None   # a straight move
    assert pointy.circled_region(_loop(800, 500, 6, 6)) is None                    # a tiny jiggle
    assert pointy.circled_region(_loop(800, 500, 120, 60, turns=0.5)) is None      # half a circle
    assert pointy.circled_region([(1, 1)] * 3) is None

def test_circled_area_is_sent_outlined_and_zoomed():
    from PIL import Image
    img = Image.new("RGB", (1920, 1080), "white")
    full, crop = pointy.region_images(img, (-1920, 0, 1920, 1080), (-1200, 400, -1100, 450))
    assert full.size == (1920, 1080) and full.getpixel((720 - 6, 425)) != (255, 255, 255)  # outline drawn
    assert crop.width > 100 * 1.5  # a small area is enlarged so its text is readable
    sent = []
    real = pointy.grab_screen, pointy.chat
    pointy.chat = lambda body, s=None, on_say=None: (sent.append(body), '{"say": "That is a button.", "steps": []}')[1]
    big = Image.new("RGB", (3840, 2160), "white")
    try:
        pointy.grab_screen = lambda: (img, GEOM)  # 1080p: outlined screenshot only
        reply, _ = pointy.ask("what is this?", [], region=(-1200, 400, -1100, 450))
        pointy.grab_screen = lambda: (big, (0, 0, 3840, 2160))  # 4K: plus a zoomed crop
        pointy.ask("what is this?", [], region=(1000, 800, 1200, 900))
    finally:
        pointy.grab_screen, pointy.chat = real
    hd, uhd = (b["messages"][-1]["content"] for b in sent)
    assert [c["type"] for c in hd] == ["image_url", "text"] and "zoomed" not in hd[-1]["text"]
    assert [c["type"] for c in uhd] == ["image_url", "image_url", "text"] and "zoomed" in uhd[-1]["text"]
    assert "circled" in hd[-1]["text"] and reply["say"] == "That is a button."

def test_page_questions_are_recognised():
    for q in ["summarise this page", "Explain this article to me", "what does this say", "give me the key points"]:
        assert pointy.wants_page(q), q
    for q in ["where is the save button", "click send for me", "what time is it"]:
        assert not pointy.wants_page(q), q

def test_page_reading_refuses_unsafe_apps():
    real = pointy.process_name, pointy.target_window[0]
    sent = []
    pointy.process_name = lambda h: "windowsterminal.exe"  # Ctrl+C would stop a running program there
    pointy.target_window[0] = pointy._u32.GetDesktopWindow()
    real_ctrl = pointy.keyboard.Controller
    pointy.keyboard.Controller = lambda: sent.append("keys") or real_ctrl()
    try:
        assert pointy.read_page() is None and sent == []  # no keys were sent
    finally:
        pointy.process_name, pointy.target_window[0] = real
        pointy.keyboard.Controller = real_ctrl

def test_page_note_marks_cut_text():
    assert "cut short" not in pointy.page_note("short page")
    long_note = pointy.page_note("#" * (pointy.MAX_PAGE_CHARS + 50))
    assert "cut short" in long_note and long_note.count("#") == pointy.MAX_PAGE_CHARS

def test_clipboard_round_trip_restores_the_users_clipboard():
    old = pointy.clipboard_text()
    try:
        assert pointy.set_clipboard_text("Pointy clipboard test ✓ हिंदी")
        assert pointy.clipboard_text() == "Pointy clipboard test ✓ हिंदी"
    finally:
        if old is not None:
            pointy.set_clipboard_text(old)

DDG_PAGE = """
<div class="result"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.python.org%2Fdownloads%2F&amp;rut=x">Download <b>Python</b> | Python.org</a>
<a class="result__snippet" href="#">The latest version is <b>Python 3.15.2</b>.</a></div>
<div class="result"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fduckduckgo.com%2Fy.js%3Fad%3D1">An ad</a>
<a class="result__snippet" href="#">Buy now</a></div>
<div class="result"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fdevguide.python.org%2Fversions%2F">Status of Python versions</a>
<a class="result__snippet" href="#">Supported branches &amp; end of life dates.</a></div>
"""

def test_search_results_are_parsed_and_ads_skipped():
    results = pointy.parse_search_results(DDG_PAGE)
    assert [r["url"] for r in results] == ["https://www.python.org/downloads/", "https://devguide.python.org/versions/"]
    assert results[0]["title"] == "Download Python | Python.org"
    assert results[0]["snippet"] == "The latest version is Python 3.15.2 ."
    assert results[1]["snippet"] == "Supported branches & end of life dates."

def test_page_text_keeps_content_not_menus():
    p = pointy._Readable()
    p.feed("<html><nav>Home About Contact Login Signup Pricing</nav><script>var x = 1;</script>"
           "<article><h1>Python 3.15.2 released</h1><p>This is an expedited security release with many fixes.</p></article>"
           "<footer>Copyright 2026 Python Software Foundation and all of its many lovely contributors</footer></html>")
    text = "".join(p.parts)
    assert "expedited security release" in text and "var x" not in text and "Signup" not in text and "Copyright" not in text

def test_answer_searches_then_answers_from_results():
    calls = []
    def fake_ask(text, past, region=None, extra="", reuse_page=False):
        calls.append(extra)
        if not extra:  # first pass: the model asks for a search
            return {"say": "Let me look that up.", "details": "", "steps": [], "act": pointy.parse_act(None),
                    "remember": [], "forget": [], "search": "latest python version"}, GEOM
        return {"say": "Python 3.15.2 is the latest.", "details": "", "steps": [], "act": pointy.parse_act(None),
                "remember": [], "forget": [], "search": "again?"}, GEOM
    real = pointy.ask, pointy.search_context, pointy.cfg["web_search"]
    pointy.ask = fake_ask
    pointy.search_context = lambda q: {"note": "RESULTS for " + q, "results": [
        {"title": "Download Python", "url": "https://www.python.org/downloads/", "snippet": "3.15.2"}]}
    pointy.cfg["web_search"] = True
    try:
        drain(); pointy.cancel.clear(); pointy.history.clear()
        pointy.answer("what's the latest python version?")
        events = drain()
        assert len(calls) == 2 and calls[1].startswith("RESULTS for latest python version")
        answers = [d for k, d in events if k == "answer"]
        assert answers[0]["say"] == "Python 3.15.2 is the latest." and answers[0]["search"] == ""  # no second search
        assert ("sources", ["1. Download Python (www.python.org)"]) in events
        pointy.cfg["web_search"] = False  # switched off in Settings: answer without searching
        calls.clear(); drain()
        pointy.answer("what's the latest python version?")
        assert len(calls) == 1 and not any(k == "sources" for k, _ in drain())
    finally:
        pointy.ask, pointy.search_context, pointy.cfg["web_search"] = real

def test_small_context_window_trims_page_text_and_retries():
    sizes = []
    def small_server(body, s=None, on_say=None):
        text = body["messages"][-1]["content"][-1]["text"]
        sizes.append(len(text))
        if len(text) > 3000:  # pretend: 4000 tokens of text, but the window is 4096
            raise RuntimeError('The model server returned 400: {"error":{"message":"request (4900 tokens) exceeds '
                               'the available context size (4096 tokens), try increasing it"}}')
        return '{"say": "Fits now.", "steps": []}'
    real = pointy.chat
    pointy.chat = small_server
    try:
        reply, _ = pointy.ask("question", [], extra="R" * 9000)
    finally:
        pointy.chat = real
    assert reply["say"] == "Fits now." and len(sizes) == 2 and sizes[1] < 3000
    assert pointy.context_overflow("request (4263 tokens) exceeds the available context size (4096 tokens)") == (4263, 4096)
    assert pointy.context_overflow("some other error") is None

def test_speech_engine_stays_warm_and_can_be_interrupted():
    sp = pointy.Speaker()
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
    assert not pointy.is_fullscreen(*maximised_with_hidden_taskbar)
    assert pointy.is_fullscreen(*game_or_f11_video)
    assert not pointy.is_fullscreen(*normal_window)
    assert pointy.foreground_fullscreen() is False  # whatever is in front while tests run isn't fullscreen

def test_cut_off_answers_are_repaired_never_shown_raw():
    cut = ('{"say": "Encoders compress the input.", "details": "The decoder writes the output.", '
           '"steps": [{"say": "Here.", "mark": "box", "label": "Diagram", "bbox_2d": [1, 1, 50, 50]}, {"say": "Now I')
    r = pointy.parse_reply(cut)
    assert r["say"] == "Encoders compress the input." and r["details"] == "The decoder writes the output."
    assert [s["label"] for s in r["steps"]] == ["Diagram"]  # complete steps kept, the broken one dropped
    for hopeless in ['{"say": "Hi th', '{"details": "x", ', '{\n  "say']:
        say = pointy.parse_reply(hopeless)["say"]
        assert "{" not in say and '"' not in say, say  # never code in the bubble or the voice
    assert pointy.repair_json('noise {"a": 1} more noise') == {"a": 1}
    assert pointy.repair_json("no json") is None

def test_ollama_requests_use_its_own_api_with_big_context():
    body = {"model": "m", "max_tokens": 9, "temperature": 0.2, "stream": False,
            "response_format": {"type": "json_schema", "json_schema": {"name": "r", "schema": {"type": "object"}}},
            "messages": [{"role": "system", "content": "sys"},
                         {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}},
                                                      {"type": "text", "text": "hi"}]}]}
    o = pointy.to_ollama(body)
    assert o["messages"][1] == {"role": "user", "content": "hi", "images": ["QUJD"]}
    assert o["options"] == {"num_ctx": pointy.OLLAMA_CTX, "num_predict": 9, "temperature": 0.2}
    assert o["format"] == {"type": "object"} and o["keep_alive"] == pointy.OLLAMA_KEEP_ALIVE

FLOW = {"kind": "flow", "title": "Encoder-decoder", "nodes": [
    {"id": "enc", "label": "Encoder", "say": "The encoder reads the input."},
    {"id": "ctx", "label": "Context vector", "say": "It squeezes the meaning into a vector."},
    {"id": "dec", "label": "Decoder", "say": "The decoder writes the output word by word."}],
    "edges": [{"from": "enc", "to": "ctx", "label": ""}, {"from": "ctx", "to": "dec", "label": ""},
              {"from": "dec", "to": "dec", "label": "repeat"}, {"from": "dec", "to": "ghost", "label": ""}], "bars": []}

def test_sketches_are_validated():
    sk = pointy.parse_sketch(FLOW)
    assert [n["id"] for n in sk["nodes"]] == ["enc", "ctx", "dec"]
    assert all(e["to"] != "ghost" for e in sk["edges"])  # arrows to boxes that don't exist are dropped
    assert pointy.parse_sketch({"kind": "flow", "nodes": [{"id": "a", "label": "Only one"}]}) is None
    assert pointy.parse_sketch({"kind": "none"}) is None and pointy.parse_sketch("draw") is None
    bars = pointy.parse_sketch({"kind": "bars", "title": "", "bars": [
        {"label": "A", "value": 3}, {"label": "B", "value": True}, {"label": "C", "value": -2}, {"label": "", "value": 9}]})
    assert [(b["label"], b["value"]) for b in bars["bars"]] == [("A", 3.0), ("C", 0.0)] and bars["title"] == "Comparison"

def test_sketch_is_drawn_part_by_part_while_spoken():
    reply = pointy.parse_reply(json.dumps({"say": "Here's how it works.", "details": "", "steps": [], "sketch": FLOW}))
    spoken = []
    real = pointy.speak_wait
    pointy.speak_wait = lambda text: spoken.append(text)
    try:
        drain(); pointy.cancel.clear()
        pointy.present(reply, GEOM)
    finally:
        pointy.speak_wait = real
    kinds = [k for k, _ in drain()]
    assert kinds == ["answer", "sketch", "sketch_part", "sketch_part", "sketch_part", "sketch_done", "done"], kinds
    assert spoken == ["Here's how it works.", "The encoder reads the input.",
                      "It squeezes the meaning into a vector.", "The decoder writes the output word by word."]
    assert "- Encoder: The encoder reads the input." in pointy.answer_text(reply)

def test_sketch_layout_and_card():
    W, H, pieces = buddy.sketch_layout(pointy.parse_sketch(FLOW), 1920)
    assert [p["id"] for p in pieces] == ["enc", "ctx", "dec"] and W < 1920 * buddy.SS
    xs = [p["lines"][-1][:, 0].min() for p in pieces]  # each box further right: the self-loop didn't break the row
    assert xs == sorted(xs)
    wide = {"kind": "flow", "title": "t", "edges": [], "bars": [],
            "nodes": [{"id": str(i), "label": f"Step {i}", "say": ""} for i in range(6)]}
    assert buddy.sketch_layout(wide, 1280)[0] <= 1280 * buddy.SS  # shrinks to fit a small screen
    import tkinter as tk
    root = tk.Tk(); root.withdraw()
    try:
        sk = buddy.Sketch(root)
        sk.start(pointy.parse_sketch({"kind": "bars", "title": "t", "bars": [{"label": "a", "value": 1}, {"label": "b", "value": 2}]}))
        frame = sk.render(time.perf_counter() + 5)
        assert frame.getpixel((frame.width // 2, frame.height - 40))[3] >= 250  # a solid card, no see-through holes
    finally:
        root.destroy()

import tasks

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
                                fetch=lambda u: "Qwen3-VL points accurately.", parse=pointy.repair_json,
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
        result = tasks.run_task("x", d, chat_then_stop, lambda q: [], lambda u: "", pointy.repair_json,
                                lambda line: None, stop, "m")
    assert not result["ok"] and result["summary"].startswith("Stopped") and result["turns"] == 1

def test_answer_hands_bigger_jobs_to_the_background():
    real = pointy.ask
    pointy.ask = lambda text, past, region=None, extra="", reuse_page=False: (
        {"say": "On it, I'll let you know.", "details": "", "steps": [], "act": pointy.parse_act(None), "remember": [],
         "forget": [], "search": "", "sketch": None, "task": "Research local vision models and write report.md"}, GEOM)
    real_jobs, pointy.task_jobs = pointy.task_jobs, queue.Queue()  # the real task thread never sees this job
    try:
        pointy.answer("research local vision models and write me a report")
        assert pointy.task_jobs.get_nowait() == "Research local vision models and write report.md"
    finally:
        pointy.ask, pointy.task_jobs = real, real_jobs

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
    text = pointy.chat({"model": "m", "messages": [{"role": "user", "content": "hi"}]}, s,
                       on_say=lambda line: heard.append((line, time.perf_counter() - t0)))
    total = time.perf_counter() - t0
    slow.shutdown()
    assert heard and heard[0][0] == "Encoders read the input."
    assert heard[0][1] < total - 0.5, (heard, total)  # spoken ~0.6 s in, the full answer took ~1.2 s
    assert pointy.parse_reply(text)["steps"][0]["label"] == "Save"  # and the whole answer still arrives

def test_the_early_line_is_not_spoken_twice():
    said = []
    real = pointy.speak, pointy.speaker.wait, pointy.speak_wait
    pointy.speak = lambda text, *a, **k: (said.append(text), ("handle", text))[1]
    pointy.speaker.wait = lambda handle, stop: True
    pointy.speak_wait = lambda text: said.append(text) if text else None
    try:
        drain(); pointy.cancel.clear()
        pointy.early["text"] = pointy.early["handle"] = None
        pointy.say_early("Click the blue Save button.")
        reply = pointy.parse_reply(json.dumps({"say": "Click the blue Save button.", "steps": [
            {"say": "Click the blue Save button to keep your changes.", "mark": "circle", "label": "Save", "bbox_2d": [1, 1, 9, 9]}]}))
        pointy.present(reply, GEOM)
    finally:
        pointy.speak, pointy.speaker.wait, pointy.speak_wait = real
    assert said == ["Click the blue Save button."], said  # said once, early; never repeated

def test_privacy_note():
    assert "stay on this PC" in pointy.privacy_note("http://localhost:11434/v1")
    assert "unencrypted" in pointy.privacy_note("http://192.168.1.20:11434/v1")
    assert "api.openai.com" in pointy.privacy_note("https://api.openai.com/v1")

def test_bubble_is_capped():
    b = buddy.Bubble("word " * 400, "Label")
    assert len(b.lines) <= buddy.Bubble.MAX_LINES and b.words[-1] == "…"
    assert b.size[1] < 400 * buddy.DPI * buddy.SS

def test_bubble_flips_at_screen_edges():
    W, H, screen = buddy.px(400), buddy.px(300), (1920, 1080)
    _, fx, fy = buddy.layout((300, 300), W, H, True, screen)
    assert (fx, fy) == (False, False)
    _, fx, fy = buddy.layout((1850, 1040), W, H, True, screen)
    assert (fx, fy) == (True, True)


def test_steps_are_presented_in_order_and_stop_on_cancel():
    reply = pointy.parse_reply(json.dumps({"say": "Two steps.", "steps": [
        {"say": "First.", "mark": "circle", "label": "A", "bbox_2d": [0, 0, 500, 500]},
        {"say": "Second.", "mark": "none", "label": "", "bbox_2d": []}]}))
    drain(); pointy.cancel.clear()
    pointy.present(reply, GEOM)
    kinds = [k for k, _ in drain()]
    assert kinds == ["answer", "step", "step", "done"], kinds
    spoken, real = [], pointy.speak_wait
    pointy.speak_wait = lambda text: (spoken.append(text), pointy.cancel.set() if text == "First." else None)
    drain(); pointy.cancel.clear()
    pointy.present(reply, GEOM)
    pointy.speak_wait = real; pointy.cancel.clear()
    assert spoken == ["Two steps.", "First."] and "done" not in [k for k, _ in drain()]

def test_ink_marks_sit_around_the_element():
    rect = (500, 300, 640, 340)
    x1, y1, x2, y2 = rect
    circle = buddy.ink_path("circle", rect)[0]
    assert circle[:, 0].min() < x1 and circle[:, 0].max() > x2 and circle[:, 1].min() < y1 and circle[:, 1].max() > y2
    assert circle[0][0] > (x1 + x2) / 2 and circle[0][1] > (y1 + y2) / 2  # starts bottom-right
    line = buddy.ink_path("underline", rect)[0]
    assert line[:, 1].min() > y2 and line[0][0] < x1 and line[-1][0] > x2
    head = buddy.ink_path("arrow", rect)[0][-1]
    assert x1 - 10 <= head[0] <= x2 + 10 and y1 - 10 <= head[1] <= y2 + 10  # the arrow ends at the element
    assert buddy.ink_path("point", rect) == []


if __name__ == "__main__":
    pointy.start_worker()
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    for name, fn in tests:
        fn()
        print("ok ", name)
    print(f"all {len(tests)} checks passed")
