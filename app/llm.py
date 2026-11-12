"""Talking to model servers: Ollama's own API (big context, keep-alive) or any OpenAI-style server,
with streaming, retries without optional parameters, and friendly errors."""
import json
import logging
import re
import time
import urllib.error
import urllib.request

from . import config
from . import replies
from .config import cfg

log = logging.getLogger("pointy")
OPTIONAL_PARAMS = ("response_format", "temperature", "max_tokens")  # some servers/models reject these


def _headers(s):
    key = s.get("key") or config.api_key(s["url"]) or "local"
    return {"Content-Type": "application/json", "Authorization": f"Bearer {key}"}


def ollama_base(url):
    """Ollama's own API lives at the server root, not under the OpenAI-style /v1."""
    url = url.rstrip("/")
    return url[:-3] if url.endswith("/v1") else url


def request(path, body=None, s=None):
    s = s or cfg
    req = urllib.request.Request(s["url"].rstrip("/") + path, json.dumps(body).encode() if body else None, _headers(s))
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            return json.load(resp)
    except urllib.error.HTTPError:
        raise
    except urllib.error.URLError as e:
        raise RuntimeError(f"Can't reach {s['url']}. Is the server running? ({e.reason})") from None
OLLAMA_CTX = 8192        # tokens: instructions + screenshot + control list (~6k) and the answer. Smaller is faster: on an
# 8 GB card an 8B vision model writes ~20 words/s at 8K and ~15 at 16K. Long page or search text is trimmed to fit.
OLLAMA_KEEP_ALIVE = "30m"  # keep the model loaded between questions (Ollama's default unloads it after 5 minutes)
_is_ollama = {}  # url -> True, or the time it last wasn't (so a server that was still starting gets another look)


def is_ollama(s):
    """Ollama's OpenAI-style /v1 ignores context size and keep-alive, so for Ollama we use its own /api/chat."""
    url = s["url"].rstrip("/")
    known = _is_ollama.get(url)
    if known is True or (known is not None and time.monotonic() - known < 60):
        return known is True
    try:
        with urllib.request.urlopen(ollama_base(url) + "/api/version", timeout=5) as r:
            found = "version" in json.load(r)
    except Exception:
        found = False
    _is_ollama[url] = True if found else time.monotonic()
    return found


def to_ollama(body):
    """An OpenAI-style chat body -> Ollama's /api/chat body (images move to an "images" list)."""
    msgs = []
    for m in body["messages"]:
        c = m["content"]
        if isinstance(c, list):
            text = "\n".join(p["text"] for p in c if p.get("type") == "text")
            images = [p["image_url"]["url"].split(",", 1)[1] for p in c if p.get("type") == "image_url"]
            msgs.append({"role": m["role"], "content": text, **({"images": images} if images else {})})
        else:
            msgs.append({"role": m["role"], "content": c})
    # think: thinking models (Gemma 4, Qwen 3) otherwise reason out loud first, spending the whole token budget on
    # it (a 3-word answer hit 300 tokens). Pointy needs answers fast; models that can't think ignore it.
    out = {"model": body["model"], "messages": msgs, "stream": False, "keep_alive": OLLAMA_KEEP_ALIVE,
           "think": False, "options": {"num_ctx": OLLAMA_CTX}}
    if "max_tokens" in body:
        out["options"]["num_predict"] = body["max_tokens"]
    if "temperature" in body:
        out["options"]["temperature"] = body["temperature"]
    schema = ((body.get("response_format") or {}).get("json_schema") or {}).get("schema")
    if schema:
        out["format"] = schema
    return out


def _stream_lines(url, payload, s, stop=None):
    """The streamed reply, line by line. When `stop` is set it hangs up, so the server stops writing."""
    req = urllib.request.Request(url, json.dumps(payload).encode(), _headers(s))
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            for line in resp:
                if stop is not None and stop.is_set():
                    return
                line = line.decode("utf-8", "replace").strip()
                if line:
                    yield line
    except urllib.error.HTTPError:
        raise
    except urllib.error.URLError as e:
        raise RuntimeError(f"Can't reach {s['url']}. Is the server running? ({e.reason})") from None


def _streamed(chunks, on_say, on_text=None):
    """Join streamed text; call on_say(text) once, the moment the "say" value is complete, and on_text(text so far)
    after every piece."""
    text, said = "", on_say is None
    for piece in chunks:
        text += piece
        if on_text and piece:
            on_text(text)
        if not said:
            m = replies.SAY_DONE.search(text)
            if m:
                said = True
                try:
                    spoken = json.loads(f'"{m.group(1)}"').strip()
                except json.JSONDecodeError:
                    spoken = ""
                if spoken:
                    on_say(spoken)
    return text


def _speed(r):
    """Log how fast an Ollama server read the prompt and wrote the answer: where the time goes."""
    if r.get("done") and r.get("eval_count"):
        log.info("model read %d prompt tokens in %.1fs and wrote %d tokens at %.0f/s", r.get("prompt_eval_count", 0),
                 r.get("prompt_eval_duration", 0) / 1e9, r["eval_count"], r["eval_count"] / max(r.get("eval_duration", 0) / 1e9, 1e-3))


def _cut_off(body):
    if body.get("max_tokens", 2) > 1:  # a 1-token warm-up is cut off on purpose
        log.warning("the answer hit its length limit and was cut off")


def chat(body, s=None, on_say=None, stop=None, on_text=None):
    """Send a chat request; returns the model's text. It's always streamed: tunnels and proxies (dev tunnels,
    Cloudflare) cut off a request that sends nothing for about a minute, and a long answer takes longer than
    that. With on_say, on_say gets the spoken line as soon as it's complete, so speaking can start early."""
    s = s or cfg
    try:
        if is_ollama(s):
            base = ollama_base(s["url"])
            def pieces():
                for line in _stream_lines(base + "/api/chat", {**to_ollama(body), "stream": True}, s, stop):
                    r = json.loads(line)
                    if r.get("error"):
                        raise RuntimeError(f"The model server said: {r['error']}")
                    if r.get("done_reason") == "length":
                        _cut_off(body)
                    _speed(r)
                    yield (r.get("message") or {}).get("content") or ""
            return _streamed(pieces(), on_say, on_text)
        def pieces():
            plain = []  # some servers ignore "stream" and send one normal reply: collect it instead
            for line in _stream_lines(s["url"].rstrip("/") + "/chat/completions", {**body, "stream": True}, s, stop):
                if line == "data: [DONE]":
                    continue
                if line.startswith("data:"):
                    choice = (json.loads(line[5:]).get("choices") or [{}])[0]
                    yield (choice.get("delta") or {}).get("content") or ""
                else:
                    plain.append(line)
            if plain:
                choice = (json.loads("\n".join(plain)).get("choices") or [{}])[0]
                yield (choice.get("message") or {}).get("content") or ""
        return _streamed(pieces(), on_say, on_text)
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode(errors="replace")
        stripped = {k: v for k, v in body.items() if k not in OPTIONAL_PARAMS}
        if e.code in (400, 422) and stripped != body:
            log.info("server rejected optional params (%s); retrying without them", detail)
            return chat(stripped, s, on_say, stop, on_text)  # the prompt still asks for JSON
        if e.code == 404:
            raise RuntimeError(f"The model server answered 404: either the model \"{body.get('model')}\" isn't on it "
                               "(check Settings), or the server or tunnel just went offline.") from None
        hint = (" Start Ollama with OLLAMA_CONTEXT_LENGTH=16384 (or bigger) to fix this."
                if "context size" in detail else "")
        raise RuntimeError(f"The model server returned {e.code}: {detail}{hint}") from None


def context_overflow(message):
    """(prompt tokens, context size) when a server says the request is too big for its context window."""
    m = re.search(r"request \((\d+) tokens\) exceeds the available context size \((\d+) tokens\)", message)
    return (int(m[1]), int(m[2])) if m else None


def list_models(s=None):
    # Ollama sends null when empty; Gemini names models "models/gemini-...", but chat wants them without "models/"
    return sorted(m["id"].removeprefix("models/") for m in request("/models", s=s).get("data") or [])
