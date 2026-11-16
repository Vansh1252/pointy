"""Windows settings by name, done at once and without the model: "volume to 30", "mute", "dark mode", "turn on
Bluetooth", "brightness to 50", "lock my PC", "open display settings". `parse` turns the words into a short
command ("volume 30", "bluetooth on"); `apply` does it and returns what to say."""
import ctypes
import os
import re
import subprocess
import winreg

ON = r"(?:turn on|switch on|enable|start)"
OFF = r"(?:turn off|switch off|disable|stop)"
RADIO = r"(?:bluetooth|wi-?fi)"
PCT = r"(?: ?%| percent)?"
PATTERNS = [(re.compile(p, re.I), cmd) for p, cmd in (
    (rf"^(?:set |change |turn |make |put )?(?:the )?(?:volume|sound)(?: level)?(?: up| down)? (?:to|at) (?P<n>\d{{1,3}}){PCT}$", "volume {n}"),
    (rf"^(?:volume|sound) (?P<n>\d{{1,3}}){PCT}$", "volume {n}"),
    (r"^(?:(?:turn|make)(?: the| it)? )?(?:volume|sound) (?:up|higher|louder)$|"
     r"^(?:turn (?:it )?up|louder|make it louder|increase (?:the )?volume|turn up the volume)$", "volume +10"),
    (r"^(?:(?:turn|make)(?: the| it)? )?(?:volume|sound) (?:down|lower|quieter)$|"
     r"^(?:turn (?:it )?down|quieter|make it quieter|(?:decrease|reduce|lower) (?:the )?volume|turn down the volume)$", "volume -10"),
    (r"^(?:full|max(?:imum)?) volume$|^volume (?:to )?(?:full|max(?:imum)?)$", "volume 100"),
    (r"^(?:mute|silence)(?: (?:the )?(?:volume|sound|audio|pc|computer|speakers?|it))?$|^turn off (?:the )?sound$", "mute on"),
    (r"^un-?mute(?: (?:the )?(?:volume|sound|audio|pc|computer|speakers?|it))?$|^turn on (?:the )?sound$", "mute off"),
    (rf"^(?:set |change |turn |make |put )?(?:the )?(?:screen )?brightness(?: up| down)? (?:to|at) (?P<n>\d{{1,3}}){PCT}$", "brightness {n}"),
    (r"^(?:(?:turn|make)(?: the)? )?(?:screen )?brightness (?:up|higher)$|"
     r"^(?:increase|turn up|raise) (?:the )?(?:screen )?brightness$|^(?:make (?:the screen|it) )?brighter$", "brightness +20"),
    (r"^(?:(?:turn|make)(?: the)? )?(?:screen )?brightness (?:down|lower)$|"
     r"^(?:decrease|reduce|lower|turn down) (?:the )?(?:screen )?brightness$|^(?:make (?:the screen|it) )?dimmer$|"
     r"^dim the screen$", "brightness -20"),
    (rf"^(?:{ON} |switch to |change to |set |use |go )?(?:the )?dark (?:mode|theme)(?: on)?$|"
     rf"^turn (?:the )?dark (?:mode|theme) on$|^{OFF} (?:the )?light (?:mode|theme)$|^make (?:it|windows|everything) dark$", "dark on"),
    (rf"^(?:{ON} |switch to |change to |set |use |go )?(?:the )?light (?:mode|theme)(?: on)?$|"
     rf"^{OFF} (?:the )?dark (?:mode|theme)$|^turn (?:the )?dark (?:mode|theme) off$|^make (?:it|windows|everything) light$", "dark off"),
    (rf"^{ON} (?:the |my )?(?P<radio>{RADIO})$|^turn (?:the |my )?(?P<radio2>{RADIO}) on$|^(?P<radio3>{RADIO}) on$", "{radio} on"),
    (rf"^{OFF} (?:the |my )?(?P<radio>{RADIO})$|^turn (?:the |my )?(?P<radio2>{RADIO}) off$|^(?P<radio3>{RADIO}) off$", "{radio} off"),
    (r"^lock (?:my |the |this )?(?:pc|computer|laptop|screen|windows)$", "lock"),
)]
# "open bluetooth settings": the page of the Settings app for each thing.
PAGES = {
    "bluetooth": "bluetooth", "wifi": "network-wifi", "wi-fi": "network-wifi", "network": "network-status",
    "internet": "network-status", "vpn": "network-vpn", "hotspot": "network-mobilehotspot",
    "airplane mode": "network-airplanemode", "flight mode": "network-airplanemode", "display": "display",
    "screen": "display", "night light": "nightlight", "sound": "sound", "audio": "sound", "volume": "sound",
    "notification": "notifications", "notifications": "notifications", "focus": "quiethours", "battery": "batterysaver",
    "power": "powersleep", "storage": "storagesense", "apps": "appsfeatures", "installed apps": "appsfeatures",
    "default apps": "defaultapps", "startup apps": "startupapps", "windows update": "windowsupdate",
    "update": "windowsupdate", "updates": "windowsupdate", "privacy": "privacy", "mouse": "mousetouchpad",
    "touchpad": "devices-touchpad", "keyboard": "keyboard", "printer": "printers", "printers": "printers",
    "background": "personalization-background", "wallpaper": "personalization-background", "theme": "themes",
    "themes": "themes", "colors": "colors", "colours": "colors", "lock screen": "lockscreen", "taskbar": "taskbar",
    "date and time": "dateandtime", "time": "dateandtime", "date": "dateandtime", "language": "regionlanguage",
    "account": "yourinfo", "accounts": "yourinfo", "sign-in": "signinoptions", "sign in": "signinoptions",
    "password": "signinoptions", "about": "about", "camera": "privacy-webcam", "microphone": "privacy-microphone",
    "mic": "privacy-microphone", "location": "privacy-location",
}
PAGE = re.compile(r"^(?:(?:open|show|go to|take me to|bring up|pull up)(?: me)? )?(?:the |my )?(?P<page>[\w -]+?) settings?$|"
                  r"^(?:open |show |go to )?(?:the )?settings? (?:for|of) (?:the |my )?(?P<page2>[\w -]+)$", re.I)
NO_SWITCH = {"airplane mode", "flight mode", "night light", "hotspot"}  # nothing safe to flip: their page instead
SWITCH = re.compile(rf"^(?:{ON}|{OFF}|turn|toggle|switch)(?: on| off)? (?:the |my )?(?P<what>[\w ]+?)(?: on| off)?$", re.I)


def parse(q):
    """The command for a sentence already stripped of "please", "bro" and the like, or None."""
    q = " ".join(q.lower().split())
    for pat, cmd in PATTERNS:
        m = pat.match(q)
        if m:
            got = {k.rstrip("23"): v.replace("-", "") for k, v in m.groupdict().items() if v}
            return cmd.format(**got)
    m = PAGE.match(q)
    page = m and (m.group("page") or m.group("page2"))
    if page in PAGES:
        return "page " + page
    m = SWITCH.match(q)
    if m and m.group("what") in NO_SWITCH:
        return "page " + m.group("what")
    return None


def describe(cmd):
    kind, _, value = cmd.partition(" ")
    return f"Open the {value} settings" if kind == "page" else f"Set {cmd}" if value else "Lock the PC"


def apply(cmd):
    """Do a command from `parse`. Returns what to say; RuntimeError says why it couldn't."""
    kind, _, value = cmd.partition(" ")
    if kind == "page":
        os.startfile("ms-settings:" + PAGES[value])
        return f"Here are the {value} settings."
    if kind == "lock":
        ctypes.windll.user32.LockWorkStation()
        return "Locked."
    if kind == "volume":
        return f"Volume is at {volume(value)}."
    if kind == "mute":
        volume(mute=value == "on")
        return "Muted." if value == "on" else "Sound is back on."
    if kind == "brightness":
        return f"Brightness is at {brightness(value)}."
    if kind == "dark":
        dark_mode(value == "on")
        return f"{'Dark' if value == 'on' else 'Light'} mode is on."
    if kind in ("bluetooth", "wifi"):
        return radio(kind, value == "on")
    raise RuntimeError(f"I don't know the setting {cmd!r}.")


def stepped(now, value):
    """"30" sets it, "+10" and "-10" move it: the new level, kept within 0-100."""
    return max(0, min(100, now + int(value) if value[0] in "+-" else int(value)))


def volume(value=None, mute=None):
    """Set the speaker volume (and unmute, so it can be heard) or mute it. Returns the level, 0-100."""
    import comtypes
    from comtypes import COMMETHOD, GUID, HRESULT, STDMETHOD, IUnknown
    from ctypes import POINTER, c_float, c_void_p
    from ctypes.wintypes import BOOL, DWORD

    class IAudioEndpointVolume(IUnknown):
        _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
        _methods_ = [
            *[STDMETHOD(HRESULT, n) for n in ("RegisterControlChangeNotify", "UnregisterControlChangeNotify",
                                              "GetChannelCount", "SetMasterVolumeLevel")],
            COMMETHOD([], HRESULT, "SetMasterVolumeLevelScalar", (["in"], c_float, "level"), (["in"], c_void_p, "ctx")),
            STDMETHOD(HRESULT, "GetMasterVolumeLevel"),
            COMMETHOD([], HRESULT, "GetMasterVolumeLevelScalar", (["out"], POINTER(c_float), "level")),
            *[STDMETHOD(HRESULT, n) for n in ("SetChannelVolumeLevel", "SetChannelVolumeLevelScalar",
                                              "GetChannelVolumeLevel", "GetChannelVolumeLevelScalar")],
            COMMETHOD([], HRESULT, "SetMute", (["in"], BOOL, "mute"), (["in"], c_void_p, "ctx")),
        ]

    class IMMDevice(IUnknown):
        _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
        _methods_ = [COMMETHOD([], HRESULT, "Activate", (["in"], POINTER(GUID), "iid"), (["in"], DWORD, "ctx"),
                               (["in"], c_void_p, "params"), (["out"], POINTER(POINTER(IAudioEndpointVolume)), "out"))]

    class IMMDeviceEnumerator(IUnknown):
        _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        _methods_ = [STDMETHOD(HRESULT, "EnumAudioEndpoints"),
                     COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (["in"], DWORD, "flow"), (["in"], DWORD, "role"),
                               (["out"], POINTER(POINTER(IMMDevice)), "out"))]

    try:
        comtypes.CoInitialize()
    except OSError:
        pass
    try:  # every COM object here is made, used and freed inside this call, on this thread
        devices = comtypes.CoCreateInstance(GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}"), IMMDeviceEnumerator,
                                            comtypes.CLSCTX_ALL)
        ep = devices.GetDefaultAudioEndpoint(0, 1).Activate(IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None)
    except OSError:
        raise RuntimeError("I can't find a speaker to change the volume of.") from None
    level = round(ep.GetMasterVolumeLevelScalar() * 100)
    if value is not None:
        level = stepped(level, value)
        ep.SetMasterVolumeLevelScalar(level / 100, None)
        mute = False
    if mute is not None:
        ep.SetMute(mute, None)
    return level


def _powershell(script):
    return subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=30,
                          creationflags=subprocess.CREATE_NO_WINDOW)


def brightness(value):
    """Only a laptop's own screen can be set this way; a separate monitor has its own buttons."""
    out = _powershell("(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness -ErrorAction Stop).CurrentBrightness")
    if out.returncode or not out.stdout.strip().isdigit():
        raise RuntimeError("I can't change the brightness of this screen. Use the buttons on the monitor.")
    level = stepped(int(out.stdout.strip()), value)
    _powershell("Invoke-CimMethod -InputObject (Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods)"
                f" -MethodName WmiSetBrightness -Arguments @{{Timeout=1; Brightness={level}}}")
    return level


def dark_mode(on):
    path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
        for name in ("AppsUseLightTheme", "SystemUsesLightTheme"):
            winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, 0 if on else 1)
    # tell running apps the colours changed (HWND_BROADCAST, WM_SETTINGCHANGE), without waiting on hung ones
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "ImmersiveColorSet", 0x0002, 200, None)


# Windows' own radio switch (the one in quick settings), reached from Windows PowerShell.
RADIO_SCRIPT = r"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $type) { $t = $asTask.MakeGenericMethod($type).Invoke($null, @($op)); $t.Wait(-1) | Out-Null; $t.Result }
[Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus]) | Out-Null
$radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
$radio = $radios | Where-Object { $_.Kind -eq 'KIND' } | Select-Object -First 1
if (-not $radio) { 'none'; exit }
if ('STATE') { Await ($radio.SetStateAsync('STATE')) ([Windows.Devices.Radios.RadioAccessStatus]) | Out-Null }
$radio.State
"""


def radio(kind, on=None):
    """Switch Bluetooth or Wi-Fi on or off (None: only read it). Returns what to say."""
    name = "Bluetooth" if kind == "bluetooth" else "Wi-Fi"
    state = "" if on is None else "On" if on else "Off"
    out = _powershell(RADIO_SCRIPT.replace("KIND", "Bluetooth" if kind == "bluetooth" else "WiFi").replace("STATE", state))
    got = out.stdout.strip().splitlines()[-1].lower() if out.stdout.strip() else ""
    if got == "none":
        raise RuntimeError(f"This PC doesn't have {name}.")
    if got not in ("on", "off") or (state and got != state.lower()):
        os.startfile("ms-settings:" + PAGES[kind])
        raise RuntimeError(f"I couldn't switch {name} myself, so I opened its settings.")
    return f"{name} is {got}."
