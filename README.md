# Pointy

A screen buddy for Windows. Hold the hotkey, talk, and let go. Pointy looks at your screen, answers out loud, and flies a little cursor to whatever it's talking about.

## What it can do
- **Answer questions about what's on your screen**: "what does this error mean?", "where's the export button?", "summarize this page".
- **Point at things**: the buddy cursor flies to the button or menu it's describing and shows a label and speech bubble.
- **Talk back** in a Windows voice. You can pick the voice and speed.
- **Take typed questions** in the Chat tab, which helps when you can't talk out loud.
- **Remember the last few exchanges**, so follow-ups like "and then what?" work.
- **Live in the tray**: closing the window hides it. The tray menu has Open, **Pause listening** and Quit.

The buddy is blue when ready, red while listening, amber while thinking, and grey when paused.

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
| Ollama (default) | Run `ollama pull qwen3-vl:8b` first |
| LM Studio, llama.cpp, vLLM | Start their server, then pick the matching provider |
| Another PC on your network | Choose Custom and enter `http://<pc-ip>:11434/v1`. On that PC, set `OLLAMA_HOST=0.0.0.0` |
| OpenAI, OpenRouter, Groq, Gemini | Paste your API key. It's saved in Windows Credential Manager, not in a file |

The model **must accept images**. Pointing works best with models trained to locate things on screen, such as the Qwen-VL family.

Settings are saved in `%APPDATA%\Pointy\config.json`.

## Check
`.venv\Scripts\python test_pointy.py` tests the model connection, reading the model's reply, and pointing, all against a fake server.
