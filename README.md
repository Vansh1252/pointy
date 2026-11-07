# Pointy

A screen buddy for Windows. Hold **Ctrl + Shift**, talk, and let go. Pointy looks at your screen, answers out loud, and flies a little cursor to whatever it's talking about.

You can change the shortcut in Settings (Ctrl + Alt, Right Ctrl, Right Alt, F8 or Scroll Lock). Tapping the keys quickly does nothing, and if you press another key while holding them (like Ctrl + Shift + T in a browser), Pointy assumes you're using a shortcut and stops listening.

## What it can do
- **Answer questions about what's on your screen**: "what does this error mean?", "where's the export button?", "summarize this page".
- **Dictate anywhere**: hold **Ctrl + Alt**, speak, and let go. What you said is typed into whatever app you're in (email, chat, documents). Your clipboard is put back afterwards.
- **Do things for you**: ask it to *do* something ("click Save", "open Settings and turn on dark mode") and it works one action at a time: click, type, press keys or scroll, then looks at the screen again before the next one. By default it circles each action first and waits: **Enter** does it, **Esc** stops (those two keys don't reach your app while it waits). Turn off "Ask before each action" in Settings for auto mode: each action shows for 1.5 s, and pressing Esc or moving your mouse stops it. It stops after 12 actions, stops if it repeats itself, and never types passwords or payment details. Pointy's own windows are hidden from its screenshots.
- **Read the whole page**: for questions like "summarise this", "explain this article" or "read the whole page", Pointy copies the full text of the window you're working in (select all + copy, then your clipboard is put back), so it can answer about parts scrolled out of view. This only runs in browsers (Chrome, Edge, Firefox, Brave, Opera, Vivaldi), Word, Notepad and PDF readers. It never runs in terminals or unknown apps, and never if it can't bring your window to the front. The screenshot is taken first, and afterwards the page stays highlighted until you click.
- **Circle to ask**: while holding Ctrl + Shift to ask, loop your mouse around something ("what is this?") and a marigold line follows it. Pointy sends the screenshot with your circle outlined, so it knows exactly what you mean. On big screens (wider than about 2000 px) it also sends a sharp zoomed-in crop, so small text stays readable. Ordinary mouse movement while you talk doesn't count.
- **Remember you**: tell it lasting facts ("remember that I work at Webvoltz", "I prefer short answers") and it uses them in every answer. "Forget that…" removes a memory. The **Memory** tab in the notch lists everything it remembers, with a Forget link on each one. Memories are stored in `%APPDATA%\Pointy\memory.json` and sent to your model server with each question. It never stores passwords or card numbers.
- **Draw on your screen**: answers can come with up to 5 steps. For each step the arrow flies over and draws a hand-drawn **circle**, **box**, **underline** or **arrow** around the right thing while it speaks that step. The drawing fades when the answer ends. Press Esc, or start a new question, to stop it.
- **Point at things**: the marigold arrow flies along a curve to the button or menu it's describing, lands with a ripple, and opens a bubble. The words appear in time with the voice. Press **Esc** to cancel a question that's still thinking, or to dismiss an answer.
- **Talk back** in a Windows voice. You can pick the voice and speed.
- **Take typed questions** in the notch's Chat tab, which helps when you can't talk out loud.
- **Remember the last few exchanges**, so follow-ups like "and then what?" work.
- **Live in a notch at the top center of the screen**: a small pill shows the status (Ready, Listening, Thinking, Paused). Click it to expand into Chat and Settings. Click anywhere else, press Esc, or use the chevron to fold it back. The tray menu has Open, **Pause listening** and Quit.

The arrow is marigold when ready and shows a coral ring that moves with your voice while listening. A bubble of dots means it's thinking, and it turns grey when paused.

The buddy's code is in `buddy.py`. It draws a small see-through window that moves with the arrow, so it never covers your screen.

## What it can't do (yet)
- Click or type for you. It only points and explains.
- See more than your main monitor.
- Wake up when you say its name. You use the hotkey.

## Setup
```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\pythonw pointy.py
```
Use `pythonw` to run without a console window, or `python` to see logs.

## Choosing the brain
Open the **Settings** tab, pick a provider, press ↻ to list its models, then press **Test connection** and **Save**.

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

## Speech model
Settings → Speech model. `small.en` is the default (about 6 s for a 7 s question on a 4-core laptop CPU). Use `small` or `medium` if you mix Hindi or another language into your English; they translate what you say into English for the model. `base.en` is faster but mishears more.

## When something goes wrong
Pointy writes to `%APPDATA%\Pointy\pointy.log`: what it heard, how long speech-to-text took, the model's answer and steps, how long the model took, and any errors. Check there first, especially when running with `pythonw`, which shows no console.

- **No microphone:** Pointy keeps running and you can type questions. It checks every few seconds and reconnects when a mic appears.
- **GPU problems with speech-to-text:** if the CUDA libraries are missing, Pointy switches to the CPU on its own and logs why.

## Check
`.venv\Scripts\python test_pointy.py` tests the model connection, reading the model's reply, and pointing, all against a fake server.
