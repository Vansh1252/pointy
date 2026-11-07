"""The notch: a status pill at the top centre that expands into Chat, Memory and Settings."""
from tkinter import ttk
import ctypes
import logging
import threading
import time
import tkinter as tk

import keyring
import sv_ttk

from . import bus
from . import config
from . import llm
from . import memory
from . import mouth
from . import style
from . import theme
from .config import cfg

log = logging.getLogger("pointy")


class Notch:
    PILL = (300, 42)     # design px; scaled by DPI
    PANEL = (460, 740)
    TOP_GAP = 10

    def __init__(self, root):
        theme.pick_fonts()
        self.root, self.s = root, style.DPI
        self.state, self.expanded, self.anim, self.passive = "idle", False, None, False
        root.title(config.APP)
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg=theme.BG)
        sv_ttk.set_theme("dark")
        ttk_style = ttk.Style()
        for name in ("TFrame", "TLabel", "TCheckbutton", "Switch.TCheckbutton", "Horizontal.TScale", "TScale"):
            ttk_style.configure(name, background=theme.BG)
        ttk_style.configure("TLabel", foreground=theme.TEXT)
        self._place(*self.PILL)
        root.update_idletasks()
        try:  # Windows 11: smooth rounded corners + hairline border on a borderless window
            hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(ctypes.c_int(2)), 4)
            ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, 0x11)  # WDA_EXCLUDEFROMCAPTURE
        except Exception:
            log.info("rounded corners unavailable (needs Windows 11)")

        self.pill = self._build_pill()
        self.panel = self._build_panel()
        self.pill.pack(fill="both", expand=True)
        root.bind("<FocusOut>", lambda _e: root.after(150, self._maybe_collapse))
        root.bind("<Escape>", lambda _e: self.collapse())
        self.hint()

    # --- geometry & motion ---
    def _px(self, v):
        return round(v * self.s)

    def _place(self, w, h):
        W, H = self._px(w), self._px(h)
        x = (self.root.winfo_screenwidth() - W) // 2
        self.root.geometry(f"{W}x{H}+{x}+{self._px(self.TOP_GAP)}")

    def _animate(self, frm, to, done, dur=0.18):
        if self.anim:
            self.root.after_cancel(self.anim)
        t0 = time.perf_counter()
        def frame():
            t = min(1.0, (time.perf_counter() - t0) / dur)
            e = 1 - (1 - t) ** 3  # ease out
            self._place(frm[0] + (to[0] - frm[0]) * e, frm[1] + (to[1] - frm[1]) * e)
            if t < 1:
                self.anim = self.root.after(12, frame)
            else:
                self.anim = None
                done()
        frame()

    def write_link(self, text, action):
        """A clickable line in the chat (e.g. "Open folder", "Stop task")."""
        tag = f"link{id(action)}{time.monotonic_ns()}"
        self.log.config(state="normal")
        self.log.insert("end", text, (tag,))
        self.log.insert("end", "\n")
        self.log.config(state="disabled")
        self.log.tag_config(tag, foreground=theme.DOT["idle"], underline=True)
        self.log.tag_bind(tag, "<Button-1>", lambda _e: action())
        self.log.tag_bind(tag, "<Enter>", lambda _e: self.log.config(cursor="hand2"))
        self.log.tag_bind(tag, "<Leave>", lambda _e: self.log.config(cursor="arrow"))
        self.log.see("end")

    def set_pill_hint(self, text=None):
        """Something worth knowing at a glance (a task running, an answer waiting); None resets it."""
        if text:
            self.pill_hint.config(text=text, fg=theme.DOT["idle"])
        else:
            self.pill_hint.config(text=f"Hold {cfg['hotkey']} to ask", fg=theme.MUTED)

    def flag_unread(self):
        """A full answer is waiting in the chat: the pill says so, in marigold, until it's opened."""
        if not self.expanded:
            self.pill_hint.config(text="Full answer ready: click to read", fg=theme.DOT["idle"])

    def _clear_unread(self):
        self.set_pill_hint("Working on a task..." if bus.task_running.is_set() else None)

    def expand(self, tab="chat", focus=True):
        """Open the panel. focus=False shows an answer without taking the keyboard from the
        app the user is working in (they close it with Esc, the chevron, or their next question)."""
        self.show(tab)
        self._clear_unread()
        self.passive = not focus
        if self.expanded:
            if focus:
                self.root.focus_force()
            return
        self.expanded = True
        self.pill.pack_forget()
        def opened():
            self.panel.pack(fill="both", expand=True)
            self.log.see("end")
            if focus:
                self.root.focus_force()
                if tab == "chat":
                    self.entry.focus_set()
        self._animate(self.PILL, self.PANEL, opened)

    def collapse(self):
        if not self.expanded:
            return
        self.expanded = False
        self.panel.pack_forget()
        self._animate(self.PANEL, self.PILL, lambda: self.pill.pack(fill="both", expand=True))

    def _maybe_collapse(self):
        if self.expanded and self.root.focus_displayof() is None:  # focus went to another app
            self.collapse()

    # --- pieces ---
    def _mark(self, parent, size=1.0):
        w, h = self._px(16 * size), self._px(19 * size)
        c = tk.Canvas(parent, width=w, height=h, highlightthickness=0, bg=theme.BG)
        c.create_polygon(w / 2, 1, w - 1, h - 2, w / 2, h * 0.79, 1, h - 2,
                         fill=theme.DOT["idle"], outline="white", width=max(1, self._px(1.2)))
        return c

    def _dot(self, parent):
        d = self._px(8)
        c = tk.Canvas(parent, width=d + 2, height=d + 2, highlightthickness=0, bg=theme.BG)
        c.dot = c.create_oval(1, 1, d, d, fill=theme.DOT["idle"], outline="")
        return c

    def _build_pill(self):
        f = tk.Frame(self.root, bg=theme.BG, cursor="hand2")
        mark = self._mark(f)
        mark.pack(side="left", padx=(self._px(16), self._px(10)))
        self.pill_status = tk.Label(f, text="Ready", bg=theme.BG, fg=theme.TEXT, font=("Bahnschrift SemiBold", 11))
        self.pill_status.pack(side="left")
        self.pill_dot = self._dot(f)
        self.pill_dot.pack(side="left", padx=(self._px(8), 0))
        self.pill_hint = tk.Label(f, text=f"Hold {cfg['hotkey']} to ask", bg=theme.BG, fg=theme.MUTED, font=(theme.UI_FONT, 9))
        self.pill_hint.pack(side="right", padx=(0, self._px(16)))
        for w in (f, mark, self.pill_status, self.pill_dot, self.pill_hint):
            w.bind("<Button-1>", lambda _e: self.expand())
        return f

    def _tab_label(self, parent, text, name):
        lbl = tk.Label(parent, text=text, bg=theme.BG, fg=theme.MUTED, font=(theme.UI_FONT, 10), cursor="hand2")
        lbl.bind("<Button-1>", lambda _e: self.show(name))
        return lbl

    def _build_panel(self):
        p = tk.Frame(self.root, bg=theme.BG)
        head = tk.Frame(p, bg=theme.BG)
        head.pack(fill="x", padx=self._px(16), pady=(self._px(12), self._px(4)))
        self._mark(head).pack(side="left", padx=(0, self._px(10)))
        tk.Label(head, text=config.APP, bg=theme.BG, fg=theme.TEXT, font=("Bahnschrift SemiBold", 14)).pack(side="left")
        self.dot = self._dot(head)
        self.dot.pack(side="left", padx=(self._px(10), self._px(5)))
        self.status = tk.Label(head, text="Ready", bg=theme.BG, fg=theme.MUTED, font=(theme.UI_FONT, 9))
        self.status.pack(side="left")
        close = tk.Label(head, text="\uE70E", bg=theme.BG, fg=theme.MUTED, font=(theme.ICON_FONT, 10), cursor="hand2")
        close.pack(side="right", padx=(self._px(12), 0))
        close.bind("<Button-1>", lambda _e: self.collapse())
        self.tabs = {"settings": self._tab_label(head, "Settings", "settings"),
                     "memory": self._tab_label(head, "Memory", "memory"),
                     "chat": self._tab_label(head, "Chat", "chat")}
        for lbl in self.tabs.values():
            lbl.pack(side="right", padx=(self._px(10), 0))

        self.pages = {"chat": self._chat_tab(p), "memory": self._memory_tab(p), "settings": self._settings_tab(p)}
        self.show("chat")
        return p

    def show(self, name):
        for key, page in self.pages.items():
            page.pack_forget()
            self.tabs[key].config(fg=theme.DOT["idle"] if key == name else theme.MUTED)
        self.pages[name].pack(fill="both", expand=True)

    def set_status(self, state):
        self.state = state
        for lbl in (self.status, self.pill_status):
            lbl.config(text=theme.STATUS[state])
        for dot in (self.dot, self.pill_dot):
            dot.itemconfig(dot.dot, fill=theme.DOT[state])

    def tick(self, now):
        if self.state == "thinking":
            fill = theme.DOT["thinking"] if int(now * 2.5) % 2 else theme.DOT_DIM
            for dot in (self.dot, self.pill_dot):
                dot.itemconfig(dot.dot, fill=fill)

    # --- memory ---
    def _memory_tab(self, parent):
        f = ttk.Frame(parent, padding=(self._px(18), self._px(8), self._px(18), self._px(16)))
        tk.Label(f, text="What Pointy remembers about you", bg=theme.BG, fg=theme.TEXT,
                 font=("Segoe UI Semibold", 11)).pack(anchor="w")
        tk.Label(f, text="Say \"remember that...\" or \"forget that...\". Stored on this PC and sent to your "
                         "model server with each question.", bg=theme.BG, fg=theme.MUTED, font=(theme.UI_FONT, 9),
                 wraplength=self._px(400), justify="left").pack(anchor="w", pady=(2, self._px(10)))
        box = tk.Frame(f, bg=theme.BG_RAISED)
        box.pack(fill="both", expand=True)
        self.mem_canvas = tk.Canvas(box, bg=theme.BG_RAISED, highlightthickness=0)
        bar = ttk.Scrollbar(box, command=self.mem_canvas.yview)
        self.mem_canvas.config(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.mem_canvas.pack(side="left", fill="both", expand=True)
        self.mem_list = tk.Frame(self.mem_canvas, bg=theme.BG_RAISED)
        win = self.mem_canvas.create_window(0, 0, window=self.mem_list, anchor="nw")
        self.mem_list.bind("<Configure>", lambda _e: self.mem_canvas.config(scrollregion=self.mem_canvas.bbox("all")))
        self.mem_canvas.bind("<Configure>", lambda e: self.mem_canvas.itemconfig(win, width=e.width))
        ttk.Button(f, text="Forget everything", command=self._forget_all).pack(anchor="e", pady=(self._px(10), 0))
        self.refresh_memory()
        return f

    def refresh_memory(self):
        for w in self.mem_list.winfo_children():
            w.destroy()
        items = memory.load_memories()
        if not items:
            tk.Label(self.mem_list, text="Nothing yet. Tell Pointy about yourself, or say \"remember that...\".",
                     bg=theme.BG_RAISED, fg=theme.MUTED, font=(theme.UI_FONT, 10), wraplength=self._px(360),
                     justify="left").pack(anchor="w", padx=self._px(14), pady=self._px(12))
            return
        for m in reversed(items):  # newest first
            row = tk.Frame(self.mem_list, bg=theme.BG_RAISED)
            row.pack(fill="x", padx=self._px(14), pady=(self._px(8), 0))
            forget = tk.Label(row, text="Forget", bg=theme.BG_RAISED, fg=theme.MUTED, font=(theme.UI_FONT, 9), cursor="hand2")
            forget.pack(side="right", padx=(self._px(10), 0))
            forget.bind("<Button-1>", lambda _e, i=m["id"]: (memory.remember([], [i]), self.refresh_memory()))
            tk.Label(row, text=m["text"], bg=theme.BG_RAISED, fg=theme.TEXT, font=(theme.UI_FONT, 10), anchor="w", justify="left",
                     wraplength=self._px(300)).pack(side="left", fill="x", expand=True)

    def _forget_all(self):
        memory.forget_all()
        self.refresh_memory()

    # --- chat ---
    def _chat_tab(self, parent):
        f = ttk.Frame(parent, padding=(self._px(14), self._px(6), self._px(14), self._px(14)))
        box = tk.Frame(f, bg=theme.BG_RAISED)
        box.pack(fill="both", expand=True)
        self.log = tk.Text(box, wrap="word", state="disabled", relief="flat", height=10,
                           font=(theme.UI_FONT, 10), bg=theme.BG_RAISED, fg=theme.TEXT, padx=self._px(14), pady=self._px(10),
                           borderwidth=0, spacing1=2, spacing3=2, cursor="arrow", highlightthickness=0)
        bar = ttk.Scrollbar(box, command=self.log.yview)
        self.log.config(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)
        self.log.tag_config("You", foreground=theme.MUTED, font=(theme.UI_FONT, 9, "bold"), spacing1=10)
        self.log.tag_config(config.APP, foreground=theme.DOT["idle"], font=("Bahnschrift SemiBold", 10), spacing1=10)
        self.log.tag_config("dim", foreground=theme.MUTED)
        self.log.tag_config("bullet", lmargin1=self._px(4), lmargin2=self._px(18), spacing1=3)

        self.chips = ttk.Frame(f)
        self.chips.pack(fill="x", pady=(self._px(10), 0))
        ttk.Label(self.chips, text="Try asking", foreground=theme.MUTED).pack(anchor="w", pady=(0, 4))
        for q in theme.SUGGESTIONS:
            ttk.Button(self.chips, text=q, command=lambda q=q: self.send(q)).pack(anchor="w", pady=2)

        row = ttk.Frame(f)
        row.pack(fill="x", pady=(self._px(10), 0))
        self.entry = ttk.Entry(row, font=(theme.UI_FONT, 10))
        self.entry.pack(side="left", fill="x", expand=True)
        self.entry.bind("<Return>", lambda _e: self.send())
        ttk.Button(row, text="Ask", style="Accent.TButton", command=self.send).pack(side="left", padx=(8, 0))
        ttk.Button(f, text="Clear conversation", command=self.clear).pack(anchor="e", pady=(8, 0))
        return f

    def hint(self):
        self.write("dim", f"Hold {cfg['hotkey']} and ask about anything on your screen, or type below. "
                          f"Circle something with the mouse while you ask to ask about just that. "
                          f"Hold {cfg['dictate_hotkey']} to dictate: what you say is typed into the app you're in. "
                          f"Press Esc to cancel a question or dismiss an answer.\n\n"
                          f"Answering with {cfg['model']} via {cfg['provider']}.\n")

    def write(self, tag, text):
        self.log.config(state="normal")
        if tag in ("You", config.APP):
            self.log.insert("end", tag + "\n", tag)
        if tag == "dim":
            self.log.insert("end", text, "dim")
        else:
            for line in text.splitlines(keepends=True):
                if line.lstrip().startswith(("- ", "* ", "• ")):  # bullets get a dot and a hanging indent
                    self.log.insert("end", "•  " + line.lstrip()[2:], "bullet")
                else:
                    self.log.insert("end", line)
        self.log.config(state="disabled")
        self.log.see("end")

    def send(self, text=None):
        text = (text or self.entry.get()).strip()
        if text:
            self.entry.delete(0, "end")
            self.chips.pack_forget()
            bus.jobs.put(("text", text))

    def clear(self):
        bus.jobs.put(("clear", None))
        self.log.config(state="normal")
        self.log.delete("1.0", "end")
        self.log.config(state="disabled")
        self.chips.pack(fill="x", pady=(10, 0), before=self.entry.master)
        self.hint()

    # --- settings ---
    def _settings_tab(self, parent):
        f = ttk.Frame(parent, padding=(self._px(18), self._px(8), self._px(18), self._px(16)))
        f.columnconfigure(1, weight=1)
        self.v = {k: tk.StringVar(value=str(cfg[k]))
                  for k in ("provider", "url", "model", "hotkey", "dictate_hotkey", "voice", "whisper")}
        self.v["key"] = tk.StringVar(value=config.api_key(cfg["url"]))
        self.v["rate"] = tk.IntVar(value=int(cfg["rate"]))
        self.v["buddy"] = tk.BooleanVar(value=cfg["buddy"])
        self.v["confirm"] = tk.BooleanVar(value=cfg["confirm_actions"])
        self.v["search"] = tk.BooleanVar(value=cfg["web_search"])

        def row(r, label, widget, extra=None):
            ttk.Label(f, text=label).grid(row=r, column=0, sticky="w", pady=6, padx=(0, 10))
            widget.grid(row=r, column=1, sticky="ew", pady=6)
            if extra:
                extra.grid(row=r, column=2, padx=(8, 0))

        ttk.Label(f, text="Brain", font=("Segoe UI Semibold", 11)).grid(row=0, column=0, sticky="w")
        prov = ttk.Combobox(f, textvariable=self.v["provider"], values=list(config.PROVIDERS), state="readonly")
        prov.bind("<<ComboboxSelected>>", lambda _e: config.PROVIDERS[self.v["provider"].get()]
                  and self.v["url"].set(config.PROVIDERS[self.v["provider"].get()]))
        row(1, "Provider", prov)
        row(2, "Server URL", ttk.Entry(f, textvariable=self.v["url"]))
        self.models = ttk.Combobox(f, textvariable=self.v["model"])
        row(3, "Model", self.models, ttk.Button(f, text="↻", width=3, command=self.refresh_models))
        row(4, "API key", ttk.Entry(f, textvariable=self.v["key"], show="•"))
        ttk.Label(f, text="Leave empty for local servers. Model must accept images.",
                  foreground=theme.MUTED, wraplength=260).grid(row=5, column=1, columnspan=2, sticky="w")
        self.privacy = ttk.Label(f, text=config.privacy_note(cfg["url"]), foreground=theme.DOT["idle"], wraplength=260)
        self.privacy.grid(row=6, column=1, columnspan=2, sticky="w", pady=(4, 0))
        self.v["url"].trace_add("write", lambda *_: self._url_changed())

        ttk.Label(f, text="Voice & input", font=("Segoe UI Semibold", 11)).grid(row=7, column=0, sticky="w", pady=(16, 0))
        row(8, "Ask (hold)", ttk.Combobox(f, textvariable=self.v["hotkey"], values=list(config.HOTKEYS), state="readonly"))
        row(9, "Dictate (hold)", ttk.Combobox(f, textvariable=self.v["dictate_hotkey"], values=list(config.HOTKEYS),
                                              state="readonly"))
        self.v["voice"].set(mouth.voice_label(cfg["voice"]))  # the list shows labels; settings keep ids
        self.voices = ttk.Combobox(f, textvariable=self.v["voice"], state="readonly")
        row(10, "Voice", self.voices, ttk.Button(f, text="▶", width=3, command=self.preview_voice))
        row(11, "Speed", ttk.Scale(f, from_=config.RATE_RANGE[0], to=config.RATE_RANGE[1], variable=self.v["rate"]))
        row(12, "Speech model", ttk.Combobox(f, textvariable=self.v["whisper"], values=config.WHISPER_SIZES, state="readonly"))
        ttk.Checkbutton(f, text="Show buddy cursor all the time", variable=self.v["buddy"],
                        style="Switch.TCheckbutton").grid(row=13, column=0, columnspan=2, sticky="w", pady=(10, 0))

        btns = ttk.Frame(f)
        ttk.Checkbutton(f, text="Ask before each action when Pointy works for you", variable=self.v["confirm"],
                        style="Switch.TCheckbutton").grid(row=14, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Checkbutton(f, text="Search the web when needed (only the search words go to DuckDuckGo)",
                        variable=self.v["search"], style="Switch.TCheckbutton").grid(
            row=15, column=0, columnspan=3, sticky="w", pady=(6, 0))
        btns.grid(row=16, column=0, columnspan=3, sticky="ew", pady=(20, 0))
        ttk.Button(btns, text="Test connection", command=self.test).pack(side="left")
        ttk.Button(btns, text="Save", style="Accent.TButton", command=self.save).pack(side="right")
        self.note = ttk.Label(f, text="", foreground=theme.MUTED, wraplength=380)
        self.note.grid(row=17, column=0, columnspan=3, sticky="w", pady=(10, 0))

        threading.Thread(target=lambda: bus.ui.put(("voices", mouth.voice_choices())), daemon=True, name="voices").start()
        return f

    def _url_changed(self):
        url = self.v["url"].get().strip()
        self.v["key"].set(config.api_key(url))  # each server has its own key
        self.privacy.config(text=config.privacy_note(url))

    def _draft(self):
        """The form's values, validated, without applying them."""
        d = config.validate({k: self.v[k].get() for k in ("provider", "url", "model", "hotkey", "dictate_hotkey", "whisper")}
                            | {"voice": mouth.voice_id(self.v["voice"].get())}
                     | {"rate": int(self.v["rate"].get()), "buddy": bool(self.v["buddy"].get()),
                        "confirm_actions": bool(self.v["confirm"].get()),
                        "web_search": bool(self.v["search"].get())})
        d["key"] = self.v["key"].get().strip()
        return d

    def save(self):
        d = self._draft()
        key = d.pop("key")
        try:
            if key:
                keyring.set_password(config.APP, d["url"], key)
            elif config.api_key(d["url"]):
                keyring.delete_password(config.APP, d["url"])
        except Exception as e:
            log.exception("couldn't store API key")
            self.note.config(text=f"Couldn't store the API key: {e}")
            return
        cfg.update(d)
        try:
            config.save_config()
        except OSError as e:
            log.exception("couldn't save settings")
            self.note.config(text=f"Couldn't save settings: {e}")
            return
        self.note.config(text="Saved.")
        self.pill_hint.config(text=f"Hold {cfg['hotkey']} to ask")

    def background(self, label, fn):
        self.note.config(text=label)
        def run():
            try:
                bus.ui.put(("note", fn()))
            except Exception as e:
                bus.ui.put(("note", f"Failed: {e}"))
        threading.Thread(target=run, daemon=True, name="settings").start()

    def refresh_models(self):
        d = self._draft()
        def fetch():
            ids = llm.list_models(d)
            bus.ui.put(("models", ids))
            return f"Found {len(ids)} models."
        self.background("Loading models...", fetch)

    def test(self):
        d = self._draft()
        self.background("Testing...", lambda: "Connected. Model says: " + llm.chat({
            "model": d["model"], "max_tokens": 20,
            "messages": [{"role": "user", "content": "Reply with just: hello!"}]}, d).strip()[:80])

    def preview_voice(self):
        d = self._draft()
        mouth.speak(f"Hi, I'm {config.APP}. This is how I sound.", voice=d["voice"], rate=d["rate"])
