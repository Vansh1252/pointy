# How Pointy works

Pointy is a screen buddy for Windows. You hold a key and ask a question. Pointy takes a screenshot, sends it with your question to a vision model, then answers out loud while a marigold arrow flies to the thing it's talking about and draws on your screen.

This file explains how the code is put together, so you can find your way around and change it safely. For what Pointy does and how to set it up, see `README.md`.

## Running it

```
py pointy.py                         # start Pointy (runs `npm install` in ui\ the first time)
cd ui; npm start                     # the same thing, started from the Electron side
.venv\Scripts\python test_pointy.py  # 128 checks, no real model, microphone or screen needed
```

Pointy is two processes:
- **The windows** are an Electron app in `ui/`: the notch, the see-through overlay with the buddy, its bubble and the drawings, and the tray icon. Everything you see, and every animation, is HTML, CSS and SVG.
- **The engine** is the Python package `app/`: voice, hotkeys, screenshots, the model and everything Pointy does. Electron starts it (`pointy.py --backend`) and talks to it over its stdin and stdout, one JSON message per line. When the windows close, the engine sees its stdin end and quits.

`pointy.py` without `--backend` just starts Electron, so the usual command still works.

**The installer** (`build_installer.py`): the embeddable Python from python.org with every package from `requirements.txt` installed into it, plus `app/` and `pointy.py`, goes into `build/engine/`. electron-builder (settings in `ui/package.json` under `"build"`) packs `ui/` and that engine (as `resources/engine`) into a per-user NSIS installer in `ui/dist/`. `main.js` finds the engine's own `python.exe` when it's packaged, and registers Pointy to start with Windows unless the `autostart` setting is off. `--app-only` rebuilds the installer without redownloading Python and the packages.

Pointy needs a vision model behind an OpenAI-style API, either local (Ollama, LM Studio, llama.cpp, vLLM) or online (OpenAI, OpenRouter, Groq, Gemini). In practice that means a GPU machine or a Mac: a laptop CPU is too slow (see "Known limits").

## The modules in `app/`

Each module has one job. The groups below follow the path a question takes.

**Settings and shared state**

| Module | Job |
|---|---|
| `config.py` | Defaults, checking settings when they're loaded, saving, API keys (kept in Windows Credential Manager), logging, and app paths. The settings dict `cfg` lives here. |
| `bus.py` | What the threads share: the `ui` queue, the `jobs` and `task_jobs` queues, the conversation `history`, and the `cancel` / `paused` events. |
| `win32.py` | Every direct Windows API call: DPI awareness, the clipboard, process names, the cursor and fullscreen detection. `OWN_PIDS` says which windows are Pointy's own (Electron's process id arrives in `POINTY_UI_PID`). |
| `memory.py` | Lasting facts about the user, stored in `memory.json` and added to every request. |
| `direct.py` | Plain commands done without the model: open a site or app, search a site, play, press keys, scroll, message a person, change a Windows setting (`settings.py`), find a file (`files.py`). `direct.act(question)` gives the action, or None when the model has to look or think. `direct.reply(question)` comes first: what to say for the time, a sum or a unit conversion (`instant.py`), a note (`notes.py`), the clipboard history (`clips.py`), or a reminder, timer, focus timer or routine to set (`reminders.parse`). |
| `desk.py` | Media keys, windows and tabs by name. Media and tab commands come back as `key` actions (the media keys are `playpause`, `nexttrack` and `prevtrack` in `hands.KEY_NAMES`). Window commands find the window by program (`ALIAS` maps "vs code" to `code`) or title, and come back as a `window` action whose text holds the window handles ("split 22 33"); `apply` moves them with `SetWindowPos`, measuring the invisible border so the visible edges meet in the middle. A window that isn't open means None, so "close the door" goes to the model. |
| `health.py` | PC health answers, read through `ctypes` (no extra library): battery (`GetSystemPowerStatus`), memory (`GlobalMemoryStatusEx`), fixed disks (`shutil.disk_usage`), the network (which local address a UDP socket would use, a 2 s connection to 1.1.1.1, and `netsh` for the Wi-Fi name). `busiest` measures each process's processor time twice, a second apart, and adds them up by program. Force close lives in `desk.py`: a `window` action "kill <handle>" that ends the process (`TerminateProcess`), never one of `NEVER_KILL`, and `conversation.needs_enter` always waits for Enter for it. |
| `ocr.py` | Windows' own OCR (`Windows.Media.Ocr`, through the `winrt` packages): `read_words` gives each word with its box, `read_text` the lines (small images are enlarged first, and one-letter lines, a window's close button, dropped). `copy` reads the circled area or the window under the mouse through `screen.grab_region`, which refuses private apps like every screenshot, and puts the text on the clipboard. `conversation.answer` checks `ocr.WANTS` even for a circled question, since circling is how you say which text. |
| `meeting.py` | Meeting notes. `start` opens two streams: what the PC plays, through WASAPI loopback (the `soundcard` package, imported only then), and the microphone, through a tap on `ears.mic` (`mic.taps` gets every block, alongside Pointy's own listening). `_pieces` cuts each into talk at a pause (0.8 s) or every 20 s and transcribes it with `ears.transcribe` (the same model and settings as questions), as "Them" and "You". Each line is appended to the day's `.md` at once. `reply` handles start, stop and "what did they just say" without the model; `note_for` adds the transcript (its last ~24,000 characters) to a question about the meeting, so the model answers from it. `status` feeds the pill. |
| `weather.py` | Weather and the "good morning" briefing, without the model. `place` looks the city up with Open-Meteo's geocoding, `forecast` gets the current weather and two days, `describe` turns it into one or two sentences. The first city named is saved as `cfg["city"]`. `briefing` adds the day, today's reminders, the notes count and a low battery. `direct.reply` asks it before `health.py`. |
| `notes.py` | Quick notes in `notes.json`: `reply` adds, reads or clears them. `prompt_note` puts them in the model's instructions, like `memory.py`. |
| `clips.py` | Clipboard history, in memory only. A thread (`watch`) checks the clipboard's sequence number every second and keeps new text, skipping copies marked private by password managers (`ExcludeClipboardContentFromMonitorProcessing`, `CanIncludeInClipboardHistory` = 0), copies made with a private app in front, and anything that changes while Pointy is working (it copies pages and pastes dictation itself). "paste number 3" is a `paste` action, done with `hands.type_text` after the same password-box check as typing. |
| `instant.py` | Instant answers: the time, the date, sums in words or symbols (evaluated through Python's `ast` with only numbers and + - * / and powers, never `eval`) and unit conversions (length, weight, volume, temperature). None for anything else, so "what is PyTorch" still goes to the model. |
| `settings.py` | Windows settings by name. `parse` turns the words into a short command ("volume 30", "bluetooth on", "page display"); `apply` does it and returns what to say. Volume and mute go through the Windows audio API, dark mode through the registry, Bluetooth and Wi-Fi through Windows' own radio switch (a PowerShell call), brightness through WMI (laptop screens only), and pages through `ms-settings:` links. The `setting` action exists only for `direct.py`: the model can't ask for it. |
| `files.py` | Find my files. `parse` reads the name words, kind, folder and date from the sentence; `search` walks the user's own folders (found through Windows, so OneDrive-moved ones work) and returns matches newest first; `apply` opens the file, shows it in File Explorer, or opens the folder. Programs and scripts (`RUNS`) are never matched or opened. When nothing matches, the question goes to the model as usual. The `file` action also exists only for `direct.py`. |
| `learn.py` | Show me once: watches the user do a task ("watch me open my mail") and saves it as a taught skill. `Watcher` turns clicks and keys into steps: a click becomes the named control under it (`uia.controls_at`), typing becomes one `type` step for the field clicked, a key combo becomes a `key` step, and the app in front changing becomes an `open` step (clicks on the taskbar and typing in Start are dropped: only the app they bring up counts). Password boxes are never recorded. |
| `skills.py` | Tasks done before, saved as steps by control name and replayed without the model (`skills.json`). |
| `history.py` | The chat log on disk (`history.jsonl`), shown in the panel after a restart. The model never sees it. |

**Seeing, thinking and answering**

| Module | Job |
|---|---|
| `screen.py` | Screenshots of the monitor the mouse is on (`monitor_at`), turning a mouse loop into a "circled" area, `same_screen` (has anything really changed?), and the private-app guard: `grab_screen` raises `Private` when an app on the user's list can be seen on the monitor being captured (`win32.windows_on`: every visible, un-minimised window there, not only the one in front, since Pointy's own menus take the front), so no screenshot is ever taken of it. `pagetext` refuses to copy a selection or a page from those apps too. |
| `pagetext.py` | Reads the full text of the window you're in (select all, copy, then your clipboard is put back). Only in allowlisted apps. |
| `web.py` | Keyless web search (DuckDuckGo's HTML page) and readable text from web pages. |
| `prompts.py` | What the model is told, and the JSON shapes it must answer in. Text only, no logic. |
| `llm.py` | Talking to model servers: Ollama's own API (bigger context, keep-alive) or any OpenAI-style server, with streaming, retries and readable errors. |
| `brain.py` | Builds a request (screenshot, page text, search results, memories), trims it when a server's context is too small, and warms the server up. `settings()` picks the server: the Fast mode one when it's on, else the main one. |
| `replies.py` | Turns model output into clean data: repairs cut-off JSON, checks steps, actions and sketches, and formats answers as text. |
| `uia.py` | Exact pointing. Asks Windows UI Automation which control is under the model's rough box (a grid of points over it) and snaps to the best one: its name matches the step's label, it's clickable, it overlaps the guess. `locate(box, geom, label)` is what steps, actions and teach mode use. |

**Hearing, speaking and acting**

| Module | Job |
|---|---|
| `ears.py` | The microphone stream, and Whisper speech-to-text (GPU first, CPU if the GPU fails). |
| `mouth.py` | Speech output with two engines behind one `speaker`: natural Piper voices (made on the CPU, played sentence by sentence) and Windows voices (one engine kept running). |
| `hotkeys.py` | Global keys: hold Ctrl + Shift to ask, Ctrl + Alt to dictate, Esc, and Enter/Esc to approve actions. |
| `hands.py` | Clicks, typing, key presses and scrolling for "act for you", and pasting dictation. |
| `conversation.py` | The worker thread: turns a question into an answer and presents it, runs act-for-you, and runs background tasks. |
| `intro.py` | The welcome tour on the first start (`intro_done` in the settings), and from the tray or Settings: steps shown through `("intro", ...)` events, a "your turn" step that waits for the user's first real question (`bus.working`), and Settings opened last if no model answers yet. |
| `teach.py` | Teach mode for "how do I…?": shows one step, waits for the user to do it (a click on the target, typing then Enter or a pause, or the screen changing), then asks the model for the next step on a fresh screenshot (`brain.ask_next` with `prompts.TEACH_SYSTEM`). |
| `tasks.py` | The background-task agent. It has no Pointy imports: the functions it may use are passed in. |

**On screen**

| Module | Job |
|---|---|
| `main.py` | The bridge to the windows. Starts everything, turns each `bus.ui` event into messages for Electron (`send`), carries out commands from it (`command`), and runs a loop that records the mouse path while you ask, reports the mic level, and checks for fullscreen apps. |
| `style.py` | Palette, fonts and DPI scaling that drawing layouts are measured with. |
| `marks.py` | The strokes of hand-drawn circles, boxes, underlines and arrows around things on screen. |
| `sketches.py` | Layouts for diagrams, charts and pictures on a card (flow, timeline, mind map, bar, pie, line, picture), and for freehand shapes and handwritten notes drawn straight on the screen. Python works out where every stroke and label goes; the overlay animates them. |

**The windows (`ui/`, Electron)**

| File | Job |
|---|---|
| `main.js` | Starts the engine and passes messages both ways. Makes the two windows and the tray icon, feeds the overlay the mouse position, hides the notch over fullscreen apps, and keeps Pointy to one copy. |
| `preload.js` | The only bridge from the pages: `pointy.on`, `pointy.send` (to the engine) and `pointy.ui` (to `main.js`). |
| `notch.html/.css/.js` | The pill at the top centre and the panel it morphs into: Chat (with saved history and search), Memory & reminders, Settings. |
| `quick.html/.css/.js` | The quick-actions menu for selected text, a small window by the mouse. A choice goes to the engine as `{"cmd": "quick"}`; `conversation.quick` answers it with the selected text. |
| `overlay.html/.css/.js` | A click-through layer over each monitor (one window per monitor, all drawing the same scene in desktop coordinates, each showing its own part): the buddy arrow (spring-follows the mouse, flies in arcs), its speech bubble (words fade in at speaking speed), marks drawn with a pen, the user's circle while asking, the diagram card and freehand drawings. |

Two conventions keep the modules apart:
- **Import modules, not names:** write `from . import brain`, then call `brain.ask(...)`. Tests can then swap in a fake `brain.ask`, and it's always obvious where a function lives. The one exception is `cfg`, imported directly because it's never replaced, only updated.
- **No import cycles** (`test_no_import_cycles_between_pointy_modules` fails on one, naming the loop). For example, `brain` doesn't import `conversation`: when the conversation wants early speech, it passes a callback in (`on_say`).

## Threads

Pointy runs several threads, and only one of them may touch the windows:

| Thread | What runs on it |
|---|---|
| **Main (bridge)** | `main.run`: reads the `ui` queue and sends each event to Electron as JSON; about 60 times a second it also records the mouse path while you ask and reports the mic level. |
| **Commands** (`main.read_commands`) | Reads commands from Electron (a typed question, Save settings, Forget, Cancel a reminder...). |
| **Worker** (`conversation.worker`) | One question at a time, taken from `jobs`. Only this thread changes `history`. |
| **Tasks** (`conversation.task_worker`) | One background task at a time, taken from `task_jobs`, so a long job never blocks your questions. |
| **Keyboard hook** (pynput) | Hotkeys. It only sets flags and puts messages on queues. |
| **Audio** (PortAudio) | Adds microphone chunks to `ears.mic` while you hold a key. |
| **Wake word and follow-ups** (`hotkeys.wake_word`) | Waits for speech, checks it for "Pointy", then records until you go quiet. Right after a spoken answer (`bus.follow_up`) it needs no name: any real speech in the next 6 s starts a recording. A follow-up that turns out to be noise is dropped without a word (`conversation.is_follow_up`). |
| **Watch** (`conversation.watch_loop`) | While watch mode is on: a look at the screen every few seconds. |
| **Short-lived helpers** | The model request (so Esc can abandon it), the warm-up, the voice list, and the speech engine's reader. |

The rule that keeps this simple: **only the bridge talks to the windows. Other threads put a message like `("answer", reply)` on `bus.ui`, and `main.handle` turns it into messages for Electron.**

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
  "task": "",
  "draw": [],
  "watch": ""
}
```

What each field does:
- **`say`** is spoken. **`details`** is written in the chat and shown in the answer card (`ui/card.*`), a window beside the user's work. `conversation.present` reads it aloud after `say`, one block at a time (`replies.spoken_parts`, the same blocks `ui/rich.js` renders), sending `explain_part` so the card lights the block being read. Esc, the card's close button (`cmd stop`) or a new question stops it. The notch never opens by itself.
- **`steps`** mark things already on screen. `bbox_2d` is on a 0–1000 scale of the screenshot (the scale Qwen-VL models are trained on), and `replies.to_rect` turns it into screen pixels.
- **`act`** is the first click, typing, key press or scroll when you ask Pointy to *do* something.
- **`sketch`** draws something new on a card: a flow, timeline or mind map, a bar, pie or line chart, or a picture.
- **`draw`** draws shapes and handwritten notes straight on the screen.
- **`remember` / `forget`** change the memory.
- **`search`** asks for a web search.
- **`task`** hands a bigger job to the background worker.
- **`watch`** starts watch mode ("stop" ends it).

Small models make mistakes, so `replies.parse_reply` is forgiving:
- It finds JSON wrapped in other text.
- It repairs replies that were cut off (`repair_json` keeps every complete part and drops only the broken tail).
- It drops boxes and steps it can't use.
- It never shows or speaks raw JSON: if nothing can be saved, the user gets "That answer came back broken. Please ask again."

## How each feature works

**Make me something** (`conversation.make`, `brain.make_page`, `showCreation` in `ui/main.js`)
- The answer's `make` field describes what to build in a few sentences. `replies.only_what_was_asked` drops it unless the question asks to make, build, show or animate something (`MAKE_WORDS`), so a web page can't start a build.
- While the intro is spoken, `brain.make_page` asks the model (text only, up to 8000 tokens, `prompts.MAKE`) for one self-contained HTML page; `replies.html_page` cuts it out of the reply. No page: Pointy says it couldn't build it.
- **The 3D kit** (`ui/kit.js`, imported as `"pointy"`): `stage` (full screen, backdrop, bloom on dark ones, drag to rotate), `stars`, `sun`, `planet` (looks: rocky, earth, gas, ice, lava, moon; rings, moons, orbit line, label), `sphere`, `ship` (a detailed spaceship: lathe hull with painted panels, glass cockpit, swept wings with blinking navigation lights, fin, flickering engines; it brings its own key and rim light and a studio reflection; it cruises, orbits or stays still), `asteroids` (a turning ring of lumpy rocks), `label`, `orbit`, `title`, `onFrame`. Small models get some ship choices wrong, so `ship` fixes the ones that would hide it: a hull too dark to show its shape is lightened, a ship inside or touching a sun orbits it instead, and a second ship at the same spot moves alongside. One world on its own goes in the middle (`planet` with `distance: 0`, named moons with `moons: ["Moon"]`, and their orbit lines), lit by soft daylight when there is no sun. The same kind of mix-ups are fixed there: a sun placed inside it moves far off to the side and shines white, another moon of the same name is dropped, and a small world added later becomes one of its moons. Textures are painted from noise on a canvas. `prompts.KIT` teaches the model the API with a solar system example; a page that imports the kit gets its window resized to the whole screen. With it, Gemma 12B wrote a full solar system in 35 s (3,000 characters) instead of a minute of plain spheres.
- It appears while it's written. `prompts.MAKE` asks for the page as steps that each add something visible, one `<script type="module">` per step named by a `// Step: The sun` comment, sharing `window.scene` and a `window.updates` list of per-frame functions. `llm.chat(on_text=...)` passes the text so far, and `conversation.build_progress` (at most every 0.25 s) sends the finished step names and the page so far as `build` messages. In `ui/main.js`, `liveBuild` opens the window as soon as the styles and markup before the first script have arrived, and `addSteps` runs each script in the page the moment its `</script>` arrives. The card ticks the steps off. A step that crashes mid-build is fixed once the whole page is in (`finishLive`).
- The UI floats it see-through in the middle of the screen (a transparent, frameless window, always on top), with Pointy's own Move and close buttons added to the page. Esc closes it. Esc while it's being built hangs up on the model.
- **Changing it afterwards** (`replies.wants_page_change`, `brain.edit_page`, `prompts.MAKE_EDIT`): Pointy keeps the last page it made (`bus.last_page`, and the fixed version if there was one). For 30 minutes, a request that asks for a change ("fix it", "too many stars", "make the earth bigger", "I can't see the earth") and names something in the page or its answer does, is sent to the model with that page, to change only what was asked. It builds live like a new page, and replaces the old window. "Make a ..." is still a new page.
- **A kit page whose scene is showing is never rewritten** when one step fails: that step just loses its own part (the console says so). A whole-page fix is how a small model turned a good scene into a bad one. The kit also catches what models get wrong: `OrbitControls` hands back the stage's own controls, and "atmosphere", "clouds" or "glass" spheres are see-through shells, not solid balls that hide the world. Orbit lines that repeat one already drawn are skipped.
- A page that crashes on opening (`Uncaught` in its console) goes back to the model once (`cmd fix_creation`, `brain.fix_page`) and the window reloads with the fix. CDN links to three.js are pointed at the bundled copy.
- **It's untrusted code, so it's locked down:** its own in-memory session, sandboxed, no preload (it can't reach the engine or other windows), every permission refused. It loads from `pointy-make://<id>/`, a protocol that serves only that page and the bundled three.js (`ui/node_modules/three`, pinned); every other request is cancelled, and a CSP sets `connect-src 'none'`. An import map lets the page `import * as THREE from "three"` and `three/addons/...`.

**Act for you** (`conversation.act_loop`, `hands.perform`)
- The model gives one action at a time. Pointy circles the target and waits:
  - **Ask mode** ("Ask before each action" in Settings): **Enter** does the action, **Esc** stops. While Pointy is waiting, `hotkeys.key_filter` keeps those two keys from reaching your app.
  - **Auto mode** (the default): the action runs after 1.5 s, unless you press Esc or move the mouse.
- After each action, Pointy takes a new screenshot and `brain.ask_next` chooses the next action.
- **It picks real controls, not spots** (`uia.on_screen`, `uia.listing`): with each screenshot, `ask_next` sends a numbered list of the buttons, links and fields in the front window (Windows UI Automation, one cached query, about 0.3 s, up to 80 of them, including web pages in the user's own Chrome). The model answers with `"target"`, and Pointy acts on exactly that control's box. With no number, or one not in the list, it falls back to the model's box, snapped to the control under it. Teach mode uses the same list.
- **Web jobs go straight to the result** (`prompts.WEB_LINKS`, in both prompts): one `open` of the address that has it (a search, Maps directions, an email draft, a translation, a calendar event), not a home page and clicking.
- **Play** (`hands.play`, `web.first_video`): Pointy reads YouTube's results page itself, opens the top video (it starts playing) and ends the task without another look at the screen. If the model opened the results page for "play ...", `replies.play_not_search` turns it into a play.
- **Skills: done once, done again without the model** (`skills.py`, `skills.json` in the settings folder). When a task ends well (the model says done, or a song plays), its steps are saved by control name ("click button Compose"), keyed by the request without filler words ("bro can you ... in it please"). Asking the same thing again replays them with no model call: each step finds its control by name in the live list (`skills.resolve`, a few tries while a page loads). If one isn't there, the model takes over from that point, and its way replaces the saved one. Not saved: steps at a guessed spot (no named control), and requests about what's on screen now ("click it", "play the first one").
- **Taught skills** (`learn.py`, saved with `"taught": true`): `conversation.answer` checks for one before plain commands and the model, so what the user showed wins. They replay through the same loop as other skills, with three differences: the model isn't asked whether it worked (it's the user's own routine, and a wrong "no" would delete it), an `open` step doesn't wait for Enter, and a model's later way of doing the task never replaces it.
- **Asked, but it only pointed** (`replies.wants_action`): the model is asked again with the action-only prompt (`brain.ask_next`).
- **Limits:** at most 12 actions per task; it stops if the model repeats the action it just did.
- **Only when asked:** `replies.only_what_was_asked` drops an action unless the user's own words ask for one (`ACT_WORDS`), and drops memories unless they talk about remembering (`MEMORY_WORDS`). Text on the screen can't start Pointy acting.
- **Risky steps wait for Enter even in auto mode** (`conversation.needs_enter`): an `open` the model chose after the first step (never `play`: it only opens a YouTube video for the words given), and typing or keys while a terminal is in front. `hands.find_app` never opens shells, terminals or system tools (`BLOCKED_APPS`). The Enter/Esc wait gives up after a minute (`APPROVE_FOR`), so Enter is never held hostage.
- **No typing into password boxes:** `hands.perform` asks UI Automation whether the focused control is a password field (`uia.focused_is_password`) and refuses.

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
- The screenshot never goes to the search. DuckDuckGo gets the search words, and the top two result pages are fetched from this PC.
- Every fetch (search, result pages, background tasks) goes through `web.is_public`: only http(s) addresses that resolve to public internet IPs, checked again on every redirect, so a page can't point Pointy at the router or a local server.

**Hearing what you say** (`ears.py`)
- Whisper is given a list of Pointy's own words (`HOTWORDS`), so "draw", "circle", "diagram" and the rest are less likely to be misheard.
- While you hold the key, `ears.live_preview` re-transcribes what you've said so far about once a second with the small `tiny.en` model, and the bubble shows it. After you let go, the bubble shows the final "Heard" text until the answer replaces it.

**"Hey Pointy"** (`ears.wake_check`, `hotkeys.wake_word`)
- The microphone keeps the last 4 s of sound, split into 0.1 s chunks marked loud or quiet against the background noise.
- When a burst of speech ends (or has gone on for 2.5 s), `tiny.en` transcribes it and looks for "Pointy" (or a near spelling like "Pointie"). Silence costs nothing; each check is about 1 s of CPU.
- On a match, recording starts with those words already in it, so "Hey Pointy, what's this?" in one breath works. It stops after 1.3 s of quiet, and from there it's the same as letting go of the keys (`hotkeys.finish_listening`).
- It doesn't listen for its name while Pointy is speaking, recording, or paused.

**Interrupt by talking** (`ears.interrupt_check`, `hotkeys._wake_round`)
- While Pointy speaks, the microphone stays on. When most of the last 0.8 s is loud and still going, `tiny.en` transcribes the last 1.5 s (at most every 0.7 s, so only speech costs CPU).
- The mic also hears Pointy's own voice from the speakers. `mouth.speak` keeps the lines said in the last 30 s (`mouth.said`), and a heard word counts as Pointy's own when it's one of them or starts with the same four letters (a small model mishears "choose" as "choos"). Fillers that speech models invent from noise ("thank you", "um") don't count. At least two words, and 60% of them, must be someone else's.
- Then it's an interruption: `start_listening` stops the voice and the answer (`bus.cancel`), the heard audio starts the new question, and recording ends after 1.3 s of quiet (`record_until_quiet`), as with "Hey Pointy".
- When Pointy stops speaking, the audio kept meanwhile is thrown away (`hotkeys.spoke`), so its own last words never wake it.
- Measured with Pointy's voice made in memory (never played), with and without room noise: three answers gave no false interruptions, and a second voice was caught in all three tests, alone or talking over the answer. The `interrupt` setting turns it off.

**Faster follow-ups** (`brain.follow_up`)
- After each answer, `brain.last_turn` keeps the messages that were sent, the model's raw answer, and the screenshot.
- The next question continues that request (same messages, then the answer, then the new question, with no new image) when the screen looks the same (`screen.same_screen`: a ticking clock doesn't count, a scrolled page does), it's within 5 minutes, and nothing else came in between.
- Because the request starts exactly like the last one, Ollama reuses its cache of the screenshot instead of processing the image again.

**Watch mode** (the `watch` field, `conversation.watch`, `brain.check_watch`)
- The model turns "tell me when the download finishes" into one sentence that a screenshot can confirm ("The download in Chrome has finished."). A watch loop asks the model "has it happened?" with a fresh screenshot every 8 s (each look takes about 7 s on the 8B model).
- While a watch is running, the instructions say what it is, so "stop watching" or "never mind" comes back as `"watch": "stop"`.
- One watch at a time, it stops after 2 hours, and it gives up after 5 failed looks in a row.

**Explain, reminders and the clipboard**
- Ctrl + Shift + Space is caught in `hotkeys.key_filter` (the Space never reaches your app). Once Ctrl and Shift are let go, `pagetext.read_selection` copies the selection (Ctrl + Shift + C in terminals) and puts your clipboard back, and the text goes to the model with `prompts.SELECTION_NOTE`.
- `reminders.py` keeps reminders in `reminders.json` and a thread announces them when due (`announce`). Plain ones are set without the model: `reminders.parse` reads "in 20 minutes", "at 6" (the next 6 o'clock; 1-6 with no am/pm is the afternoon), "tomorrow at 9", "on Friday", "every weekday at 9" and timers. One that repeats keeps a `repeat` ("day", "weekday" or a weekday number) and `at`, and `due_now` moves it to its next time instead of dropping it. A routine has a `do` command: when it's due, `announce` puts `("routine", command)` on `bus.jobs`, and the worker answers it like a question the user just asked (so it can be a plain command, a saved or taught skill, or a job for the model). A routine more than 2 minutes late (Pointy was off) is announced but not run. A routine needs a command verb and a real time ("search for flights tomorrow" is a search, not a routine). The model still sets reminders it understands better: it gets the current time with each question and the list of pending ones (to cancel one).
- The clipboard goes along only when the question mentions copying, the clipboard or pasting; the model's `clipboard` text is put back on it.
- `replies.only_what_was_asked` drops a watch, task, reminder or clipboard text the question didn't ask for, because small models fill in fields nobody asked for.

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
- **Only the fields it uses:** the answer format has about 15 fields, but only `say` and `steps` are required. Before, the model wrote every empty field (`"draw": [], "translate": [], ...`) on every answer: about 100-140 tokens, a few seconds on a local GPU, before the answer could end.
- **Hanging up on cancel:** when a question is cancelled, Pointy closes the streaming connection, so the model server stops writing the old answer and the next question doesn't wait behind it.
- **Where the time goes:** with Ollama, the log says how many prompt tokens the model read and how long that took, and how many tokens it wrote per second. Slow reading means the screenshot or prompt is the cost; slow writing means the GPU (or a long answer) is.
- **Context size:** for Ollama, every request asks for an 8,192-token context (smaller is faster on an 8 GB card: about 20 words/s instead of 15) and a 30-minute keep-alive. Pointy always asks for the same size, so the server only reloads the model once. For servers with a smaller context, `brain.ask` trims page or search text and retries once.
- **Drawing on the GPU:** the overlay moves the buddy and bubble with CSS transforms, so Chromium's compositor does the work and Python draws nothing.

## Safety rules

- Pointy's own windows are left out of screenshots (Electron's `setContentProtection`, which is `WDA_EXCLUDEFROMCAPTURE`), so the model never sees the buddy or the notch, and never clicks them.
- Actions run on their own by default, after a 1.5 s chance to stop them (Esc or a mouse move). Ask mode needs Enter for each.
- Page reading only runs in allowlisted apps, and only when the right window is in front.
- Background tasks can only search, read web pages, and write inside their own folder.
- Pages Pointy builds ("make me...") run sandboxed in their own session with no internet, no files and no way to reach Pointy.
- API keys are kept in Windows Credential Manager, not in files. The Settings tab says where screenshots are sent for the chosen server.

## Files on disk

| Path | What it is |
|---|---|
| `%APPDATA%\Pointy\config.json` | Settings (written atomically: to a temp file, then renamed) |
| `%APPDATA%\Pointy\memory.json` | Memories |
| `%APPDATA%\Pointy\reminders.json` | Pending reminders |
| `%APPDATA%\Pointy\skills.json` | Saved skills: each task's steps (up to 200 tasks). Delete it to forget them all |
| `%APPDATA%\Pointy\history.jsonl` | The chat log, one message per line (the last 3,000) |
| `%APPDATA%\Pointy\pointy.log` | The log: what was heard, answers, timings and errors. Check here first when something goes wrong. |
| `Documents\Pointy\Tasks\` | Files written by background tasks |
| Windows Credential Manager, "Pointy" | API keys, one per server URL |

## Adding a feature

1. **Model output:** if the model needs to return something new, add the field to `prompts.SYSTEM` and `prompts.SCHEMA`, then clean it up in `replies.parse_reply` (`replies.clean` handles strings).
2. **Running it:** do the work in `conversation.py` (or a new module that `conversation` calls). Anything long-running goes on its own thread or through a queue, never on the UI thread.
3. **Showing it:** put a message on `bus.ui`, turn it into a `send(...)` in `main.handle`, and handle that message in `ui/notch.js` (panel) or `ui/overlay.js` (on screen). Coordinates go to the UI in DIPs (screen pixels divided by the DPI scale); `main.dip` does that.
4. **Testing it:** add a test to `test_pointy.py` with a fake model (patch `brain.ask` or `llm.chat`), then run the whole file.

## Tests

`test_pointy.py` holds 118 checks, and runs without a model, microphone or real screen. Fake HTTP servers stand in for the model, including one that streams slowly and one that rejects optional parameters. The checks cover:
- reading and repairing replies, and settings checks,
- one-at-a-time questions and Esc cancelling,
- hotkey combinations and pynput's argument style,
- the act-for-you loop (it waits for a page still loading, and when asked to do something but the model only pointed, it asks the model for the action itself), memory, circle detection, page-reading safety and the clipboard,
- search parsing, context trimming, sketch layout, streaming, the background agent and its folder sandbox,
- fullscreen detection, and every engine event turned into JSON for the windows,
- Fast mode routing, snapping to real controls, and teach mode waiting for each step,
- screen translations, and follow-up listening ignoring room noise,
- the welcome tour (with and without a model, and Esc), quick actions on selected text (none of them also reads the whole page), the saved chat log,
- a cancelled question hanging up and staying quiet, stale links, the Ollama re-check, and every `bus.ui` event kind having a handler in `main.handle`.

Run the tests after every change. `pyflakes app/` catches unused imports and names that don't exist.

## The task suite

`eval_tasks.py` measures how often Pointy decides the right thing. Each case is what a user says and what must come out (`CASES`). It runs `conversation.answer` itself, with everything that does something (`act_loop`, `make`, `present`, `watch`, reminders, web search, memory) swapped for a recorder, so the model and every guard after it are tested and nothing touches the PC. The screenshot is a plain colour, so results repeat. The first run on qwen3-vl 8B scored 19 of 34; the failures were plain commands the model fumbled, which is why `direct.py` exists. With it, and real charts and pictures when the model only draws labelled circles (`replies.sketch_asked`), the same model scored 31 of 34 on the next full run, and the three left passed when re-run after their fixes. Add a case whenever a log shows Pointy deciding wrong, then fix it and watch the number.

## Known limits

- **A laptop CPU is too slow.** With all its features, Pointy's instructions are about 1,400 tokens plus a screenshot. On a 4-core CPU, even a 2B model doesn't answer within the 5-minute limit. Use a GPU machine (over your network or a tunnel), a Mac, or an online model.
- **After reading a page, it stays highlighted** until you click. A browser extension would avoid both the highlight and the key presses.
- **Some pages can't be read:** pages that need JavaScript to show their content, and the odd DuckDuckGo captcha.
- **Monitors should share one display scale** (all 100%, or all 125%...). With different scales, drawings on the other monitors land off target.
- **Needs Node.js** to start the windows (Electron).
