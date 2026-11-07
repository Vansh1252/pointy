"""The system-tray icon and its menu."""


from PIL import Image, ImageDraw
import pystray

from . import bus
from . import config
from . import ears
from . import style


def tray_icon():
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    ImageDraw.Draw(img).polygon([(32, 4), (56, 58), (32, 46), (8, 58)], fill=style.MARIGOLD + (255,),
                                outline=(255, 255, 255, 255), width=4)
    def toggle_pause(icon, _item):
        if bus.paused.is_set():
            bus.paused.clear()
        else:
            bus.paused.set()
            if ears.mic.recording.is_set():  # drop a recording in progress
                ears.mic.stop()
        bus.ui.put(("state", bus.rest_state()))
    menu = pystray.Menu(
        pystray.MenuItem("Open Pointy", lambda: bus.ui.put(("open", None)), default=True),
        pystray.MenuItem("Pause listening", toggle_pause, checked=lambda _i: bus.paused.is_set()),
        pystray.MenuItem("Quit", lambda icon: (icon.stop(), bus.ui.put(("quit", None)))),
    )
    icon = pystray.Icon(config.APP, img, config.APP, menu)
    icon.run_detached()
    return icon
