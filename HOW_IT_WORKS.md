# How Pointy works

Pointy is a screen buddy for Windows. You hold a key and ask a question. Pointy takes a screenshot, sends it with your question to a vision model, then answers out loud while a marigold arrow flies to the thing it's talking about and draws on your screen.

This file explains how the code is put together, so you can find your way around and change it safely. For what Pointy does and how to set it up, see `README.md`.

## Running it

```
.venv\Scripts\pythonw pointy.py      # normal start, no console
.venv\Scripts\python pointy.py       # same, with the log in the console
.venv\Scripts\python test_pointy.py  # 60 checks, no real model, microphone or screen needed
```

`pointy.py` is a six-line launcher. All the code is in the `app/` package, and the entry point is `app/main.py`.

Pointy needs a vision model behind an OpenAI-style API, either local (Ollama, LM Studio, llama.cpp, vLLM) or online (OpenAI, OpenRouter, Groq, Gemini). In practice that means a GPU machine or a Mac: a laptop CPU is too slow (see "Known limits").

## The modules in `app/`

Each module has one job. The groups below follow the path a question takes.

**Settings and shared state**

| Module | Job |
|---|---|
| `config.py` | Defaults, checking settings when they're loaded, saving, API keys (kept in Windows Credential Manager), logging, and app paths. The settings dict `cfg` lives here. |
| `bus.py` | What the threads share: the `ui` queue, the `jobs` and `task_jobs` queues, the conversation `history`, and the `cancel` / `paused` events. |
| `win32.py` | Every direct Windows API call: DPI awareness, the clipboard, process names, the cursor, fullscreen detection, and the lock that keeps Pointy to one copy. |
| `memory.py` | Lasting facts about the user, stored in `memory.json` and added to every request. |

**Seeing, thinking and answering**

| Module | Job |
|---|---|
| `screen.py` | Screenshots of the main monitor, and turning a mouse loop into a "circled" area. |
| `pagetext.py` | Reads the full text of the window you're in (select all, copy, then your clipboard is put back). Only in allowlisted apps. |
| `web.py` | Keyless web search (DuckDuckGo's HTML page) and readable text from web pages. |
| `prompts.py` | What the model is told, and the JSON shapes it must answer in. Text only, no logic. |
| `llm.py` | Talking to model servers: Ollama's own API (bigger context, keep-alive) or any OpenAI-style server, with streaming, retries and readable errors. |
| `brain.py` | Builds a request (screenshot, page text, search results, memories), trims it when a server's context is too small, and warms the server up. |
| `replies.py` | Turns model output into clean data: repairs cut-off JSON, checks steps, actions and sketches, and formats answers as text. |

**Hearing, speaking and acting**

| Module | Job |
|---|---|
| `ears.py` | The microphone stream, and Whisper speech-to-text (GPU first, CPU if the GPU fails). |
| `mouth.py` | Speech output with two engines behind one `speaker`: natural Piper voices (made on the CPU, played sentence by sentence) and Windows voices (one engine kept running). |
| `hotkeys.py` | Global keys: hold Ctrl + Shift to ask, Ctrl + Alt to dictate, Esc, and Enter/Esc to approve actions. |
| `hands.py` | Clicks, typing, key presses and scrolling for "act for you", and pasting dictation. |
| `conversation.py` | The worker thread: turns a question into an answer and presents it, runs act-for-you, and runs background tasks. |
| `tasks.py` | The background-task agent. It has no Pointy imports: the functions it may use are passed in. |

**On screen**

| Module | Job |
|---|---|
| `main.py` | Starts everything, routes events from the `ui` queue to the windows, and runs the frame loop (about 60 times a second). |
| `notch.py` | The status pill at the top centre, which expands into Chat, Memory and Settings. |
| `theme.py` | The notch's colours, fonts and status labels. |
| `trayicon.py` | The tray icon and its menu. |
| `style.py` | The overlay's look and shared drawing helpers: palette, fonts, DPI scaling, easing, `card()`, `draw_strokes()`. |
| `layered.py` | A click-through, always-on-top window that shows an image with see-through pixels. Everything drawn over your screen uses it. |
| `buddy.py` | The marigold arrow and its speech bubbles. |
| `marks.py` | Hand-drawn circles, boxes, underlines and arrows around things on screen. |
| `sketches.py` | Diagrams, charts and pictures drawn on a card (flow, timeline, mind map, bar, pie, line, picture), and freehand shapes and handwritten notes drawn straight on the screen. |

Two conventions keep the modules apart:
- **Import modules, not names:** write `from . import brain`, then call `brain.ask(...)`. Tests can then swap in a fake `brain.ask`, and it's always obvious where a function lives. The one exception is `cfg`, imported directly because it's never replaced, only updated.
- **No import cycles in the model code.** For example, `brain` doesn't import `conversation`: when the conversation wants early speech, it passes a callback in (`on_say`).

## Threads

Pointy runs several threads, and only one of them may touch the windows:

| Thread | What runs on it |
|---|---|
| **Main (UI)** | Tk, the notch, the buddy, marks and sketches. `main.py` reads the `ui` queue each frame and does what the messages say. |
| **Worker** (`conversation.worker`) | One question at a time, taken from `jobs`. Only this thread changes `history`. |
| **Tasks** (`conversation.task_worker`) | One background task at a time, taken from `task_jobs`, so a long job never blocks your questions. |
| **Keyboard hook** (pynput) | Hotkeys. It only sets flags and puts messages on queues. |
| **Audio** (PortAudio) | Adds microphone chunks to `ears.mic` while you hold a key. |
| **Short-lived helpers** | The model request (so Esc can abandon it), the warm-up, the voice list, and the speech engine's reader. |

The rule that keeps this safe: **other threads never touch a window. They put a message like `("answer", reply)` on `bus.ui`, and the UI thread acts on it.**

## What happens when you ask a question

1. **Hold Ctrl + Shift.** `hotkeys.on_press` starts recording (`ears.mic.start`), stops any speech, cancels any answer still being presented, and calls `brain.prewarm()` so the server loads the model while you talk. The arrow turns coral and shows a ring that moves with your voice.
2. **Move the mouse in a loop (optional).** The UI thread records the path. On release, `screen.circled_region` decides whether it was a real loop around something.
3. **Let go.** `hotkeys.on_release` puts `("voice", {"audio", "region"})` on `bus.jobs`. A tap shorter than 0.35 s is ignored.
4. **Hearing.** The worker runs `ears.transcribe`, and logs what it heard and how long it took.
5. **Asking.** `conversation.answer` calls `brain.ask`, which:
   - takes a screenshot (outlining the circled area, if there is one),
   - for "summarise / explain / read the page" questions, reads the page text,
   - sends everything with the instructions and your memories through `llm.chat`, **streaming** the reply.
6. **Early speech.** As soon as the spoken line (`"say"`) is complete in the stream, `conversation.say_early` starts speaking it, while the model is still writing the rest.
7. **Reading the reply.** `replies.parse_reply` repairs and checks the JSON. If the model asked for a web search, `conversation.answer` runs it and asks again with the results.
8. **Presenting.** `conversation.present` runs the answer:
   - the spoken line,
   - then each sketch box while its sentence is spoken,
   - then each step: the arrow flies to the element and draws a circle, box, underline or arrow while that step is spoken.
   If the model returned an action instead, `conversation.act_loop` takes over (see "Act for you" below).
9. **Background job.** If the reply asks for a background task, it goes onto `task_jobs`, and the task thread picks it up.

Esc, or starting a new question, sets `bus.cancel`. Every stage checks it, so speech, drawing and model requests all stop.

## The answer format

The model must answer with one JSON object. The exact shape is `prompts.SCHEMA`. Here's an example with every field:

```json
{
  "say": "Encoder-decoder models turn one sequence into another.",
  "details": "A longer written explanation, shown in the notch...",
  "steps": [{"say": "Click Save.", "mark": "circle", "label": "Save", "bbox_2d": [450, 950, 550, 1000]}],
  "act": {"action": "none", "bbox_2d": [], "text": "", "label": ""},
  "sketch": {"kind": "flow", "title": "How it works",
             "nodes": [{"id": "enc", "label": "Encoder", "say": "Reads the input."}],
             "edges": [], "bars": []},
  "remember": ["User's name is Vansh."],
  "forget": [],
  "search": "",
  "task": ""
}
```

What each field does:
- **`say`** is spoken. **`details`** is written in the chat; when it's long, the pill says "Full answer ready: click to read". The notch never opens by itself.
- **`steps`** mark things already on screen. `bbox_2d` is on a 0–1000 scale of the screenshot (the scale Qwen-VL models are trained on), and `replies.to_rect` turns it into screen pixels.
- **`act`** is the first click, typing, key press or scroll when you ask Pointy to *do* something.
- **`sketch`** draws something new: a `flow` (2–6 boxes) or `bars` (2–8 numbers).
- **`remember` / `forget`** change the memory.
- **`search`** asks for a web search.
- **`task`** hands a bigger job to the background worker.

Small models make mistakes, so `replies.parse_reply` is forgiving:
- It finds JSON wrapped in other text.
- It repairs replies that were cut off (`repair_json` keeps every complete part and drops only the broken tail).
- It drops boxes and steps it can't use.
- It never shows or speaks raw JSON: if nothing can be saved, the user gets "That answer came back broken. Please ask again."

## How each feature works

**Act for you** (`conversation.act_loop`, `hands.perform`)
- The model gives one action at a time. Pointy circles the target and waits:
  - **Ask mode** (the default): **Enter** does the action, **Esc** stops. While Pointy is waiting, `hotkeys.key_filter` keeps those two keys from reaching your app.
  - **Auto mode:** the action runs after 1.5 s, unless you press Esc or move the mouse.
- After each action, Pointy takes a new screenshot and `brain.ask_next` chooses the next action.
- **Limits:** at most 12 actions per task; it stops if the model repeats the action it just did; it never types passwords or payment details.

**Dictation** (`hotkeys`, `ears`, `hands.type_text`)
- Hold Ctrl + Alt, speak, and let go. Pointy transcribes what you said and pastes it into the app you're in with Ctrl + V, then puts your clipboard back.
- Pointy's own key presses are marked "injected", and the hotkey code ignores them.

**Reading the whole page** (`pagetext.read_page`)
- Pointy selects all and copies the text of the window you were last using.
- **Only in allowlisted apps:** browsers, Word, Notepad and PDF readers. Never terminals, where Ctrl + C would stop a running program.
- **Only when that window is actually in front;** otherwise it sends no keys at all.
- The screenshot is taken *before* the copy, so the select-all highlight never confuses the model.

**Web search** (`web.py`, then the second pass in `conversation.answer`)
- Pointy searches DuckDuckGo's HTML page (no key needed), fetches the top 2 results, and asks the model again with the text.
- Only the search words leave your PC.

**Hearing what you say** (`ears.py`)
- Whisper is given a list of Pointy's own words (`HOTWORDS`), so "draw", "circle", "diagram" and the rest are less likely to be misheard.
- While you hold the key, `ears.live_preview` re-transcribes what you've said so far about once a second with the small `tiny.en` model, and the bubble shows it. After you let go, the bubble shows the final "Heard" text until the answer replaces it.

**Natural voice** (`mouth.py`)
- `NaturalSpeaker` loads a Piper voice (downloaded once into `%APPDATA%\Pointy\voices`), turns each sentence into audio, and plays it as soon as it's ready. Once warmed up, the voice starts about 0.2–0.4 s after the answer arrives, even on a laptop CPU.
- `Voices` picks the engine from the voice id (`natural:...` or a Windows voice name) and makes sure two voices never speak at once.

**Drawing on the screen** (the `draw` field, `sketches.drawing_layout`)
- The model returns up to 8 shapes (circle, box, underline, line, arrow, check, cross, note), each with optional handwritten text and a sentence to speak. Pointy tells it where your mouse is, so "here" works.
- Freehand drawings reuse the sketch engine (same pen, reveal and fade), on a second canvas with no card behind it. Notes use the Ink Free handwriting font with a dark edge, so they're readable on light and dark screens.
- An answer with a diagram never also gets freehand shapes.

**Drawings** (`sketches.py`)
- `sketch_layout` sends each kind to its own small layout function (`_flow`, `_timeline`, `_mindmap`, `_bars`, `_pie`, `_line`). Flows put boxes into columns by following the arrows (loops back to the same box are ignored), and wide drawings shrink to fit the screen.
- Pictures (`kind: "picture"`): the answer only names what to draw. `conversation.picture` then asks the model for an SVG line drawing (`brain.draw_picture`, text only, no screenshot) while the intro is spoken, and `sketches.svg_strokes` turns its circles, rects, lines, polygons and paths into pen strokes. Fills, text and rotations are ignored.
- Small models sometimes put a chart's numbers in the box text ("This is 60% of the time"); `replies.parse_sketch` pulls them out so the chart still draws.
- `Sketch` draws one box at a time while its sentence is spoken, and the buddy holds the pen. The card stays up for 20 s.

**Background tasks** (`tasks.py`)
- A small agent with exactly six tools: `search`, `read_url`, `write_file`, `read_file`, `list_files` and `finish`.
- Files go into `Documents\Pointy\Tasks\<date> <job>\`. `tasks.safe_name` strips folder parts, so a name like `../x` stays inside that folder.
- At most 14 turns. Older tool results are shortened so long jobs fit in the model's context.

**Memory** (`memory.py`)
- One fact per item, with ids that are never reused. Memories are added to the instructions on every request.
- The Memory tab in the notch lists them, with a Forget link on each.

## Speed

- **Voice starts at once:** one speech engine (a PowerShell process running Windows' speech system) stays running, and a fresh one is started in the background after any interruption. Time until the voice starts went from about 1 s to about 0.001 s.
- **Streaming:** the spoken line is spoken as soon as it's written. With the 8B model, the voice could start at 14 s instead of 27 s.
- **Warm-up and KV cache:** `brain.prewarm` sends a tiny request with the same instructions when you start talking. The server loads the model and caches the start of the prompt (its KV cache), so the real question only has to process the new parts. A cold model went from 17.2 s to 11.0 s.
- **Context size:** for Ollama, every request asks for a 16,384-token context and a 30-minute keep-alive. Pointy always asks for the same size, so the server only reloads the model once. For servers with a smaller context, `brain.ask` trims page or search text and retries once.
- **Idle drawing:** when nothing is moving, the buddy redraws about 10 times a second instead of 60, which puts idle CPU at about 4% of one core.

## Safety rules

- Pointy's own windows are left out of screenshots (`WDA_EXCLUDEFROMCAPTURE`), so the model never sees the buddy or the notch, and never clicks them.
- Every action needs Enter by default. Auto mode stops when the mouse moves.
- Page reading only runs in allowlisted apps, and only when the right window is in front.
- Background tasks can only search, read web pages, and write inside their own folder.
- API keys are kept in Windows Credential Manager, not in files. The Settings tab says where screenshots are sent for the chosen server.

## Files on disk

| Path | What it is |
|---|---|
| `%APPDATA%\Pointy\config.json` | Settings (written atomically: to a temp file, then renamed) |
| `%APPDATA%\Pointy\memory.json` | Memories |
| `%APPDATA%\Pointy\pointy.log` | The log: what was heard, answers, timings and errors. Check here first when something goes wrong. |
| `Documents\Pointy\Tasks\` | Files written by background tasks |
| Windows Credential Manager, "Pointy" | API keys, one per server URL |

## Adding a feature

1. **Model output:** if the model needs to return something new, add the field to `prompts.SYSTEM` and `prompts.SCHEMA`, then clean it up in `replies.parse_reply` (`replies.clean` handles strings).
2. **Running it:** do the work in `conversation.py` (or a new module that `conversation` calls). Anything long-running goes on its own thread or through a queue, never on the UI thread.
3. **Showing it:** put a message on `bus.ui` and handle it in the `handle()` function inside `main.main()`. If it's a new kind of thing drawn on screen, build it on `layered.LayeredWindow` and the `style` helpers.
4. **Testing it:** add a test to `test_pointy.py` with a fake model (patch `brain.ask` or `llm.chat`), then run the whole file.

## Tests

`test_pointy.py` holds 60 checks, and runs without a model, microphone or real screen. Fake HTTP servers stand in for the model, including one that streams slowly and one that rejects optional parameters. The checks cover:
- reading and repairing replies, and settings checks,
- one-at-a-time questions and Esc cancelling,
- hotkey combinations and pynput's argument style,
- the act-for-you loop, memory, circle detection, page-reading safety and the clipboard,
- search parsing, context trimming, sketch layout, streaming, the background agent and its folder sandbox,
- fullscreen detection.

Run the tests after every change. `pyflakes app/` catches unused imports and names that don't exist.

## Known limits

- **A laptop CPU is too slow.** With all its features, Pointy's instructions are about 1,400 tokens plus a screenshot. On a 4-core CPU, even a 2B model doesn't answer within the 5-minute limit. Use a GPU machine (over your network or a tunnel), a Mac, or an online model.
- **After reading a page, it stays highlighted** until you click. A browser extension would avoid both the highlight and the key presses.
- **Some pages can't be read:** pages that need JavaScript to show their content, and the odd DuckDuckGo captcha.
- **Main monitor only.**
- **Windows 11 for rounded corners;** on Windows 10 the notch's corners are square.
