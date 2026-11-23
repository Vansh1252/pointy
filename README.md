<p align="center"><img src="docs/media/banner.jpg" alt="Pointy: the marigold arrow next to its name" width="100%"></p>

<p align="center"><b>An AI buddy for Windows that sees your screen, points at things, and talks you through them.</b></p>

<p align="center">
  <img src="https://img.shields.io/badge/Windows-10%20%7C%2011-2f6fed" alt="Windows 10 and 11">
  <img src="https://img.shields.io/badge/Python-3.12-3776ab" alt="Python 3.12">
  <img src="https://img.shields.io/badge/Electron-45-47848f" alt="Electron 45">
  <img src="https://img.shields.io/badge/AI-your%20own%20model%20or%20online-f5b700" alt="Your own AI model, or an online one">
</p>

<p align="center">
  <a href="docs/media/pointy-demo.mp4"><img src="docs/media/pointy-demo.gif" alt="Pointy in action: asked where the export button is, the arrow flies to it and circles it" width="860"></a><br>
  <a href="docs/media/pointy-demo.mp4"><b>▶ Watch the 1-minute demo</b></a>
</p>

Hold **Ctrl + Shift**, ask out loud, and let go. Pointy looks at your screen, answers in a natural voice, and flies a little marigold arrow to whatever it's talking about. Ask "how do I…?" and it teaches you one step at a time while you do it. It runs on your own AI model, or a fast online one.

## Get started

You need Python 3.12 and [Node.js](https://nodejs.org) 22.12 or newer.

```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
py pointy.py
```

The first start downloads Electron (about 100 MB), then Pointy gives you a one-minute spoken tour: the arrow flies to each thing and explains it, and then it's your turn to ask a real question. If no AI model is connected yet, the tour ends in Settings and tells you how ([Choosing the brain](#choosing-the-brain)). Press **Esc** to skip it; **Show the intro** in the tray menu plays it again.

Ctrl + C in the console, or **Quit** in the tray menu, closes Pointy.

### Make a one-click installer
To give Pointy to someone without Python or Node, build `Pointy-Setup-<version>.exe`:

```
.venv\Scripts\python build_installer.py
```

It bundles its own Python with every package, so the person installing needs nothing else. The installer needs no admin rights: it installs for the current user, adds Start menu and desktop shortcuts, starts Pointy, and from then on Pointy starts with Windows (turn that off in Settings → Behaviour). Windows SmartScreen will warn that the installer is from an unknown publisher until it's code-signed: **More info → Run anyway**. Speech and voice models still download the first time they're used.

**Updates reach installed copies on their own.** Pointy checks this repo's GitHub Releases when it starts and every 6 hours, downloads a newer version in the background, and installs it when Pointy closes (or right away from **Restart to update** in the tray). To ship one, bump `version` in `ui/package.json`, build, and attach three files from `ui\dist` to a release tagged with that version:

```
gh release create v2.1.0 ui\dist\Pointy-Setup-2.1.0.exe ui\dist\Pointy-Setup-2.1.0.exe.blockmap ui\dist\latest.yml
```

The repo has to be public for installed copies to see its releases.

## What it looks like

<table>
  <tr>
    <td width="50%"><img src="docs/media/teach.jpg" alt="Teach mode: step 2 of 3, the arrow circles Save in a dialog"></td>
    <td width="50%"><img src="docs/media/draw.jpg" alt="A pie chart Pointy drew to explain where the week goes"></td>
  </tr>
  <tr>
    <td><b>It teaches you, one step at a time.</b> Ask "how do I export this as a PDF?" It circles the first thing to click, waits while you do it, then looks again and shows the next step.</td>
    <td><b>Explains with a drawing.</b> Flows, timelines, mind maps and bar, pie and line charts, drawn on a card while it talks.</td>
  </tr>
  <tr>
    <td><img src="docs/media/quick.jpg" alt="The quick-actions menu on selected text, and the rewritten message on the clipboard"></td>
    <td><img src="docs/media/translate.jpg" alt="A Spanish sign-in page with English labels laid over the text"></td>
  </tr>
  <tr>
    <td><b>Quick actions on selected text.</b> Select anything and press <b>Ctrl + Shift + Space</b>: explain, summarise, translate, or rewrite it straight onto your clipboard.</td>
    <td><b>Translates your screen, in place.</b> "Translate this page to English" lays the translations over the original text.</td>
  </tr>
</table>

You can change the ask key in Settings (Ctrl + Alt, Right Ctrl, Right Alt, F8 or Scroll Lock). A quick tap does nothing, and if you press another key while holding them (like Ctrl + Shift + T in a browser), Pointy assumes you're using a shortcut and stops listening.

## What it can do

### Ask, and get shown
- **Answer questions about what's on your screen**: "what does this error mean?", "where's the export button?", "summarise this page".
- **Point at things, exactly**: the arrow flies along a curve to the button or menu it means, lands with a ripple, and opens a bubble whose words appear in time with the voice. Answers can come with up to 5 steps, each one circled, boxed, underlined or arrowed while it's spoken. The model only sees a shrunk screenshot, so its boxes are rough: Pointy asks Windows (UI Automation) what's really under that spot and snaps to the real button, field or menu item, matching its name when it can (about 0.1 s).
- **The whole explanation, on screen and out loud**: when an answer needs more than a sentence ("explain this page", "what is PyTorch?"), a card opens beside your work with the full explanation: headings, lists and the steps on screen. Pointy reads all of it aloud, lighting each paragraph as it goes, then points at what it talked about. **Esc** or the card's close button stops it; asking something new replaces it. Like the buddy, the card is left out of screenshots.
- **Circle to ask**: while holding the keys, loop your mouse around something ("what is this?") and a marigold line follows it. Pointy sends the screenshot with your circle outlined. On big screens it also sends a sharp zoomed-in crop, so small text stays readable.
- **Shows what it hears**: the bubble shows your words live as you speak, so you can spot a mishearing before it answers.
- **Starts talking sooner**: answers are streamed, so the voice starts as soon as the first line is written.
- **Interrupt by talking**: start talking while Pointy is speaking ("wait, how do I install it?") and it stops at once and listens; what you said becomes the next question. It works through speakers, not just headphones: Pointy writes down what the microphone hears and compares it with what it's saying itself, so its own voice coming back from the speakers doesn't count as you. Turn it off in Settings → Talking to Pointy.
- **Just ask a follow-up**: after a spoken answer it keeps listening for 6 seconds, so you can say "and how do I undo that?" without the hotkey (a soft coral ring breathes round the arrow while it waits). Coughs, clicks and the "Thank you." that speech models hear in background noise are ignored. On an unchanged screen a follow-up reuses the same request, so it's faster (13 s instead of 34 s in one test).
- **Web search**: when a question needs facts that aren't on your screen, Pointy searches DuckDuckGo (no key needed), reads the top pages, answers, and lists its sources. Your screenshot never goes to the search: DuckDuckGo gets the search words (which the model writes, so they can include something from your screen), and the top two result pages see an ordinary visit from your PC. It only ever fetches public web addresses, never this PC or your local network.
- **Read the whole page**: "summarise this", "explain this article": in browsers, Word, Notepad and PDF readers it copies the full text of the window (then puts your clipboard back), so it can answer about parts scrolled out of view. Never in terminals or unknown apps.

### Learn
- **Teach mode**: ask "how do I…?" and Pointy shows one step at a time: it circles the thing, says what to do, and waits while **you** do it (a click, typing, keys or a scroll), then looks again and shows the next step until you're done. Click the wrong thing and it gently points you back. The pill says **Your turn** while it waits. It never clicks for you in this mode.
- **Explain with a drawing**: a flow (boxes and arrows), a timeline, a mind map, bar, pie and line charts, or a picture of a thing ("draw a ship"), drawn part by part while the voice explains it, with the arrow holding the pen. A picture is a second request to the model, so it takes longer.
- **Draw on your screen**: "draw a circle here and write 'check'", "cross out the due date and write 'paid'": circles, boxes, underlines, arrows, ticks, crosses and handwritten notes. "Here" means where your mouse is.
- **Translate your screen**: "translate this page to English", "what does this say in English?" Each translation is laid over the original text on a paper label. Esc or your next question removes them.
- **Quick actions on selected text**: select text anywhere and press **Ctrl + Shift + Space**. A small menu opens by the mouse: **Explain**, **Summarise**, **Translate to English**, **Rewrite it better** and **Write a reply** (those two land on your clipboard, ready to paste), or type any question about it. Pick with the mouse, the keys 1-5, or the arrows and Enter. In terminals it copies with Ctrl + Shift + C, so a running program is never stopped.
- **Type to ask**: press **Ctrl + Shift + Space** with nothing selected, and a box opens by the mouse to type a question about your screen. For quiet offices, late nights, or a PC without a microphone.
- **Clipboard helper**: "rewrite what I copied more politely", "make this a table and copy it". Pointy only reads your clipboard when you mention copying, the clipboard or pasting.

### Get things done
- **Make me something**: "make a 3D solar system", "make a spaceship flying in space", "animate how a heart pumps", "make me a 25-minute focus timer", "build a unit converter". Pointy builds it as a small live page. Then just say what to change ("fewer stars", "make the earth bigger", "fix it") and it changes that page. 3D scenes fill the screen and are built from Pointy's own 3D kit, so even a small model's solar system has a glowing sun, textured planets (oceans and clouds, gas bands, craters, rings, moons), stars and labels. Tools and 2D animations float see-through over your screen instead. You watch it being made: the window opens within seconds and each part appears as soon as it's written (the sun, then the planets, then their orbits, then the controls), while a card beside it ticks the steps off. A one-minute build never looks stuck. Close it with **x** or **Esc**. If the page crashes on opening (small models sometimes call a three.js function that doesn't exist), Pointy sends the error back to the model once and reloads the fixed page. The page runs locked down: no internet, no files, no access to Pointy or your PC. 3D scenes come out much better with Fast mode on; the small local model manages simple animations and tools.
- **Do it for you**: "click Save", "open Settings and turn on dark mode". "Play Khat" opens the song on YouTube already playing, and web jobs (a search, directions, an email draft) go straight to the page with the result. It remembers how it did a task, so asking for the same thing again is done in seconds, without the model. It works one action at a time (open, play, click, type, press keys or scroll), looking at the screen again before each one. It checks its own work: if a click changed nothing on screen, it knows and tries another way, and before saying "Done" it looks once more to make sure the task really finished (if it hasn't, it carries on with what's missing, and if it still can't, it says it didn't work instead of "Done"). A remembered task that no longer works is forgotten and worked out again. By default it just does it: it circles each action and goes ahead after 1.5 s, and **Esc** or moving the mouse stops it. Turn on "Ask before each action" in Settings to have it wait for **Enter** each time. Either way, opening something Pointy chose by itself, and typing or pressing keys in a terminal, wait for **Enter**. It only acts when your own words ask it to (a web page saying "open this" doesn't count), never opens terminals or system tools, stops after 12 actions or if it repeats itself, and refuses to type into a password box (it checks the box itself, through Windows). If you don't answer within a minute, it stops.
- **Show me once**: say "watch me open my mail" (or "let me show you how to file an expense"), do it yourself, and press **Esc**. Pointy watches your clicks, typing and key presses and saves the task by the names of the buttons and fields you used, so it still works when the window has moved. Opening or switching to another app is saved too, so a routine can span several apps. Then say "open my mail" and Pointy does it, with no model involved. Show it again to replace it. What you type in a password box is never recorded, and clicks on things without a name (a canvas, a terminal) can't be repeated: Pointy tells you how many it skipped.
- **Plain commands are instant**: "open YouTube", "I need the calculator", "search Amazon for running shoes", "google best laptops", "play some lofi music", "press enter", "scroll down". Pointy does these at once, without asking the model (a model call takes 5-30 s, and small models get them wrong surprisingly often). Anything about what's on screen ("open it", "play the video") still goes to the model.
- **Windows settings by name**: "volume to 30", "mute", "make it brighter", "dark mode", "turn on Bluetooth", "turn Wi-Fi off", "lock my PC", "open display settings". Done at once, without the model, and Pointy tells you what the setting is now ("Volume is at 30."). Brightness works on a laptop's own screen; a separate monitor has its own buttons. Airplane mode, night light and hotspot open their settings page instead, because Windows has no safe switch for them.
- **Find my files**: "open the PDF I downloaded yesterday", "find my resume", "open my latest download", "where is my budget spreadsheet", "open downloads". Pointy looks in your Downloads, Desktop, Documents, Pictures, Videos and Music folders by name, kind (PDF, Word, Excel, image, video...) and date (today, yesterday, this week, last week). "Open" opens the newest match; "find" and "where is" show it in File Explorer. It never opens programs or scripts this way, and nothing leaves your PC.
- **Message people**: "send on it to Viral on WhatsApp", "message Jainil on ClickUp I'm running late". Pointy brings up the app (WhatsApp, Slack, ClickUp, Teams, Discord, Telegram, Messenger or Instagram, installed or in the browser), searches for the person, opens their chat and types the message, checking each step on screen. It sends only when you press **Enter**; Esc leaves it typed but unsent. Then it remembers "Viral is on WhatsApp.", so next time "message Viral hi" is enough (it's in the Memory tab, where you can forget it). If it can't find the person, it says so and sends nothing.
- **Open sites and apps, and search them**: "open YouTube", "I need the calculator", "search YouTube for lofi music", "google best laptops". One step, no clicking around.
- **Dictate anywhere**: hold **Ctrl + Alt**, speak, and let go: what you said is typed into the app you're in. Your clipboard is put back afterwards.
- **Meeting helper**: "take notes of this meeting" writes down the call as it happens: what the others say (whatever your PC is playing: Zoom, Meet, Teams, a video) and what you say into the microphone, with the speech model on your PC. While it runs, "what did they just say?" repeats the last thing someone said, and the pill shows **Taking meeting notes**. "Stop the meeting notes" ends it. Then ask "summarise the meeting", "what are my action items?" or "what did they say about the budget?" and the model answers from the transcript. Each meeting is saved as it goes in `Documents\Pointy\Meetings\`. Tell the people in the call you're taking notes.
- **Background tasks**: "research the best local vision models and write me a report", "make a spreadsheet comparing these laptops". A worker searches, reads, and saves `.md` reports or `.csv` spreadsheets into `Documents\Pointy\Tasks\` while you keep working, with a **Stop task** link in the chat. It can only search, read web pages and write in its own folder.
- **Reminders and timers**: "remind me in 20 minutes to call Ravi", "set a timer for 5 minutes", "remind me tomorrow at 9 to send the report", "remind me to drink water every day at 11". Set at once, without the model, and spoken when due, even after a restart.
- **Routines on a schedule**: "every weekday at 9 open my mail", "every morning play some lofi", "turn on dark mode at 7 pm", "open YouTube every Monday at 10". When it's time, Pointy says "Routine: ..." and does it, exactly as if you'd asked then, so a task you showed it ("watch me open my mail") works as a routine too. A routine missed while Pointy was off isn't run late: it tells you instead. Routines are listed and cancelled in the **Memory & reminders** tab.
- **Media keys**: "pause", "resume", "next song", "skip", "previous track". Works with Spotify, YouTube, any player that answers the keyboard's media keys.
- **Windows and tabs**: "put Chrome on the left and VS Code on the right", "show Chrome and Notepad side by side", "snap this to the left", "switch to WhatsApp", "minimise everything", "maximise Chrome", "close Notepad", "new tab", "close this tab", "reopen the closed tab". Windows are found by their app or title; "this" is the window in front. Closing asks the app to close, so it can still ask you to save.
- **PC health**: "how's my battery?", "why is my PC slow?" (how busy the processor is, and which apps use the most processor and memory, adding up all of Chrome's processes as one), "what's eating my RAM?", "how much disk space is left?", "am I connected?", "what's my IP?". Read from Windows on your PC, in about a second.
- **Force close**: "close the frozen app" ends a window Windows marks Not responding; "force close Chrome" or "end task on Notepad" ends that app, like Task Manager's End task. It always waits for **Enter**, even in auto mode, because anything unsaved is lost, and it never ends Windows' own programs (File Explorer, the taskbar).
- **Quick notes**: "note: buy milk", "take a note that the meeting is at 4", "read my notes", "clear my notes". Kept on this PC, listed (with Delete) in the **Memory & reminders** tab, and sent to your model with each question like what Pointy remembers, so "when was that meeting I noted?" works. Don't note passwords.
- **Copy text from the screen**: "copy the text from this image", "copy the text on my screen", or circle something while holding the keys and say "copy the text from this". Pointy reads it with Windows' own text recognition (on your PC, about 0.2 s) and puts it on your clipboard, so you can copy out of pictures, videos, scanned PDFs, error dialogs and apps that won't let you select. Without a circle it reads the window under your mouse. Never from a private app.
- **Clipboard history**: "what did I copy earlier" lists your last copies; "paste what I copied before this" or "paste number 3" pastes one where your cursor is. Kept in memory only (gone when Pointy quits), never sent to the model unless you ask about it, and it skips copies from password managers and your private apps.
- **Focus timer**: "focus for 25 minutes", "start a pomodoro". Pointy tells you when the time is up. (Windows has no switch apps may use for Do Not Disturb, so turn that on yourself if you want it.)
- **Instant answers**: "what time is it", "what's the date", "what's 15% of 2400", "12 times 7", "30 celsius in fahrenheit", "how many cm in 6 feet". Answered at once, without the model (small models get sums wrong).
- **Weather**: "what's the weather?", "weather in Pune", "will it rain tomorrow?". Answered at once from Open-Meteo (free, no account): the city's name goes to its place search, then only the place's position goes to the forecast. The first city you ask about is remembered (change it with "my city is ..."). Temperatures are in Celsius.
- **Good morning briefing**: say "good morning" (or "brief me") and Pointy tells you the day and date, the weather, today's reminders, how many notes you have, and the battery if it's low.
- **Confetti**: share good news ("I passed my exam!", "we did it") and confetti falls over your screen.
- **Watch mode**: "tell me when the download finishes". Pointy looks every few seconds (asking the model only when the screen has changed) and speaks up when it happens. "Stop watching" stops it.

### Make it yours
- **Easy mode**: for people new to computers, older eyes, or anyone reading in a second language. A bigger speech bubble, a slower voice, and answers in short sentences with everyday words that describe things by how they look ("the blue Send button at the bottom right"). Settings → Behaviour.
- **Private apps**: Pointy never takes a screenshot while one of these can be seen on the screen it would capture (not just when it's the window in front), and never copies text out of them: password managers by default, and anything you add (your banking app, a work chat) in Settings → Privacy. **Pause listening** in the tray stops it hearing you altogether.
- **Remembers you**: "remember that I work at Webvoltz", "I prefer short answers". The **Memory & reminders** tab lists everything with a Forget link. Never passwords or card numbers.
- **Chat history and search**: conversations stay in the Chat tab after a restart, grouped by day, and the search box finds any message. Kept on this PC (`%APPDATA%\Pointy\history.jsonl`); **Clear conversation** wipes them.
- **Natural voices**: neural voices that run on your PC (Lessac, Ryan, Amy, Jenny, Alan), or any Windows voice, at the speed you like.
- **"Hey Pointy"**: turn it on in Settings and just talk. The listening runs on your PC only, and only while someone is speaking.
- **Fast mode**: send questions to a fast online vision model (Gemini by default) for answers in a few seconds. Your own model stays set up for when you turn it off.
- **Every monitor**: Pointy looks at the monitor your mouse is on, and the arrow can fly from one screen to another.
- **Out of the way**: the notch at the top centre stays hidden, so browser tabs under it still click. It slides down when you push the mouse against the top edge in the middle, while Pointy listens, thinks or teaches, and briefly when something new comes in. Click it for Chat, Memory and Settings. It hides over fullscreen games and videos. The tray menu has Open, **Pause listening**, Show the intro and Quit.

The arrow is marigold when ready, coral with a ring that moves with your voice while listening, and grey when paused. Everything Pointy draws lives in a see-through, click-through layer, so it never gets in the way of your mouse. How the code fits together is in [HOW_IT_WORKS.md](HOW_IT_WORKS.md).

### Not yet
- Connecting to your accounts (Gmail, Calendar, Notion).
- Long jobs on your PC beyond research: background tasks can only search the web and write files in their own folder.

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
Every question sends a screenshot of the monitor you're working on to the server you chose. With a local server it never leaves your PC. The Settings tab shows where screenshots go for the current server. Pointy's own windows are left out of its screenshots.

## Which computer runs the model
Pointy's instructions are about 1,400 tokens, plus a screenshot, per question. A GPU (or an Apple Silicon Mac) answers in about 10 s. A 4-core laptop CPU is too slow: even a 2B model doesn't finish within Pointy's 5-minute limit. Use a GPU machine over your network or a tunnel, an online model, or Fast mode.

## Model server tips
- **Keep the model loaded:** by default Ollama unloads a model after 5 idle minutes, and reloading takes several seconds. Set `OLLAMA_KEEP_ALIVE=1h` (or `-1` for always) on the server.
- **Warm-up:** when you start holding Ctrl + Shift, Pointy sends a tiny request so the server loads the model and caches Pointy's instructions while you're still talking. Measured: a cold model went from 17.2 s to 11.0 s per answer, the same as a warm one.
- **Where the time goes:** with Ollama, the log says how fast the model read the prompt and wrote the answer.

## Model context size
For Ollama, Pointy asks for an 8,192-token context with every request: enough for the instructions, a screenshot, the list of controls on screen and the answer. A smaller context is faster on a home graphics card (an 8B vision model on an 8 GB card writes about 20 words a second at 8K, and 15 at 16K). Long page text or web results are trimmed to fit, and Pointy says so in the chat. Other servers use their own context size; if theirs is smaller, Pointy trims the same way.

## Speech model
A small, fast model (`tiny.en`) shows your words live while you speak; the model below does the accurate final transcription. Pointy also listens for its own words (draw, circle, diagram, chart…), so they're less likely to be misheard.

Settings → Speech model. `small.en` is the default (about 6 s for a 7 s question on a 4-core laptop CPU). Use `small` or `medium` if you mix Hindi or another language into your English; they translate what you say into English for the model. `base.en` is faster but mishears more.

`sensevoice` is FunASR's SenseVoiceSmall (downloaded once, about 160 MB, run on your PC by `sherpa-onnx`, no PyTorch). In tests it was about 10 times faster than `small.en` (0.4 s instead of 4.8 s for a 5-second question) and just as accurate, better in background noise, and it writes numbers as digits ("20 minutes", "3D"). It doesn't take Pointy's word hints, and anything under a second is ignored, so a click is never taken for a question.

## How good is it? The task suite
`.venv\Scripts\python eval_tasks.py` runs 34 things people say ("play some lofi music", "send on it to Viral on WhatsApp", "make a 3D solar system", "what's on my screen?") through Pointy's real pipeline on your model, and prints how many came out right. Nothing is opened, clicked, sent or spoken while it runs, and the model sees a plain desktop, not your screen. Results are saved in `evals\tasks\` to compare models and changes. Add words to run only matching cases (`eval_tasks.py message play`), or `--url` and `--model` to try another server.

## When something goes wrong
Pointy writes to `%APPDATA%\Pointy\pointy.log`: what it heard (and how loud), how long speech-to-text took, the model's answer and steps, how long the model took, and any errors. Check there first.

- **It goes back to Ready without answering:** the bubble says whether it heard nothing or couldn't make out the words. Check the microphone meter in Settings moves when you talk.
- **No microphone:** Pointy keeps running and you can type questions. It finds a mic plugged in later by itself.
- **GPU problems with speech-to-text:** if the CUDA libraries are missing, Pointy switches to the CPU on its own and logs why.

## Check
`.venv\Scripts\python test_pointy.py` runs 128 checks against fake servers: no model, microphone or screen needed. See [HOW_IT_WORKS.md](HOW_IT_WORKS.md) for what they cover.

The demo video is made with code, in [Remotion](https://www.remotion.dev): it recreates Pointy's look rather than recording the screen.
