"""PC health, without the model: "how's my battery?", "why is my PC slow?", "what's using my memory?", "how much
disk space is left?", "am I connected?", "what's my IP?". All read from Windows itself, on this PC."""
import ctypes
import ctypes.wintypes as wt
import re
import shutil
import socket
import string
import subprocess
import time
from pathlib import Path

k32 = ctypes.windll.kernel32
psapi = ctypes.windll.psapi
QUERY = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION: enough for times, memory and name, for most processes


class _POWER(ctypes.Structure):
    _fields_ = [("ac", ctypes.c_ubyte), ("flag", ctypes.c_ubyte), ("percent", ctypes.c_ubyte),
                ("saver", ctypes.c_ubyte), ("seconds", wt.DWORD), ("full", wt.DWORD)]


class _MEMORY(ctypes.Structure):
    _fields_ = [("size", wt.DWORD), ("load", wt.DWORD), ("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong),
                ("page_total", ctypes.c_ulonglong), ("page_free", ctypes.c_ulonglong),
                ("virtual_total", ctypes.c_ulonglong), ("virtual_free", ctypes.c_ulonglong), ("ext", ctypes.c_ulonglong)]


class _COUNTERS(ctypes.Structure):
    _fields_ = [("cb", wt.DWORD), ("faults", wt.DWORD), ("peak_ws", ctypes.c_size_t), ("ws", ctypes.c_size_t),
                ("a", ctypes.c_size_t), ("b", ctypes.c_size_t), ("c", ctypes.c_size_t), ("d", ctypes.c_size_t),
                ("pagefile", ctypes.c_size_t), ("peak_pagefile", ctypes.c_size_t), ("private", ctypes.c_size_t)]


k32.OpenProcess.restype = wt.HANDLE
k32.GetProcessTimes.argtypes = [wt.HANDLE] + [ctypes.POINTER(wt.FILETIME)] * 4
k32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
k32.CloseHandle.argtypes = [wt.HANDLE]
psapi.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.POINTER(_COUNTERS), wt.DWORD]

ASKS = [
    ("battery", r"(?:how(?:'s| is| much)|what(?:'s| is)|check)? ?(?:my |the )?battery(?: level| life| left| status| percentage)?|"
                r"how much (?:battery|charge) (?:is |do i have )?left|am i charging|is (?:it|my laptop) charging"),
    ("slow", r"why is (?:my |the )?(?:pc|computer|laptop|system) (?:so )?(?:slow|lagging|laggy|hanging|hot)|"
             r"what(?:'s| is) (?:using|eating|hogging) (?:my |the |all )?(?:cpu|processor|pc|computer)|"
             r"(?:check|how(?:'s| is)) (?:my |the )?(?:pc|computer|laptop|system)(?:'s)? (?:health|performance)|pc health|cpu usage"),
    ("memory", r"what(?:'s| is) (?:using|eating|hogging) (?:my |the |all )?(?:memory|ram)|"
               r"how much (?:memory|ram) (?:is |am i )?(?:using|used|left|free)|(?:memory|ram) usage"),
    ("disk", r"how much (?:disk |storage |hard drive |ssd )?(?:space|storage) (?:is |do i have )?(?:left|free)(?: on (?:my )?(?:pc|computer|laptop|c drive|disk))?|"
             r"(?:disk|storage) (?:space|usage|left)|is my (?:disk|storage|drive|c drive) full"),
    ("network", r"am i (?:connected|online)(?: to the internet)?|is (?:my |the )?internet (?:working|on|down|connected)|"
                r"what(?:'s| is) my (?:local )?ip(?: address)?|which wi-?fi am i (?:on|connected to)|(?:check )?(?:my )?(?:internet|network) (?:connection|status)"),
]


def gb(n):
    return f"{n / 2 ** 30:.1f} GB" if n < 100 * 2 ** 30 else f"{n / 2 ** 30:.0f} GB"


def battery():
    p = _POWER()
    k32.GetSystemPowerStatus(ctypes.byref(p))
    if p.flag & 128 or p.percent == 255:
        return "This PC has no battery, so it's always on mains power.", ""
    say = f"Battery is at {p.percent}%"
    if p.ac == 1:
        say += ", plugged in" + (" and charging" if p.flag & 8 else "")
    elif p.seconds != 0xFFFFFFFF:
        h, m = divmod(p.seconds // 60, 60)
        say += f", about {f'{h} hour{"s" if h != 1 else ""} ' if h else ''}{m} minutes left"
    return say + (". Battery saver is on." if p.saver else "."), ""


def memory():
    m = _MEMORY()
    m.size = ctypes.sizeof(m)
    k32.GlobalMemoryStatusEx(ctypes.byref(m))
    return m.total, m.total - m.free


def _filetime(ft):
    return (ft.dwHighDateTime << 32 | ft.dwLowDateTime) / 1e7


def processes():
    """{pid: (program name, cpu seconds so far, memory in use)} for the processes Windows lets us read."""
    pids = (wt.DWORD * 4096)()
    got = wt.DWORD()
    psapi.EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(got))
    out = {}
    for pid in pids[:got.value // 4]:
        h = k32.OpenProcess(QUERY, False, pid)
        if not h:
            continue
        try:
            times = [wt.FILETIME() for _ in range(4)]
            buf, size, mem = ctypes.create_unicode_buffer(520), wt.DWORD(520), _COUNTERS()
            mem.cb = ctypes.sizeof(mem)
            if not (k32.GetProcessTimes(h, *map(ctypes.byref, times)) and k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))):
                continue
            psapi.GetProcessMemoryInfo(h, ctypes.byref(mem), mem.cb)
            out[pid] = (Path(buf.value).stem, _filetime(times[2]) + _filetime(times[3]), mem.private or mem.ws)
        finally:
            k32.CloseHandle(h)
    return out


def busiest(sample=1.0):
    """CPU use of the whole PC (%), and per program [(name, cpu %, memory bytes)], busiest first. A program's
    processes are added up ("chrome" is dozens), measured over `sample` seconds."""
    def system():
        idle, kernel, user = wt.FILETIME(), wt.FILETIME(), wt.FILETIME()
        k32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))
        return _filetime(idle), _filetime(kernel) + _filetime(user)
    before, (idle0, all0), t0 = processes(), system(), time.perf_counter()
    time.sleep(sample)
    after, (idle1, all1), wall = processes(), system(), time.perf_counter() - t0
    cpus = k32.GetActiveProcessorCount(0xFFFF) or 1
    total = 100 * (1 - (idle1 - idle0) / max(all1 - all0, 1e-9))
    progs = {}
    for pid, (name, cpu, mem) in after.items():
        used = cpu - before[pid][1] if pid in before and before[pid][0] == name else 0.0
        c, m = progs.get(name, (0.0, 0))
        progs[name] = (c + 100 * used / wall / cpus, m + mem)
    return max(0.0, min(100.0, total)), sorted(((n, c, m) for n, (c, m) in progs.items() if n.lower() not in
                                               ("system idle process", "idle", "")), key=lambda p: -p[1])


def slow():
    total, progs = busiest()
    size, used = memory()
    top = [p for p in progs if p[1] >= 1][:3]
    heavy = sorted(progs, key=lambda p: -p[2])[:3]
    say = f"Your processor is {total:.0f}% busy and memory is {100 * used / size:.0f}% full."
    if total > 70 and top:
        say += f" Most of it is {top[0][0]} ({top[0][1]:.0f}%)."
    elif used / size > 0.85 and heavy:
        say += f" Memory is nearly full: {heavy[0][0]} is using {gb(heavy[0][2])}."
    else:
        say += " Nothing looks overloaded right now."
    details = ("Busiest right now:\n" + "\n".join(f"- {n}: {c:.0f}% processor, {gb(m)} memory" for n, c, m in top)
               if top else "") + "\n\nUsing the most memory:\n" + "\n".join(f"- {n}: {gb(m)}" for n, _, m in heavy)
    return say, details.strip()


def memory_use():
    size, used = memory()
    heavy = sorted(busiest(0.2)[1], key=lambda p: -p[2])[:5]
    return (f"You're using {gb(used)} of {gb(size)} of memory ({100 * used / size:.0f}%). The most is "
            f"{heavy[0][0]}, with {gb(heavy[0][2])}.", "\n".join(f"- {n}: {gb(m)}" for n, _, m in heavy))


def disk():
    lines = []
    mask = k32.GetLogicalDrives()
    for i, letter in enumerate(string.ascii_uppercase):
        root = f"{letter}:\\"
        if mask >> i & 1 and k32.GetDriveTypeW(root) == 3:  # fixed disks only: no DVD, USB stick or network drive
            try:
                u = shutil.disk_usage(root)
            except OSError:
                continue
            lines.append((letter, u.free, u.total))
    if not lines:
        return "I couldn't read your disks.", ""
    say = " ".join(f"{l}: has {gb(f)} free of {gb(t)}." for l, f, t in lines[:3])
    if any(f / t < 0.1 for _, f, t in lines):
        say += " That's under 10%, so it's worth clearing space: Downloads and the Recycle Bin are good places to start."
    return say, ""


def network():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # no packet is sent: this just asks which address would be used
            ip = s.getsockname()[0]
    except OSError:
        return "You're not connected to any network.", ""
    try:
        socket.create_connection(("1.1.1.1", 443), timeout=2).close()
        online = True
    except OSError:
        online = False
    wifi = ""
    try:
        out = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True, timeout=3,
                             creationflags=0x08000000).stdout
        m = re.search(r"^\s*SSID\s*:\s*(.+)$", out, re.M)
        wifi = m.group(1).strip() if m else ""
    except (OSError, subprocess.SubprocessError):
        pass
    where = f" on the Wi-Fi network {wifi}" if wifi else ""
    return (f"You're connected{where}, and the internet is working. Your IP address on this network is {ip}." if online
            else f"You're on a network{where} (IP {ip}), but the internet isn't reachable right now."), ""


DO = {"battery": battery, "slow": slow, "memory": memory_use, "disk": disk, "network": network}


def reply(q):
    """(what to say, details) for a PC health question, or None."""
    q = " ".join(q.lower().split()).strip(" ?.!")
    for kind, pat in ASKS:
        if re.fullmatch(pat, q):
            return DO[kind]()
    return None
