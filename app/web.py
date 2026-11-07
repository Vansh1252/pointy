"""Keyless web search (DuckDuckGo's HTML page) and readable text from web pages."""
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urlparse
import logging
import re
import urllib.error
import urllib.request
log = logging.getLogger("pointy")
SEARCH_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
PAGE_TEXT_CHARS = 3000  # per fetched result page


def _get(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": SEARCH_UA, "Accept-Language": "en"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        if "html" not in (r.headers.get("Content-Type") or "text/html"):
            return ""  # a PDF, image or download: nothing to read here
        return r.read(1_500_000).decode(r.headers.get_content_charset() or "utf-8", "replace")


def _strip_tags(fragment):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def parse_search_results(page, n=5):
    out = []
    pattern = r'class="result__a" href="([^"]+)"[^>]*>(.*?)</a>.*?class="result__snippet"[^>]*>(.*?)</a>'
    for href, title, snippet in re.findall(pattern, page, re.S):
        href = unescape(href)
        url = parse_qs(urlparse(href).query).get("uddg", [href])[0]
        if "duckduckgo.com/y.js" in url or not url.startswith("http"):
            continue  # ads and internal links
        out.append({"title": _strip_tags(title), "url": url, "snippet": _strip_tags(snippet)})
        if len(out) == n:
            break
    return out


def web_search(query, n=5):
    page = _get("https://html.duckduckgo.com/html/?" + urlencode({"q": query}))
    if "anomaly" in page.lower() and "result__a" not in page:
        raise RuntimeError("DuckDuckGo is asking for a captcha right now; try again in a few minutes.")
    return parse_search_results(page, n)


class _Readable(HTMLParser):
    """The visible text of a web page, without scripts, menus and footers."""
    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "aside", "button"}
    BLOCK = {"p", "div", "li", "h1", "h2", "h3", "h4", "tr", "br", "section", "article"}

    def __init__(self):
        super().__init__()
        self.depth, self.parts = 0, []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.depth += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.depth:
            self.depth -= 1

    def handle_data(self, data):
        if not self.depth:
            self.parts.append(data)


def page_text_from(url, limit=PAGE_TEXT_CHARS):
    try:
        raw = _get(url, timeout=6)
    except Exception as e:
        log.info("couldn't fetch %s: %s", url, e)
        return ""
    p = _Readable()
    try:
        p.feed(raw)
    except Exception:
        return ""
    lines = [" ".join(line.split()) for line in "".join(p.parts).splitlines()]
    return "\n".join(line for line in lines if len(line) > 30)[:limit]  # drop menu crumbs and labels


def search_context(query):
    """Results plus the text of the top 2 pages, as a note for the model; None when nothing was found."""
    results = web_search(query)
    if not results:
        return None
    with ThreadPoolExecutor(2) as ex:
        texts = list(ex.map(page_text_from, [r["url"] for r in results[:2]]))
    lines = [f"\n\nWeb search results for \"{query}\" (DuckDuckGo). Answer from these, and name the sites you used:"]
    for i, r in enumerate(results, 1):
        lines.append(f"[{i}] {r['title']} ({urlparse(r['url']).netloc})\n{r['snippet']}")
    for i, t in enumerate(texts, 1):
        if t:
            lines.append(f"\nText from [{i}] {results[i - 1]['url']}:\n{t}")
    return {"note": "\n".join(lines), "results": results}
