"""Colours, fonts and labels for the notch."""
import tkinter as tk
import tkinter.font

from . import style
STATUS = {"idle": "Ready", "listening": "Listening", "dictating": "Dictating", "thinking": "Thinking",
          "paused": "Paused", "acting": "Working", "searching": "Searching"}
HEX = lambda rgb: "#%02x%02x%02x" % rgb
DOT = {"idle": HEX(style.MARIGOLD), "listening": HEX(style.CORAL), "dictating": HEX(style.CORAL),
       "acting": HEX(style.MARIGOLD), "searching": HEX(style.MARIGOLD),
       "thinking": HEX(style.MARIGOLD), "paused": HEX(style.SLATE)}
DOT_DIM = "#6b5a24"   # thinking pulses between marigold and this
BG = HEX(style.INK)   # same ink as the buddy's speech bubbles
BG_RAISED = "#26365a" # chat log and other inset surfaces
TEXT = HEX(style.PAPER)
MUTED = "#9aa3b8"
UI_FONT = "Segoe UI"  # upgraded to Segoe UI Variable once Tk is running, if installed
ICON_FONT = "Segoe MDL2 Assets"  # Segoe Fluent Icons on Windows 11


def pick_fonts():
    """Use Windows 11's fonts when they're installed (needs Tk running)."""
    global UI_FONT, ICON_FONT
    fams = set(tk.font.families())
    if "Segoe UI Variable Text" in fams:
        UI_FONT = "Segoe UI Variable Text"
    if "Segoe Fluent Icons" in fams:
        ICON_FONT = "Segoe Fluent Icons"
SUGGESTIONS = ["What am I looking at?", "Explain the error on my screen", "Where do I find the settings here?"]
