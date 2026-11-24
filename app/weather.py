"""Weather and the "good morning" briefing, without the model. "what's the weather", "weather in Pune", "will it rain
tomorrow", "good morning". Weather comes from Open-Meteo (free, no key): the city's name goes to its place search,
then only the place's coordinates go to the forecast. The first city asked about (or "my city is Pune") is kept in
the settings, so after that no city is needed."""
import datetime as dt
import json
import logging
import re
import urllib.parse
import urllib.request

from . import config, health, notes, reminders
from .config import cfg

log = logging.getLogger("pointy")
GEO = "https://geocoding-api.open-meteo.com/v1/search?"
FORECAST = "https://api.open-meteo.com/v1/forecast?"
CITY = r"(?P<city>[a-z][a-z .'-]{1,40}?)"
WHEN = r"(?: (?:today|now|right now|outside|tomorrow))?"
ASK = re.compile(rf"^(?:(?:what(?:'s| is)|whats|how(?:'s| is)|hows|tell me|check|show me) )?(?:the |today's )?"
                 rf"(?:weather|temperature|forecast)(?: like)?{WHEN}(?: (?:in|for|at) {CITY})?{WHEN}$", re.I)
RAIN = re.compile(rf"^(?:is it going to|will it|is it gonna|does it look like it(?:'ll| will)) rain{WHEN}"
                  rf"(?: in {CITY})?{WHEN}$", re.I)
HOME = re.compile(rf"^(?:my city is|i live in|set my (?:weather )?city to) {CITY}$", re.I)
MORNING = re.compile(r"^(?:(?:hey |hi )?(?:pointy,? )?good morning(?:,? pointy)?|brief me|(?:give me |start )?(?:my |the )?"
                     r"(?:morning |daily )?briefing|what(?:'s| is) my day(?: look(?:ing)? like)?)$", re.I)
SKY = ((0, "clear"), (1, "mostly clear"), (2, "partly cloudy"), (3, "cloudy"), (48, "foggy"), (57, "drizzly"),
       (67, "rainy"), (77, "snowy"), (82, "showery"), (86, "snowy"), (99, "stormy"))  # WMO weather codes


def sky(code):
    return next((words for top, words in SKY if code <= top), "")


def _json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Pointy"})
    with urllib.request.urlopen(req, timeout=6) as r:
        return json.loads(r.read(200_000))


def place(city):
    """{"name", "lat", "lon"} for a city's name, or None."""
    got = _json(GEO + urllib.parse.urlencode({"name": city.split(",")[0].strip(), "count": 1}))
    r = (got.get("results") or [None])[0]
    return r and {"name": r["name"], "lat": r["latitude"], "lon": r["longitude"]}


def forecast(p):
    return _json(FORECAST + urllib.parse.urlencode({
        "latitude": p["lat"], "longitude": p["lon"], "timezone": "auto", "forecast_days": 2,
        "current": "temperature_2m,apparent_temperature,weather_code",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code"}))


def describe(f, name, day=0):
    """One or two spoken sentences from a forecast. ponytail: Celsius only; add a setting if anyone needs Fahrenheit."""
    d = f["daily"]
    hi, lo, rain = round(d["temperature_2m_max"][day]), round(d["temperature_2m_min"][day]), d["precipitation_probability_max"][day]
    wet = f", with a {rain}% chance of rain" if rain and rain >= 20 else ", and no rain expected"
    if day:
        return f"Tomorrow in {name}: {sky(d['weather_code'][1])}, {lo} to {hi} degrees{wet}."
    c = f["current"]
    now, feels = round(c["temperature_2m"]), round(c["apparent_temperature"])
    feel = f", but it feels like {feels}" if abs(feels - now) >= 3 else ""
    return f"It's {now} degrees and {sky(c['weather_code'])} in {name}{feel}. Today: {lo} to {hi}{wet}."


def weather(city=None, tomorrow=False):
    """What to say about the weather in this city, or the saved one."""
    try:
        p = None
        if city:
            p = place(city)
            if not p:
                return f"I couldn't find a place called {city}."
            if not cfg.get("city"):  # the first city asked about is home from now on
                cfg["city"] = p
                config.save_config()
        p = p or cfg.get("city")
        if not p:
            return "Which city? Say \"weather in\" and your city once, and I'll remember it."
        return describe(forecast(p), p["name"], 1 if tomorrow else 0)
    except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
        log.warning("weather: %s", e)
        return "I couldn't get the weather right now. Check the internet connection."


def set_home(city):
    try:
        p = place(city)
    except (OSError, ValueError) as e:
        log.warning("weather place search: %s", e)
        return "I couldn't look that place up right now. Check the internet connection."
    if not p:
        return f"I couldn't find a place called {city}."
    cfg["city"] = p
    config.save_config()
    return f"Got it, I'll use {p['name']} for the weather."


def briefing(now=None):
    """Good morning: the day and date, the weather, today's reminders, notes, and the battery when it's low."""
    now = now or dt.datetime.now()
    hello = "Good morning" if now.hour < 12 else "Good afternoon" if now.hour < 17 else "Good evening"
    lines = [f"{hello}! It's {now:%A}, {now.day} {now:%B}, {now:%H:%M}."]
    lines.append(weather() if cfg.get("city") else "Tell me your city for the weather: say \"my city is\" and its name.")
    today = sorted((r for r in reminders.load() if dt.datetime.fromtimestamp(r["due"]).date() == now.date()),
                   key=lambda r: r["due"])
    if today:
        lines.append(f"You have {len(today)} reminder{'s' if len(today) != 1 else ''} today: "
                     + "; ".join(f"{r['text']} at {dt.datetime.fromtimestamp(r['due']):%H:%M}" for r in today) + ".")
    else:
        lines.append("Nothing on your reminders today.")
    n = len(notes.load())
    if n:
        lines.append(f"You have {n} note{'s' if n != 1 else ''}; say \"read my notes\" to hear them.")
    power = health.battery()[0]
    m = re.match(r"Battery is at (\d+)%", power)
    if m and int(m.group(1)) < 30 and "plugged in" not in power:
        lines.append(power)
    return " ".join(lines)


def reply(q):
    """What to say for a weather or briefing question, or None."""
    q = " ".join(q.split()).strip(" ?.!")
    m = ASK.match(q) or RAIN.match(q)
    if m:
        return weather(m.group("city"), "tomorrow" in q.lower())
    m = HOME.match(q)
    if m:
        return set_home(m.group("city"))
    if MORNING.match(q):
        return briefing()
    return None
