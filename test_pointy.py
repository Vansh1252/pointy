"""One check: messy model output, json_schema fallback, and ask() end to end
against a fake OpenAI-compatible server. No real model needed."""
import json, threading
from http.server import BaseHTTPRequestHandler, HTTPServer

class Fake(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.path == "/v1/chat/completions"
        if "response_format" in body:  # act like a server without json_schema support
            self.send_response(400); self.end_headers(); self.wfile.write(b"unsupported"); return
        assert body["messages"][-1]["content"][0]["type"] == "image_url"
        out = json.dumps({"choices": [{"message": {"content":
            'Sure! ```json\n{"say": "That is the Start button.", "point_x": 500, "point_y": 1000, "label": "Start"}\n```'}}]})
        self.send_response(200); self.end_headers(); self.wfile.write(out.encode())
    def log_message(self, *a): pass

srv = HTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=srv.serve_forever, daemon=True).start()

import pointy
pointy.cfg["url"] = f"http://127.0.0.1:{srv.server_port}/v1"
assert pointy.parse_reply("no json here")["point_x"] is None
assert pointy.parse_reply('{"say": "hi", "point_x": "left", "point_y": 3}')["point_x"] is None
reply, target = pointy.ask("where is start?")
_, (w, h) = pointy.screenshot()
assert reply["label"] == "Start" and target == (w / 2, h), (reply, target)
print("ok", reply["say"], target)
