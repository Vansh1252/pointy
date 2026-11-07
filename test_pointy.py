"""Checks for Pointy's logic. No real model, microphone or screen needed.
Run: .venv\\Scripts\\python test_pointy.py"""
import json, queue, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pointy, buddy

GEOM = (-1920, 0, 1920, 1080)  # primary monitor sits to the right of another one
pointy.screenshot = lambda: ("ZmFrZQ==", GEOM)  # never touch the real screen
pointy.speak = lambda *a, **k: None


class Fake(BaseHTTPRequestHandler):
    bodies = []
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Fake.bodies.append(body)
        if any(k in body for k in pointy.OPTIONAL_PARAMS):  # a strict server
            self.send_response(400); self.end_headers(); self.wfile.write(b"unsupported parameter"); return
        out = json.dumps({"choices": [{"message": {"content":
            'Sure! ```json\n{"say": "That is the Start button.", "point_x": 500, "point_y": 1000, "label": "Start"}\n```'}}]})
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
    assert p("no json here")["point_x"] is None
    assert p('{"say": "hi", "point_x": "left", "point_y": 3}')["point_x"] is None
    assert p('{"say": "hi", "point_x": true, "point_y": 3}')["point_x"] is None  # bools aren't coordinates
    assert p('{"say": "hi", "point_x": 1, "point_y": 2, "label": 5}')["label"] is None
    assert p("")["say"]  # always something to say

def test_validate_config():
    v = pointy.validate
    assert v("garbage") == pointy.DEFAULTS
    c = v({"provider": "Nope", "hotkey": "Caps", "rate": "fast", "whisper": "huge", "buddy": "yes", "url": ""})
    assert c["provider"] == "Custom" and c["hotkey"] == "Right Ctrl" and c["rate"] == 0
    assert c["whisper"] == "base.en" and c["buddy"] is True and c["url"] == pointy.DEFAULTS["url"]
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
    reply = {"point_x": 500, "point_y": 1000}
    assert pointy.to_target(reply, GEOM) == (-960.0, 1080.0)
    assert pointy.to_target({"point_x": None}, GEOM) is None

def test_ask_retries_without_optional_params():
    Fake.bodies.clear()
    reply, target = pointy.ask("where is start?", [])
    assert reply["label"] == "Start" and target == (-960.0, 1080.0)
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
    def slow_ask(text, past):
        live[0] += 1; peak[0] = max(peak[0], live[0]); time.sleep(0.3); live[0] -= 1
        return {"say": f"answer to {text}", "point_x": None, "point_y": None, "label": None}, None
    pointy.ask = slow_ask
    pointy.history.clear(); drain()
    pointy.jobs.put(("text", "one")); pointy.jobs.put(("text", "two"))
    deadline, replies = time.time() + 5, []
    while len(replies) < 2 and time.time() < deadline:
        replies += [d for k, d in drain() if k == "reply"]
    pointy.ask = real_ask
    assert peak[0] == 1, f"{peak[0]} questions ran at once"
    assert [m["content"] for m in pointy.history] == ["one", "answer to one", "two", "answer to two"]

def test_escape_cancels_a_thinking_question():
    real_ask = pointy.ask
    pointy.ask = lambda text, past: (time.sleep(1.5), ({"say": "late", "point_x": None, "point_y": None, "label": None}, None))[1]
    pointy.history.clear(); drain()
    pointy.jobs.put(("text", "slow one"))
    time.sleep(0.3)
    pointy.cancel.set()
    events = drain() + [e for _ in range(20) for e in drain()]
    pointy.ask = real_ask
    assert not any(k == "reply" for k, _ in events), "a cancelled question still answered"
    assert ("state", "idle") in events and pointy.history == []

def test_bad_hotkey_does_not_kill_the_listener():
    old = pointy.cfg["hotkey"]
    pointy.cfg["hotkey"] = "not a key"
    pointy.on_press(pointy.keyboard.Key.ctrl_r, False)  # KeyError inside is logged, not raised
    pointy.cfg["hotkey"] = old

def test_hotkey_handler_runs_with_pynput_arguments():
    drain()
    pointy.on_press(pointy.keyboard.Key.ctrl_r, False)  # pynput 1.8 passes (key, injected)
    kinds = [k for k, _ in drain()]
    # no mic is open in tests, so a working handler answers with a notice
    assert "notice" in kinds or "state" in kinds, kinds
    pointy.on_release(pointy.keyboard.Key.ctrl_r, False)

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


if __name__ == "__main__":
    pointy.start_worker()
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    for name, fn in tests:
        fn()
        print("ok ", name)
    print(f"all {len(tests)} checks passed")
