"""Background tasks: a small agent that works on a bigger job (research, a report, a spreadsheet)
while the user keeps using Pointy.

Deliberately limited: it can search the web, read web pages, and read/write files inside its own task
folder. No shell, no access to the rest of the PC, so a confused model can't break anything.
Pointy passes in the functions it needs (chat, search, fetch), so this file has no Pointy imports.
"""
import json
import re
import time
from pathlib import Path

TOOLS = ("search", "read_url", "write_file", "read_file", "list_files", "finish")
MAX_TURNS = 14
EXTENSIONS = (".md", ".txt", ".csv", ".json")  # no .html: it would open in the browser from a local file
RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(10)), *(f"lpt{i}" for i in range(10))}
RESULT_CHARS = 4000   # how much of a tool result the model sees on the next turn
OLD_RESULT_CHARS = 500  # older results are shortened so long jobs fit in the model's context

SYSTEM = """You are Pointy's background worker. You finish one job for the user, then report back.
Job: {task}
Today is {date}. Files you write go in your own folder; you can't touch anything else on the PC.

Each turn, reply with ONLY a JSON object that picks one tool:
{{"thought": str, "tool": str, "query": str, "url": str, "name": str, "content": str, "summary": str}}
- "search": search the web for "query". You get titles, links and snippets back.
- "read_url": read the text of the web page at "url" (use links from your search results).
- "write_file": save "content" as the file "name" in your folder. Use .md for reports and notes, .csv for
  tables and spreadsheets (comma-separated, header row first). Writing the same name again replaces it.
- "read_file": read back a file from your folder. "list_files": list your folder.
- "finish": you're done. "summary" is 1-3 sentences for the user: what you made and the key finding.
Keep "thought" to one short sentence and leave unused fields "". Search before stating facts you aren't
sure of, and end reports with the links you used. Save your work to a file before you finish.
You have {turns} turns at most."""

SCHEMA = {
    "type": "object",
    "properties": {
        "thought": {"type": "string"},
        "tool": {"type": "string", "enum": list(TOOLS)},
        "query": {"type": "string"},
        "url": {"type": "string"},
        "name": {"type": "string"},
        "content": {"type": "string"},
        "summary": {"type": "string"},
    },
    "required": ["thought", "tool", "query", "url", "name", "content", "summary"],
    "additionalProperties": False,
}


def safe_name(name):
    """A plain file name inside the task folder: no folders, no tricks, a known extension."""
    name = re.sub(r"[^\w\-. ]", "", Path(str(name)).name).strip(" .")[:80] or "notes.md"
    if name.split(".")[0].lower() in RESERVED:  # Windows device names, e.g. "con.md"
        name = "file-" + name
    return name if name.lower().endswith(EXTENSIONS) else name + ".md"


def defuse_csv(text):
    """Spreadsheet cells starting with = + - @ run as formulas in Excel (a model could write a harmful one):
    such cells get a leading ' so they show as text. Numbers like -5 stay numbers."""
    def cell(c):
        s = c.strip().strip('"')
        return "'" + c if s[:1] in "=+-@" and not re.fullmatch(r"[-+]?[\d.,]+%?", s) else c
    return "\n".join(",".join(cell(c) for c in line.split(",")) for line in text.split("\n"))


def task_folder(root, task):
    slug = re.sub(r"[^\w\- ]", "", task)[:40].strip() or "task"
    folder = Path(root) / f"{time.strftime('%Y-%m-%d %H%M')} {slug}"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def run_tool(step, folder, search, fetch):
    """Do one tool call; returns the text the model sees next."""
    tool = step.get("tool")
    if tool == "search":
        results = search(step.get("query", ""))
        if not results:
            return "No results. Try different words."
        return "\n".join(f"[{i}] {r['title']}\n{r['url']}\n{r['snippet']}" for i, r in enumerate(results, 1))
    if tool == "read_url":
        url = step.get("url", "")
        if not url.startswith(("http://", "https://")):
            return "That isn't a web link. Use a link from the search results."
        return fetch(url) or "Couldn't read that page (it may need JavaScript, or blocks robots). Try another link."
    if tool == "write_file":
        path = folder / safe_name(step.get("name"))
        content = step.get("content", "")[:200_000]
        path.write_text(defuse_csv(content) if path.suffix.lower() == ".csv" else content, encoding="utf-8")
        return f"Saved {path.name} ({len(step.get('content', ''))} characters)."
    if tool == "read_file":
        path = folder / safe_name(step.get("name"))
        return path.read_text(encoding="utf-8")[:RESULT_CHARS] if path.exists() else f"There's no file called {path.name}."
    if tool == "list_files":
        return "\n".join(p.name for p in sorted(folder.iterdir())) or "The folder is empty."
    return "Unknown tool."


def describe(step):
    """One line for the chat, so the user can see what the worker is doing."""
    tool = step.get("tool")
    return {"search": lambda: f"Searching \"{step.get('query', '')}\"",
            "read_url": lambda: f"Reading {step.get('url', '')[:70]}",
            "write_file": lambda: f"Writing {safe_name(step.get('name'))}",
            "read_file": lambda: f"Checking {safe_name(step.get('name'))}",
            "list_files": lambda: "Checking its files"}.get(tool, lambda: "Thinking")()


def run_task(task, folder, chat, search, fetch, parse, progress, stop, model):
    """Work on `task` until the model finishes, it runs out of turns, or `stop` is set.
    Returns {"ok", "summary", "files", "turns"}."""
    folder = Path(folder)
    messages = [{"role": "system", "content": SYSTEM.format(task=task, date=time.strftime("%d %B %Y"), turns=MAX_TURNS)},
                {"role": "user", "content": "Start the job."}]
    result_at = []  # indexes of tool-result messages, so old ones can be shortened
    for turn in range(1, MAX_TURNS + 1):
        if stop.is_set():
            return {"ok": False, "summary": "Stopped before it was finished.", "files": _files(folder), "turns": turn - 1}
        for i in result_at[:-2]:  # keep the last two results whole, shorten the rest
            content = messages[i]["content"]
            if len(content) > OLD_RESULT_CHARS:
                messages[i]["content"] = content[:OLD_RESULT_CHARS] + "\n(shortened)"
        if turn == MAX_TURNS - 1:
            messages.append({"role": "user", "content": "Two turns left: save your work and finish."})
        raw = chat({"model": model, "messages": messages, "temperature": 0.3, "max_tokens": 3000, "stream": False,
                    "response_format": {"type": "json_schema", "json_schema": {"name": "step", "schema": SCHEMA}}})
        step = parse(raw) or {}
        if step.get("tool") not in TOOLS:
            messages += [{"role": "assistant", "content": raw[:2000]},
                         {"role": "user", "content": "Reply with only the JSON object, choosing one tool."}]
            continue
        if step["tool"] == "finish":
            files = _files(folder)
            summary = step.get("summary", "").strip() or "Done."
            return {"ok": True, "summary": summary, "files": files, "turns": turn}
        progress(describe(step))
        try:
            result = run_tool(step, folder, search, fetch)
        except Exception as e:  # a failed tool is information for the model, not the end of the job
            result = f"That didn't work: {e}"
        compact = {k: v for k, v in step.items() if v}
        messages.append({"role": "assistant", "content": json.dumps(compact)[:3000]})
        messages.append({"role": "user", "content": "Result:\n" + result[:RESULT_CHARS]})
        result_at.append(len(messages) - 1)
    return {"ok": bool(_files(folder)), "summary": "I ran out of turns; here's what I saved so far.",
            "files": _files(folder), "turns": MAX_TURNS}


def _files(folder):
    return [p.name for p in sorted(Path(folder).iterdir()) if p.is_file()]
