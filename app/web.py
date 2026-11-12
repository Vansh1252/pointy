"""Keyless web search (DuckDuckGo's HTML page) and readable text from web pages."""
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urlparse
import ipaddress
import json
import logging
import re
import socket
import urllib.error
import urllib.request
log = logging.getLogger("pointy")
SEARCH_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
PAGE_TEXT_CHARS = 3000  # per fetched result page


def is_public(url):
    """Only http(s) addresses on the public internet: never this PC, the local network or other private ranges.
    A page Pointy reads can ask it to fetch a link, so a link to the user's router or a local server is refused.
    ponytail: the name is looked up again when connecting (DNS rebinding); pin the checked IP if that matters."""
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        return False
    try:
        addresses = {info[4][0].split("%")[0] for info in socket.getaddrinfo(p.hostname, p.port or None)}
    except (OSError, UnicodeError, ValueError):
        return False
    return bool(addresses) and all(ipaddress.ip_address(a).is_global for a in addresses)


class _PublicRedirects(urllib.request.HTTPRedirectHandler):
    """A public page can't redirect to a private address either."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_public(newurl):
            raise urllib.error.URLError(f"refused a redirect to a private address: {urlparse(newurl).hostname}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_PublicRedirects)


def _get(url, timeout=8):
    if not is_public(url):
        raise urllib.error.URLError(f"refused a private or non-web address: {urlparse(url).hostname or url[:60]}")
    req = urllib.request.Request(url, headers={"User-Agent": SEARCH_UA, "Accept-Language": "en"})
    with _opener.open(req, timeout=timeout) as r:
        if "html" not in (r.headers.get("Content-Type") or "text/html"):
            return ""  # a PDF, image or download: nothing to read here
        return r.read(1_500_000).decode(r.headers.get_content_charset() or "utf-8", "replace")


FIRST_VIDEO = re.compile(r'"videoRenderer":\{"videoId":"([\w-]{11})".*?"title":\{"runs":\[\{"text":"(.*?)"', re.S)


def first_video(query):
    """The top YouTube result for a search: (watch address, title), or None. Ads aren't videoRenderers."""
    try:
        page = _get("https://www.youtube.com/results?" + urlencode({"search_query": query}), timeout=10)
    except (OSError, ValueError):
        log.exception("YouTube search failed")
        return None
    m = FIRST_VIDEO.search(page[:1_500_000])
    if not m:
        return None
    try:
        title = json.loads(f'"{m.group(2)}"')  # JSON escapes: "Rock & Roll"
    except ValueError:
        title = m.group(2)
    return f"https://www.youtube.com/watch?v={m.group(1)}", title.strip()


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
