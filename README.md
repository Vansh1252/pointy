# Pointy

A screen buddy for Windows. Hold **Ctrl + Shift**, talk, and let go. Pointy looks at your screen, answers out loud, and flies a little cursor to whatever it's talking about.

You can change the shortcut in Settings (Ctrl + Alt, Right Ctrl, Right Alt, F8 or Scroll Lock). Tapping the keys quickly does nothing, and if you press another key while holding them (like Ctrl + Shift + T in a browser), Pointy assumes you're using a shortcut and stops listening.

## The first start
The first time Pointy opens, it gives you a one-minute tour. The arrow flies to each thing and explains it out loud: the bar at the top (its home), asking with **Ctrl + Shift** (and then it's your turn: ask it a real question), circling something to ask about just that, quick actions on selected text, dictation, and teach mode. If it can't reach a model yet, the last step opens Settings and tells you how to connect one. Press **Esc** to skip it. You can watch it again any time: **Show the intro** in the tray menu, or **Show the intro again** in Settings.

## What it can do
- **Answer questions about what's on your screen**: "what does this error mean?", "where's the export button?", "summarize this page".
- **Teach you step by step**: ask "how do I…?" ("how do I export this as a PDF?", "walk me through turning on dark mode") and Pointy shows **one step at a time**: it circles the thing to click, says what to do, and waits while **you** do it. When you've clicked it (or typed, pressed the keys, or scrolled), it looks at the screen again and shows the next step, until it says you're done. Click the wrong thing and it gently points you back. The pill says **Your turn** while it waits. Esc stops; it gives up politely if you leave it for 2½ minutes. Pointy never clicks for you in this mode.
- **Point exactly**: the model only sees a shrunk screenshot, so its boxes are rough. Pointy asks Windows (UI Automation) what's really under that spot, and snaps the arrow, circle or click to the real button, field or menu item, matching its name when it can. This takes about 0.1 s. If nothing fits, it uses the model's box.
- **Just ask a follow-up**: after a spoken answer, Pointy keeps listening for 6 seconds, so you can say "and how do I undo that?" without the hotkey. A soft coral ring breathes round the arrow and the pill says "Still listening" while it waits. Coughs, clicks and the "Thank you." that speech models hear in background noise are ignored. Turn it off in Settings → Talking to Pointy.
- **Translate your screen**: "translate this page to English", "what does this say in English?" Pointy lays each translation over the original text (headings, paragraphs, buttons), on paper-coloured labels that appear top to bottom. Esc or your next question removes them; they go by themselves after 2 minutes. To translate copied text instead, mention the clipboard ("translate what I copied").
- **Every monitor**: Pointy looks at the monitor your mouse is on, and the arrow, bubbles, drawings and cards work on every screen. The arrow can fly from one monitor to another.
- **Fast mode**: turn it on in Settings to send questions to a fast online vision model (Gemini by default) instead of your own model. Answers take a few seconds instead of 15–40 s. Your main model stays set up for when you turn it off.
- **Dictate anywhere**: hold **Ctrl + Alt**, speak, and let go. What you said is typed into whatever app you're in (email, chat, documents). Your clipboard is put back afterwards.
- **Open sites and apps, and search them**: "open YouTube", "I need the calculator", "search YouTube for lofi music", "google best laptops", "find shoes on Amazon". Searches open the site's own results page. Websites open in your browser and apps from your Start menu in one step, with no clicking around and no need to press Enter. Only apps already in your Start menu can be opened, and anything else goes to the top web result for that name.
- **Do things for you**: ask it to *do* something ("click Save", "open Settings and turn on dark mode") and it works one action at a time: open, click, type, press keys or scroll, then looks at the screen again before the next one. By default it circles each action first and waits: **Enter** does it, **Esc** stops (those two keys don't reach your app while it waits). Turn off "Ask before each action" in Settings for auto mode: each action shows for 1.5 s, and pressing Esc or moving your mouse stops it. It stops after 12 actions, stops if it repeats itself, and never types passwords or payment details. Pointy's own windows are hidden from its screenshots.
- **Web search**: when a question needs facts that aren't on your screen (latest versions, prices, news, anything recent), the model asks for a search. Pointy looks it up on DuckDuckGo (no key needed), reads the top two pages, answers, and lists its sources in the chat. Only the search words go to DuckDuckGo, never your screenshot. Turn it off in Settings.
- **Read the whole page**: for questions like "summarise this", "explain this article" or "read the whole page", Pointy copies the full text of the window you're working in (select all + copy, then your clipboard is put back), so it can answer about parts scrolled out of view. This only runs in browsers (Chrome, Edge, Firefox, Brave, Opera, Vivaldi), Word, Notepad and PDF readers. It never runs in terminals or unknown apps, and never if it can't bring your window to the front. The screenshot is taken first, and afterwards the page stays highlighted until you click.
- **Circle to ask**: while holding Ctrl + Shift to ask, loop your mouse around something ("what is this?") and a marigold line follows it. Pointy sends the screenshot with your circle outlined, so it knows exactly what you mean. On big screens (wider than about 2000 px) it also sends a sharp zoomed-in crop, so small text stays readable. Ordinary mouse movement while you talk doesn't count.
- **Remember you**: tell it lasting facts ("remember that I work at Webvoltz", "I prefer short answers") and it uses them in every answer. "Forget that…" removes a memory. The **Memory** tab in the notch lists everything it remembers, with a Forget link on each one. Memories are stored in `%APPDATA%\Pointy\memory.json` and sent to your model server with each question. It never stores passwords or card numbers.
- **Background tasks**: hand off a bigger job ("research the best local vision models and write me a report", "make a spreadsheet comparing these laptops") and keep working while Pointy does it. A worker searches the web, reads pages, and saves `.md` reports or `.csv` spreadsheets (they open in Excel) into `Documents\Pointy\Tasks\<date> <job>\`. Progress shows in the chat with a **Stop task** link; when it's done Pointy tells you, and the chat has an **Open folder** link. The worker can only search, read web pages, and write files in its own folder: no programs, no other files on your PC. One task runs at a time; others wait their turn.
- **Starts talking sooner**: answers are streamed, so Pointy starts speaking as soon as the first spoken line is written, while the model is still writing the explanation, steps or drawing.
- **Explain with a drawing**: ask how something works, or ask for a diagram or chart, and Pointy sketches it on an ink-blue card in the middle of the screen. It can draw a **flow** (boxes and arrows), a **timeline**, a **mind map**, **bar**, **pie** and **line charts**, and **pictures** of things ("draw a ship"). A picture is a second request to the model for a line drawing (SVG), so it takes longer (about 30-60 s on an 8B model), and how good it looks depends on the model. For flows, timelines and mind maps, each part is drawn while the voice explains it, with the arrow holding the pen. The card stays up for about 20 s; Esc or your next question clears it.
- **Draw on your screen**: ask it to mark things up ("draw a circle here and write 'check'", "cross out the due date and write 'paid'") and it draws circles, boxes, underlines, lines, arrows, ticks, crosses and **handwritten notes** right on the screen. "Here" means where your mouse is.
- **Quick actions on selected text**: select text anywhere (code, an email, a paragraph in another language) and press **Ctrl + Shift + Space**. A small menu opens by the mouse: **Explain**, **Summarise**, **Translate to English**, **Rewrite it better** and **Write a reply** (those two put the result on your clipboard, ready to paste), or type any question about the text. Pick with the mouse, the number keys 1-5, or the arrows and Enter; Esc or a click elsewhere closes it. Pointy copies the selection and puts your clipboard back. In terminals it copies with Ctrl + Shift + C, so a running program is never stopped.
- **Chat history and search**: your conversations stay in the Chat tab after a restart, grouped by day (Today, Yesterday, Mon 3 Nov...), and the search box at the top finds any message, highlighting the words. They're kept on this PC in `%APPDATA%\Pointy\history.jsonl` (the last 3,000 messages). **Clear conversation** wipes them. The model doesn't see old conversations: each start of Pointy is a fresh conversation.
- **Reminders and timers**: "remind me in 20 minutes to call Ravi", "set a timer for 5 minutes", "remind me at 6 pm to leave". Pointy says it out loud when it's due, even after a restart (they're saved in `%APPDATA%\Pointy\reminders.json`). The next one shows in the pill, and the **Memory & reminders** tab lists them with a Cancel link.
- **Clipboard helper**: "rewrite what I copied more politely", "translate my clipboard to Hindi", "make this a table and copy it". The result goes on your clipboard, ready to paste. Pointy only reads your clipboard when you mention copying, the clipboard or pasting.
- **"Hey Pointy"**: turn on "Start when I say Hey Pointy" in Settings and just talk: "Hey Pointy, what's this error?". It records until you stop talking for about a second. The listening runs on your PC only (a small speech model checks for the name, and only while someone is speaking), and it ignores Pointy's own voice.
- **Faster follow-ups**: ask "tell me more" or "why?" while the screen hasn't changed, and Pointy continues the same request instead of sending a new screenshot, so the model server can reuse its work on the image. In one test a follow-up took 13 s; the same question with a fresh screenshot took 34 s, though that answer was also longer.
- **Watch mode**: "tell me when the download finishes", "let me know when the tests are done". Pointy looks at the screen every few seconds and speaks up when it happens. "Stop watching" stops it; it gives up after 2 hours.
- **Shows what it hears**: while you hold the key, the bubble shows your words as you speak, so you can spot a mishearing before it answers. After you let go, it shows what it heard until the answer comes.
- **Natural voice**: answers are read by a natural-sounding neural voice that runs on your PC (no internet needed after a one-time ~63 MB download). Pick Lessac, Ryan or Amy (US) or Jenny or Alan (UK) in Settings, or a Windows voice.
- **Draw on your screen**: answers can come with up to 5 steps. For each step the arrow flies over and draws a hand-drawn **circle**, **box**, **underline** or **arrow** around the right thing while it speaks that step. The drawing fades when the answer ends. Press Esc, or start a new question, to stop it.
- **Point at things**: the marigold arrow flies along a curve to the button or menu it's describing, lands with a ripple, and opens a bubble. The words appear in time with the voice. Press **Esc** to cancel a question that's still thinking, or to dismiss an answer.
- **Talk back** in a Windows voice. You can pick the voice and speed.
- **Take typed questions** in the notch's Chat tab, which helps when you can't talk out loud.
- **Remember the last few exchanges**, so follow-ups like "and then what?" work.
- **Live in a notch at the top center of the screen**, out of the way until you need it: it stays hidden (so browser tabs under it still click), and slides down when you push the mouse against the top edge in the middle of the screen, while Pointy listens, thinks, works or teaches, and for a few seconds when something new comes in. It shows the status (Ready, Listening, Thinking, Paused). Click it to expand into Chat, Memory and Settings. Click anywhere else, press Esc, or use the chevron to fold it back. It never opens by itself: when an answer comes with a full written explanation, the pill says "Full answer ready: click to read". It hides while a fullscreen game, video or slideshow is in front. Starting Pointy a second time just opens the running one's notch. The tray menu has Open, **Pause listening** and Quit.

The arrow is marigold when ready and shows a coral ring that moves with your voice while listening. A bubble of dots means it's thinking, and it turns grey when paused.

The buddy, its bubble and the drawings live in a see-through, click-through layer over the screen, so they never get in the way of your mouse. How all the code fits together is explained in [HOW_IT_WORKS.md](HOW_IT_WORKS.md).

## What it can't do (yet)
- Connect to your accounts (Gmail, Calendar, Notion).
- Run long jobs on your PC: background tasks can only search the web and write files in their own folder.

## Setup
You need Python 3.12 and [Node.js](https://nodejs.org) 22.12 or newer (the windows are an Electron app).
```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
py pointy.py
```
The first start runs `npm install` in `ui\`, which downloads Electron (about 100 MB). After that, `py pointy.py` (or `npm start` inside `ui\`) opens Pointy, and the console shows the log. Ctrl + C in the console, or Quit in the tray menu, closes it.

## Choosing the brain
Open the **Settings** tab, pick a provider, press ↻ to list its models, then press **Test connection** and **Save**.

**Fast mode** (top of Settings) is a second brain for when speed matters more than privacy. Turn it on, pick a provider (Gemini is the default: get a key at [aistudio.google.com/apikey](https://aistudio.google.com/apikey)), paste the key, press ↻ to list its models, then **Test fast model** and **Save**. The test says how long the answer took. Fast mode sends your screenshots to that service, and the Settings page says so.

| Provider | Notes |
|---|---|
| Ollama (default) | Run `ollama pull qwen3-vl:8b-instruct` first. On a PC without a GPU, use `qwen3-vl:2b-instruct` (about 100 s per question on a 4-core laptop CPU) |
| LM Studio, llama.cpp, vLLM | Start their server, then pick the matching provider |
| Another PC on your network | Choose Custom and enter `http://<pc-ip>:11434/v1`. On that PC, set `OLLAMA_HOST=0.0.0.0` |
| OpenAI, OpenRouter, Groq, Gemini | Paste your API key. It's saved in Windows Credential Manager, not in a file |

The model **must accept images**. Use an **instruct** (non-thinking) model. Thinking models can spend the whole answer budget thinking and return nothing. In tests, Qwen3-VL pointed within a few pixels, while Gemma 3 and Qwen2.5-VL missed by hundreds.

Settings are saved in `%APPDATA%\Pointy\config.json`.

## Privacy
Every question sends a screenshot of your main screen to the server you chose. With a local server it never leaves your PC. The Settings tab shows where screenshots go for the current server.

## Which computer runs the model
Pointy's instructions are now about 1,400 tokens, plus a screenshot, per question. A GPU (or an Apple Silicon Mac) answers in about 10 s. A 4-core laptop CPU is too slow: even a 2B model doesn't finish within Pointy's 5-minute limit. Use a GPU machine over your network or a tunnel, or an online model.

## Model server tips
- **Keep the model loaded:** by default Ollama unloads a model after 5 idle minutes, and reloading takes several seconds. Set `OLLAMA_KEEP_ALIVE=1h` (or `-1` for always) on the server.
- **Warm-up:** when you start holding Ctrl + Shift, Pointy sends a tiny request so the server loads the model and caches Pointy's instructions (its KV cache) while you're still talking. Measured: a cold model went from 17.2 s to 11.0 s per answer, the same as a warm one.

## Model context size
Page reading and web search add a lot of text to a question. Ollama's default context window (4,096 tokens) is too small for that, so Pointy trims the extra text to fit and says so in the chat. For full answers, start Ollama on the model server with a bigger window:
```
OLLAMA_CONTEXT_LENGTH=16384 ollama serve
```
(On Windows: `setx OLLAMA_CONTEXT_LENGTH 16384`, then restart Ollama. An 8B model at 16K needs about 2 GB more memory.)

## Speech model
Pointy listens for its own words (draw, circle, diagram, chart, and so on), so they're less likely to be misheard. A small, fast model (`tiny.en`) shows your words live while you speak; the model below does the accurate final transcription.

Settings → Speech model. `small.en` is the default (about 6 s for a 7 s question on a 4-core laptop CPU). Use `small` or `medium` if you mix Hindi or another language into your English; they translate what you say into English for the model. `base.en` is faster but mishears more.

## When something goes wrong
Pointy writes to `%APPDATA%\Pointy\pointy.log`: what it heard, how long speech-to-text took, the model's answer and steps, how long the model took, and any errors. Check there first.

- **No microphone:** Pointy keeps running and you can type questions. It checks every few seconds and reconnects when a mic appears.
- **GPU problems with speech-to-text:** if the CUDA libraries are missing, Pointy switches to the CPU on its own and logs why.

## Check
`.venv\Scripts\python test_pointy.py` runs 83 checks against fake servers: no model, microphone or screen needed. See [HOW_IT_WORKS.md](HOW_IT_WORKS.md) for what they cover.
