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
    pointy.chat = lambda body, s=None: (sent.append(body), '{"say": "That is a button.", "steps": []}')[1]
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
