"""Find my files: "open the PDF I downloaded yesterday", "find my resume", "open my latest download", "open
downloads". Looks in the user's own folders (Downloads, Desktop, Documents, Pictures, Videos, Music) by name, kind
and date, without the model. "open" opens the newest match; "find" and "where is" show it in File Explorer.
Programs and scripts are never opened this way."""
import ctypes
import os
import re
import subprocess
import time
import uuid
from pathlib import Path

# Windows' own ids for these folders: Desktop and Documents are often moved into OneDrive.
FOLDERS = {"downloads": "374DE290-123F-4565-9164-39C4925E467B", "desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
           "documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7", "pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
           "videos": "18989B1D-99B5-455B-841C-AB7C74E4DDFC", "music": "4BD8D571-6D19-48D3-BE97-422220080E43"}
KINDS = {
    "pdf": ".pdf", "pdfs": ".pdf", "word": ".docx .doc", "doc": ".docx .doc", "docx": ".docx",
    "excel": ".xlsx .xls .csv", "spreadsheet": ".xlsx .xls .csv", "sheet": ".xlsx .xls .csv", "csv": ".csv",
    "powerpoint": ".pptx .ppt", "presentation": ".pptx .ppt", "ppt": ".pptx .ppt", "slides": ".pptx .ppt",
    "image": ".png .jpg .jpeg .webp .gif .bmp", "photo": ".png .jpg .jpeg .webp .heic", "picture": ".png .jpg .jpeg .webp",
    "screenshot": ".png .jpg .jpeg", "video": ".mp4 .mkv .mov .avi .webm", "song": ".mp3 .wav .m4a .flac",
    "audio": ".mp3 .wav .m4a .flac", "zip": ".zip .rar .7z", "text": ".txt .md",
}
# Opening these runs them. The user can still open them by hand.
RUNS = {".exe", ".msi", ".bat", ".cmd", ".com", ".scr", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".hta",
        ".lnk", ".url", ".reg", ".jar", ".py", ".pyw", ".sh", ".cpl", ".msc", ".appx", ".msix", ".dll", ".pif", ".gadget"}
SKIP_DIRS = {"node_modules", "venv", "__pycache__", "appdata", "site-packages", "dist", "build", "target"}
ASK = re.compile(r"^(?P<verb>open(?: up)?|show(?: me)?|find(?: me)?|where is|where's|where are|where did i (?:save|put|keep)|"
                 r"locate|look for|search for|get me|bring up|pull up) (?P<rest>.+)$", re.I)
FOLDER = re.compile(r"^(?:the |my )?(?P<name>downloads?|desktop|documents?|pictures?|videos?|music)(?: folder)?$", re.I)
PLACE = re.compile(r"\b(?:in|from|on|inside)(?: the| my)? (downloads?|desktop|documents?|pictures?|videos?|music)(?: folder)?\b", re.I)
WHEN = re.compile(r"\b(today|yesterday|this week|last week|this month)\b", re.I)
LATEST = re.compile(r"\b(latest|newest|most recent|recent|last)\b", re.I)
ON_SCREEN = re.compile(r"\b(this|that|these|those|it|here|tab|link|window|page|site|website|app|button|email|mail|chat)\b", re.I)
A_FILE = re.compile(r"\b(my|file|files|document|download|downloads|downloaded|saved)\b", re.I)  # what makes it a file hunt
FILLER = {"the", "my", "a", "an", "i", "me", "file", "files", "document", "downloaded", "download", "saved", "made",
          "got", "named", "called", "name", "that", "which", "was", "is", "one", "with", "of", "for", "from", "in",
          "and", "new", "just", "have", "had", "we", "copy"}
DAY = 86400
ALIAS = {"download": "downloads", "document": "documents", "picture": "pictures", "photos": "pictures", "video": "videos"}


def folder(name):
    """Where one of the user's own folders really is ("downloads" -> C:\\Users\\me\\Downloads), or None."""
    path = ctypes.c_wchar_p()
    guid = uuid.UUID(FOLDERS[name]).bytes_le
    if ctypes.windll.shell32.SHGetKnownFolderPath(guid, 0, None, ctypes.byref(path)):
        return None
    try:
        return Path(path.value)
    finally:
        ctypes.windll.ole32.CoTaskMemFree(path)


def parse(q):
    """What file a sentence asks for: {"show", "words", "exts", "place", "when", "latest"}; {"folder": name} for one
    of the user's folders itself; None when it isn't about a file."""
    m = ASK.match(" ".join(q.split()))
    if not m or ON_SCREEN.search(m.group("rest")):
        return None
    rest = m.group("rest").lower()
    f = FOLDER.match(rest)
    if f:  # "open music" may mean an app: only Downloads and Documents go without "my" or "folder"
        name = ALIAS.get(f.group("name"), f.group("name"))
        return {"folder": name} if name in ("downloads", "documents") or rest != f.group("name") else None
    if not A_FILE.search(rest) and not any(w in KINDS for w in re.findall(r"\w+", rest)):
        return None
    want = {"show": not m.group("verb").lower().startswith(("open", "show", "bring", "pull", "get")), "place": None,
            "when": None, "latest": False, "exts": set()}
    place = PLACE.search(rest)
    if place:
        want["place"], rest = ALIAS.get(place.group(1), place.group(1)), PLACE.sub(" ", rest)
    elif re.search(r"\bdownload(s|ed)?\b", rest):
        want["place"] = "downloads"
    when = WHEN.search(rest)
    if when:
        want["when"], rest = when.group(1), WHEN.sub(" ", rest)
    if LATEST.search(rest):
        want["latest"], rest = True, LATEST.sub(" ", rest)
    words = []
    for w in re.findall(r"[\w.-]+", rest):
        w = w.strip(".-")
        if w in KINDS:
            want["exts"] |= set(KINDS[w].split())
        elif w and w not in FILLER:
            words.append(w)
    want["words"] = words
    if not (words or want["exts"] or want["latest"] or when):
        return None
    return want


def period(when, now):
    """(since, until) in seconds for "today", "yesterday", "this week", "last week", "this month"."""
    midnight = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
    monday = midnight - time.localtime(now).tm_wday * DAY
    return {"today": (midnight, now + 1), "yesterday": (midnight - DAY, midnight), "this week": (monday, now + 1),
            "last week": (monday - 7 * DAY, monday),
            "this month": (midnight - (time.localtime(now).tm_mday - 1) * DAY, now + 1)}[when]


def search(want, roots=None, now=None):
    """Files that match, newest first, as [(path, time)]. A file's time is when it last changed or arrived here
    (a download keeps its old "modified" date, so the day it landed in the folder counts too)."""
    if roots is None:
        roots = [folder(want["place"])] if want["place"] else [folder(n) for n in FOLDERS]
    since, until = period(want["when"], now or time.time()) if want["when"] else (None, None)
    found, seen = [], 0
    deep = 3 if want["words"] else 1  # "my latest download" is in the folder itself, not inside an unpacked zip
    for root in filter(None, roots):
        # ponytail: a plain walk, a few folders deep, 30000 files at most; the Windows Search index if that gets slow
        for base, dirs, names in os.walk(root):
            depth = len(Path(base).relative_to(root).parts)
            dirs[:] = [] if depth >= deep else [d for d in dirs if not d.startswith((".", "$")) and d.lower() not in SKIP_DIRS]
            for name in names:
                seen += 1
                low = name.lower()
                ext = os.path.splitext(low)[1]
                if ext in RUNS or low.startswith(("~$", ".")) or low == "desktop.ini" or ext in (".tmp", ".crdownload", ".part"):
                    continue
                if (want["exts"] and ext not in want["exts"]) or not all(w in low for w in want["words"]):
                    continue
                try:
                    st = os.stat(os.path.join(base, name))
                except OSError:
                    continue
                when = max(st.st_mtime, st.st_ctime)
                if since is None or since <= when < until:
                    found.append((Path(base) / name, when))
            if seen > 30000:
                break
    return sorted(found, key=lambda f: -f[1])


def find(want):
    """The command for what `parse` found: "folder downloads", "open <path>" or "show <path>", with what to say;
    None when nothing matches (the model then gets the question as usual)."""
    if "folder" in want:
        return f"folder {want['folder']}", f"Opening {want['folder'].title()}."
    found = search(want)
    if not found:
        return None
    path = found[0][0]
    more = f" It's the newest of {len(found)} that match." if len(found) > 1 and want["words"] else ""
    where = path.parent.name
    if want["show"]:
        return f"show {path}", f"Here's {path.name}, in {where}.{more}"
    return f"open {path}", f"Opening {path.name} from {where}.{more}"


def apply(cmd):
    """Do a command from `find`."""
    kind, _, value = cmd.partition(" ")
    if kind == "folder":
        os.startfile(folder(value))
    elif not os.path.isfile(value) or os.path.splitext(value)[1].lower() in RUNS:
        raise RuntimeError("I can't open that file.")
    elif kind == "show":
        subprocess.Popen(["explorer", "/select,", value])
    else:
        os.startfile(value)
