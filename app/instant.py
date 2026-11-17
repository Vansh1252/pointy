"""Instant answers, without the model: the time, the date, sums ("what's 15% of 2400", "12 times 7") and unit
conversions ("30 celsius in fahrenheit", "how many cm in 6 feet"). A model call takes 5-30 s for these, and small
models get arithmetic wrong."""
import ast
import datetime as dt
import math
import operator
import re

OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
       ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos}
LEAD = re.compile(r"^(?:what(?:'s| is| are)|whats|how much is|how much are|calculate|compute|convert|tell me)\s+", re.I)
TIME = re.compile(r"^(?:what(?:'s| is) the time|what time is it|whats the time|time)(?: now| right now)?$", re.I)
DATE = re.compile(r"^(?:what(?:'s| is) (?:the date|today'?s date|the day)(?: today)?|what day is (?:it|today)|"
                  r"what(?:'s| is) today|today'?s date|what date is it(?: today)?)$", re.I)
SAID = [(r"\bmultiplied by\b|\btimes\b|(?<=\d)\s*[x×]\s*(?=\d)", "*"), (r"\bdivided by\b|\bover\b|÷", "/"),
        (r"\bplus\b", "+"), (r"\bminus\b", "-"), (r"\bto the power of\b|\^", "**"), (r"\bsquared\b", "**2"),
        (r"\bcubed\b", "**3"), (r",(?=\d{3})", "")]
PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|percent) of\s*(\d+(?:\.\d+)?)", re.I)
ROOT = re.compile(r"^(?:the )?square root of (\d+(?:\.\d+)?)$", re.I)
# Units as (what kind, how many of the base unit one is). Temperature is done apart.
UNITS = {}
for kind, table in {
    "length": {"km kilometer kilometre kilometers kilometres": 1000, "m meter metre meters metres": 1,
               "cm centimeter centimetre centimeters centimetres": 0.01, "mm millimeter millimetre millimeters millimetres": 0.001,
               "mile miles mi": 1609.344, "ft foot feet": 0.3048, "in inch inches": 0.0254, "yd yard yards": 0.9144},
    "weight": {"kg kilo kilos kilogram kilograms": 1, "g gram grams": 0.001, "lb lbs pound pounds": 0.45359237,
               "oz ounce ounces": 0.028349523125, "ton tons tonne tonnes": 1000},
    "volume": {"l liter litre liters litres": 1, "ml milliliter millilitre milliliters millilitres": 0.001,
               "gallon gallons gal": 3.785411784, "cup cups": 0.2365882365},
}.items():
    for names, size in table.items():
        UNITS.update({n: (kind, size) for n in names.split()})
TEMP = {"c": "c", "celsius": "c", "centigrade": "c", "f": "f", "fahrenheit": "f", "k": "k", "kelvin": "k"}
NAME = {"c": "degrees Celsius", "f": "degrees Fahrenheit", "k": "kelvin"}
UNIT = r"(?:degrees? )?([a-z]+)"
CONVERT = re.compile(rf"^(-?\d+(?:\.\d+)?)\s*{UNIT} (?:to|in|into|as) {UNIT}$", re.I)
HOW_MANY = re.compile(rf"^how many {UNIT} (?:are |is )?(?:there )?in (?:a |an |one )?(-?\d+(?:\.\d+)?)?\s*{UNIT}$", re.I)


def number(v):
    """12.0 -> "12", 3.14159265 -> "3.1416", 1234567 -> "1,234,567"."""
    if abs(v - round(v)) < 1e-9 and abs(v) < 1e15:
        return f"{round(v):,}"
    return f"{v:,.4f}".rstrip("0").rstrip(".") if abs(v) >= 0.001 else f"{v:.3g}"


def _eval(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in OPS:
        a, b = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and (abs(b) > 100 or abs(a) > 1e6):
            raise ValueError("too big")
        return OPS[type(node.op)](a, b)
    if isinstance(node, ast.UnaryOp) and type(node.op) in OPS:
        return OPS[type(node.op)](_eval(node.operand))
    raise ValueError("not a sum")


def calculate(text):
    """The value of a sum said in words or typed ("15% of 2400", "12 times 7", "(3+4)*2"), or None."""
    m = ROOT.match(text)
    if m:
        return math.sqrt(float(m.group(1)))
    e = PERCENT.sub(r"(\1/100*\2)", text)
    for pat, op in SAID:
        e = re.sub(pat, op, e, flags=re.I)
    e = e.replace("%", "/100")
    if not re.fullmatch(r"[\d\s.+\-*/()]+", e) or not re.search(r"\d\s*(?:[+\-*/]|\*\*)\s*[\d(]|\)", e):
        return None  # needs a number, an operation and another number: "what is 2026" isn't a sum
    try:
        return float(_eval(ast.parse(e.strip(), mode="eval").body))
    except (SyntaxError, ValueError, ZeroDivisionError, OverflowError, TypeError):
        return None


def convert(value, a, b):
    """value in unit a, in unit b: (number, b's name), or None when they aren't the same kind of thing."""
    a, b = a.lower(), b.lower()
    if a in TEMP and b in TEMP:
        c = {"c": value, "f": (value - 32) * 5 / 9, "k": value - 273.15}[TEMP[a]]
        return {"c": c, "f": c * 9 / 5 + 32, "k": c + 273.15}[TEMP[b]], NAME[TEMP[b]]
    if a in UNITS and b in UNITS and UNITS[a][0] == UNITS[b][0]:
        return value * UNITS[a][1] / UNITS[b][1], b
    return None


def answer(question, now=None):
    """What to say for a question these cover, or None (the model answers it as usual)."""
    q = " ".join(question.split()).strip(" .!?=")
    now = now or dt.datetime.now()
    if TIME.match(q):
        return f"It's {now:%H:%M}."
    if DATE.match(q):
        return f"It's {now:%A}, {now.day} {now:%B %Y}."
    body = LEAD.sub("", q)
    m = CONVERT.match(body)
    if m:
        got = convert(float(m.group(1)), m.group(2), m.group(3))
        return got and f"{number(float(m.group(1)))} {NAME.get(TEMP.get(m.group(2).lower()), m.group(2))} is {number(got[0])} {got[1]}."
    m = HOW_MANY.match(q)
    if m:
        n = float(m.group(2) or 1)
        got = convert(n, m.group(3), m.group(1))
        return got and f"{number(n)} {m.group(3)} is {number(got[0])} {got[1]}."
    value = calculate(body)
    if value is not None and (body != q or not re.search(r"[a-z]", body, re.I)):  # "what's 12 times 7" or "12*7"
        return f"{body[:1].upper()}{body[1:]} is {number(value)}."
    return None
