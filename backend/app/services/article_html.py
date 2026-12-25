"""Saved articles: from a web page (or a Markdown file) to a clean, safe Markdown text with local pictures, and from that
Markdown to the HTML the reader and the EPUB show.

* ``prepare`` - the whole page as it came: lazy-loaded pictures get their real address (``data-src``, ``srcset``,
  ``<picture>``), every link and picture address made absolute, scripts out (also the HTML kept in the MHTML copy);
* ``extract`` - the readable part (readability) and what the page says about itself: title, author, site, language,
  publication date (JSON-LD, Open Graph / article meta, ``<time>``), the canonical address;
* ``localize`` - every picture of the text stored in the article's ``images/`` folder (``Pictures``: checked, one copy
  per content, caps on count and size) from where it can come without a request (a ``data:`` address, a part of the
  MHTML, a file next to a dropped Markdown file) or, only when the caller passes a fetcher, from the web. A picture
  that cannot be stored keeps its remote address: the reader shows it as a link, never loads it;
* ``sanitize`` - an allow-list (nh3): no scripts, styles, event attributes, forms, frames or ``javascript:`` links;
* ``to_markdown`` / ``render`` - Markdown out (markdownify; the page's text stays text: a "<script>" written about is
  escaped) and back to HTML (markdown-it, then sanitized again), with local pictures pointing at the app and remote
  ones turned into links.

Nothing here reads the network: fetching is the caller's (services/net_fetch.py) and only when the user saved a page.
"""

from __future__ import annotations

import base64
import binascii
import codecs
import hashlib
import io
import json
import logging
import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Callable

import nh3
from lxml import etree
from lxml import html as lhtml
from markdownify import MarkdownConverter

log = logging.getLogger(__name__)

MAX_IMAGES = 100  # pictures stored per article
MAX_IMAGE_BYTES = 10 * 1024 * 1024  # one picture
MAX_IMAGES_TOTAL = 50 * 1024 * 1024  # all pictures of one article
MAX_PIXELS = 50_000_000  # a picture larger than this (decoded) is refused: a decompression bomb
MAX_HTML_CHARS = 8 * 1024 * 1024  # a page's HTML (the bookmarklet's and a fetched one)
MAX_MARKDOWN_BYTES = 4 * 1024 * 1024  # a dropped Markdown file

ALLOWED_TAGS = {
    "p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "a", "img", "figure", "figcaption", "ul", "ol", "li",
    "blockquote", "pre", "code", "em", "strong", "b", "i", "u", "s", "del", "ins", "sup", "sub", "small", "mark",
    "table", "thead", "tbody", "tfoot", "tr", "th", "td", "caption", "dl", "dt", "dd", "abbr", "q", "cite", "kbd",
    "samp", "var", "span", "div", "section", "article", "aside", "details", "summary", "time",
}
ALLOWED_ATTRIBUTES = {
    "a": {"href", "title"}, "img": {"src", "alt", "title", "width", "height"}, "th": {"colspan", "rowspan", "scope"},
    "td": {"colspan", "rowspan"}, "ol": {"start", "reversed"}, "abbr": {"title"}, "time": {"datetime"},
}
URL_SCHEMES = {"http", "https", "mailto"}
DROP_WITH_CONTENT = {"script", "style", "noscript", "template", "iframe", "object", "embed", "svg", "math", "form",
                     "button", "select", "textarea", "input", "canvas", "audio", "video", "head", "title"}
LAZY_ATTRS = ("data-src", "data-lazy-src", "data-original", "data-lazy", "data-url", "data-hi-res-src")
LAZY_SRCSET = ("data-srcset", "data-lazy-srcset")
LOCAL_IMAGE = re.compile(r"^images/[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
# query parameters that only track where a click came from: never part of what a page is
TRACKING = re.compile(r"^(utm_[a-z]+|fbclid|gclid|dclid|gbraid|wbraid|mc_cid|mc_eid|igshid|yclid|msclkid|_ga|_gl|"
                      r"ref_src|ref_url|spm|cmpid|mkt_tok|oly_[a-z_]+|vero_[a-z_]+|__s)$", re.I)
WIDEST = 2400  # pixels: the largest choice of a srcset that is taken
IMAGE_TYPES = {"JPEG": ".jpg", "PNG": ".png", "GIF": ".gif", "WEBP": ".webp", "AVIF": ".avif"}


# --- addresses ------------------------------------------------------------------------------------------------------

def site_of(url: str | None) -> str | None:
    """The host of an address without "www." (lower case), None for anything without one."""
    try:
        host = (urllib.parse.urlsplit(url or "").hostname or "").lower()
    except ValueError:
        return None
    host = host.removeprefix("www.")
    return host or None


def url_key(url: str | None) -> str | None:
    """The address as the same page: scheme and host in lower case without "www.", no fragment, no tracking
    parameters, the query sorted, no trailing slash. None for something that is no http(s) address."""
    try:
        parts = urllib.parse.urlsplit((url or "").strip())
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    host = parts.hostname.lower().removeprefix("www.")
    try:
        port = parts.port
    except ValueError:
        return None
    netloc = host + (f":{port}" if port and port not in (80, 443) else "")
    query = sorted((k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
                   if not TRACKING.match(k))
    path = parts.path.rstrip("/") or "/"
    return urllib.parse.urlunsplit(("https", netloc, path, urllib.parse.urlencode(query), ""))[:2048]


def is_web(url: str | None) -> bool:
    try:
        return urllib.parse.urlsplit(url or "").scheme.lower() in ("http", "https")
    except ValueError:
        return False


# --- dates ----------------------------------------------------------------------------------------------------------

def parse_date(value) -> datetime | None:
    """A date as naive UTC: ISO 8601 (with or without a time or an offset), RFC 2822 (mail and MHTML headers), a
    ``date`` / ``datetime`` (YAML front matter), a date as people write it (``article_facts.written_date``). None for
    anything else or a year outside 1900..2200."""
    if value is None or value == "":
        return None
    out: datetime | None = None
    if isinstance(value, datetime):
        out = value
    elif isinstance(value, date):
        out = datetime(value.year, value.month, value.day)
    elif isinstance(value, (int, float)):
        return None
    else:
        text = str(value).strip()
        if not text:
            return None
        try:
            out = datetime.fromisoformat(text.replace("Z", "+00:00") if text.endswith("Z") else text)
        except ValueError:
            try:
                out = parsedate_to_datetime(text)
            except (TypeError, ValueError, IndexError):
                from .article_facts import written_date

                m = re.match(r"^\d{4}-\d{2}-\d{2}", text)
                out = written_date(m[0] if m else text)
    if out is None:
        return None
    if out.tzinfo is not None:
        out = out.astimezone(UTC).replace(tzinfo=None)
    if not 1900 <= out.year <= 2200:
        return None
    return out


# --- the page -------------------------------------------------------------------------------------------------------

# what browsers read for a charset a page names: the wider set of the same bytes (curly quotes in "iso-8859-1")
_WIDER = {"iso8859-1": "cp1252", "ascii": "cp1252", "iso8859-9": "cp1254", "gb2312": "gb18030", "gbk": "gb18030",
          "shift_jis": "cp932", "euc_kr": "cp949"}


def decode_html(data: bytes, charset: str | None = None) -> str:
    """A page's bytes as text: the BOM, the HTTP charset, a ``<meta charset>`` in the first 4 KB or the encoding of an XML
    declaration, else UTF-8 (when none of them fits every byte: the first of them, bytes that do not decode become
    U+FFFD)."""
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", errors="replace")
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", errors="replace")
    candidates = [charset] if charset else []
    m = re.search(rb"""<meta[^>]+charset\s*=\s*["']?([A-Za-z0-9_.:-]{2,40})""", data[:4096], re.I) \
        or re.match(rb"""\s*<\?xml\s[^>]*?\bencoding\s*=\s*["']([A-Za-z0-9_.:-]{2,40})""", data[:4096])
    if m:
        candidates.append(m[1].decode("ascii"))
    for errors, names in (("strict", [*candidates, "utf-8"]), ("replace", candidates)):
        for name in names:
            try:
                enc = codecs.lookup(name).name
                return data.decode(_WIDER.get(enc, enc), errors)
            except (LookupError, ValueError):  # no such charset, one that is no text ("hex"), bytes outside it
                continue
    return data.decode("utf-8", errors="replace")


REFRESH_MAX_DELAY = 10  # seconds: a refresh this soon is a redirect (a longer one reloads a live page)
_META = re.compile(r"<meta\b[^>]*>", re.I)
# a page may hold any text here: each pattern reads it once from left to right (a long run of blanks or letters must
# not be tried again from every place in it)
_ATTR = re.compile(r"""(?<![a-zA-Z-])([a-zA-Z-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""")
_REFRESH = re.compile(r"\s*(\d+(?:\.\d+)?)\s*(?:[;,]\s*(?:url\s*=\s*)?(.*))?", re.I | re.S)
_JS_LOCATION = re.compile(r"""(?:window\.|document\.|top\.|self\.)?location(?:\.href)?\s*=\s*['"]|"""
                          r"""location\.(?:replace|assign)\s*\(""", re.I)


def meta_refresh(page_html: str) -> tuple[float, str] | None:
    """A ``<meta http-equiv="refresh" content="N; url=...">`` of the page (the first 64 KB): (delay, target address
    as written), None without one (or one without a target: a plain reload)."""
    head = page_html[:65536]
    for tag in _META.findall(head[:head.rfind(">") + 1]):
        attrs = {m[0].lower(): (m[1] or m[2] or m[3]) for m in _ATTR.findall(tag)}
        if attrs.get("http-equiv", "").strip().lower() != "refresh":
            continue
        m = _REFRESH.fullmatch(attrs.get("content") or "")
        target = (m[2] or "").strip() if m else ""
        if target[:1] in ("'", '"'):
            target = target[1:].partition(target[0])[0]
        target = target.strip(" \t\r\n\f'\"")
        if target:
            import html as entities

            return float(m[1]), entities.unescape(target).strip()
    return None


_DECLARATION = re.compile(r"\s*<\?xml\b[^>]*>")


def _parsed(page_html: str):
    """The page read by lxml, which refuses a text that begins with an XML declaration (XHTML) of its encoding."""
    text = page_html[:MAX_HTML_CHARS]
    m = _DECLARATION.match(text)
    return lhtml.document_fromstring(text[m.end():] if m else text)


def redirect_stub(page_html: str) -> str | None:
    """Why a page is only a stop on the way to another address (a refresh with a target, or a script that sets the
    location on a page with hardly any text), None for a real page."""
    hit = meta_refresh(page_html)
    if hit is not None:
        return f"it forwards to {hit[1][:200]}"
    if not _JS_LOCATION.search(page_html[:65536]):
        return None
    try:
        doc = _parsed(page_html)
    except (etree.ParserError, ValueError):
        return None
    for el in doc.xpath("//script|//style|//noscript|//head"):
        el.drop_tree()
    if len(re.findall(r"\w+", doc.text_content())) < 60:
        return "a script sends the browser on to another address"
    return None


def _doc(page_html: str):
    if not page_html[:MAX_HTML_CHARS].strip():
        raise ValueError("The page is empty")
    try:
        return _parsed(page_html)
    except (etree.ParserError, ValueError) as exc:
        raise ValueError(f"The page cannot be read: {exc}") from None


_SET_ADDRESS = re.compile(r"[\s,]*(\S+)")
_SET_SIZE = re.compile(r"[^,(]*(?:\([^)]*\)[^,(]*)*(?:,|$)")
_WIDTH = re.compile(r"(?<![\d.])([\d.]+)([wx])(?:\s|,|$)")  # from the first digit only: linear on a row of digits


def _srcset(value: str) -> list[tuple[str, float]]:
    """(address, width) of every choice of a ``srcset``, as a browser reads it: an address may hold commas
    ("/w_800,h_400/a.jpg"), a comma right after one ends the choice. A density counts as 1000 per "x"."""
    out: list[tuple[str, float]] = []
    at = 0
    while m := _SET_ADDRESS.match(value, at):
        address, at, width = m[1], m.end(), 0.0
        if address.endswith(","):
            address = address.rstrip(",")
        else:
            size = _SET_SIZE.match(value, at)
            at = size.end() if size and size.end() > at else len(value)
            if size and (w := _WIDTH.search(size[0])) and w[1].count(".") < 2 and w[1] != ".":
                width = float(w[1]) * (1 if w[2] == "w" else 1000)
        if address:
            out.append((address, width))
    return out


def _largest(choices: list[tuple[str, float]]) -> str:
    """The largest choice up to ``WIDEST``: big enough, an e-reader or a tablet never needs more."""
    return max([c for c in choices if c[1] <= WIDEST] or choices[:1], key=lambda c: c[1])[0]


def _placeholder(src: str | None) -> bool:
    if not src:
        return True
    low = src.strip().lower()
    return low.startswith("data:") and len(low) < 400 or low in ("#", "about:blank")


# names of the empty or tiny pictures a page shows until the real one is there: such an address is taken last
_STAND_IN = re.compile(r"(?:^|[/_-])(?:spacer|blank|placeholder|transparent|pixel|lazy(?:load)?|loading|1x1|empty|blur|lqip)"
                       r"[\w.-]*\.(?:gif|png|svg|jpe?g|webp)(?:$|\?)|[-_]\d{1,2}x\d{1,2}\.\w{3,4}(?:$|\?)"
                       r"|[?&](?:w|width)=\d{1,2}(?:&|$)|/w_\d{1,2}[,/]", re.I)


def _stand_in(src: str | None) -> bool:
    return _placeholder(src) or src.strip().lower().startswith("data:image/svg") \
        or len(src) <= 2048 and bool(_STAND_IN.search(src))


def _source_rank(source) -> tuple[int, bool]:
    """The sources of a ``<picture>``: file types every reader opens first, the crop for a phone or the dark version
    last."""
    kind = (source.get("type") or "").lower()
    media = (source.get("media") or "").lower()
    return {"image/webp": 1, "image/avif": 2}.get(kind, 3 if kind in ("image/jxl", "image/heic") else 0), \
        "max-width" in media or "dark" in media


def _candidates(img, picture=None) -> list[str]:
    """Every address a picture names, the best first: a lazy-loader's real address; the largest choice of the
    ``srcset`` that names ``src`` too (the same picture); ``src``; the other choices (those of its ``<picture>`` too),
    largest first; last a ``src`` that looks like a stand-in."""
    src = (img.get("src") or "").strip()
    sets = [img.get(a) for a in ("srcset", *LAZY_SRCSET) if img.get(a)]
    if picture is not None:
        sources = sorted(picture.iter("source"), key=_source_rank)
        sets += [s.get("srcset") or s.get("data-srcset") or "" for s in sources]
    choices = [c for value in sets if (c := _srcset(value))]
    out = [img.get(a) for a in LAZY_ATTRS if img.get(a)]
    last = []
    if not _placeholder(src):
        same = next((c for c in choices if any(address == src for address, _w in c)), None)
        if same:
            out.append(_largest(same))
        (last if _stand_in(src) else out).append(src)
    out += [_largest(c) for c in choices]
    out += [address for c in choices for address, _w in c]
    return list(dict.fromkeys(a.strip() for a in out + last if a and a.strip()))


def _noscript_pictures(doc) -> None:
    """The picture a page keeps for browsers without scripts, where the one before it has no real address or there is
    none. Only its address and its description come along."""
    for ns in doc.xpath("//body//noscript[.//img]"):
        real = ns.find(".//img")
        if len(" ".join(ns.text_content().split())) > 40 or _stand_in(real.get("src")) \
                or {real.get("width"), real.get("height")} & {"0", "1"}:  # a text for such browsers; a counting pixel
            continue
        before = ns.getprevious()
        shown = [] if before is None else [before] if before.tag == "img" else list(before.iter("img"))
        if shown:
            if any(not _stand_in(c) for c in _candidates(shown[-1])):
                continue
            img = shown[-1]
        elif ns.xpath("ancestor::article|ancestor::main|ancestor::figure|ancestor::p"):
            img = lhtml.Element("img")
            ns.addprevious(img)
        else:
            continue
        for name in ("src", "srcset", "alt"):
            if real.get(name):
                img.set(name, real.get(name))
        ns.drop_tree()


def prepare(page_html: str, url: str | None, have: Callable[[str], bool] | None = None) -> str:
    """The page as one static document: real picture addresses for lazy-loaded ones, absolute addresses, no scripts.
    ``have(address)``: a picture is at hand for that (absolute) address (an MHTML part): that one is chosen. Raises
    ValueError for an empty or unreadable page."""
    doc = _doc(page_html)
    for el in doc.xpath("//script|//template"):
        el.drop_tree()
    for el in doc.xpath("//meta[@http-equiv]"):
        if (el.get("http-equiv") or "").lower() in ("refresh", "content-security-policy"):
            el.drop_tree()
    base = url if url and is_web(url) else None
    for img in doc.xpath("//amp-img"):
        img.tag = "img"
    _noscript_pictures(doc)
    for img in doc.xpath("//img"):
        cands = _candidates(img, next(img.iterancestors("picture"), None))  # <source> has no end tag: it may hold the img
        chosen = None
        if have is not None:
            chosen = next((c for c in cands if have(urllib.parse.urljoin(base or "", c))), None)
        chosen = chosen or (cands[0] if cands else None)
        if chosen:
            img.set("src", chosen)
        for a in ("srcset", "sizes", "loading", "decoding") + LAZY_ATTRS + LAZY_SRCSET:
            if a in img.attrib:
                del img.attrib[a]
    for el in doc.iter():
        if not isinstance(el.tag, str):
            continue
        for attr in list(el.attrib):
            if attr.lower().startswith("on"):
                del el.attrib[attr]
    if base:
        try:
            doc.make_links_absolute(base, resolve_base_href=True, handle_failures="discard")
        except (ValueError, TypeError):
            pass
    return lhtml.tostring(doc, encoding="unicode", doctype="<!DOCTYPE html>")


@dataclass
class Extracted:
    title: str = ""
    byline: str | None = None
    site_name: str | None = None
    published_at: datetime | None = None
    language: str | None = None
    canonical: str | None = None
    excerpt: str | None = None
    content_html: str = ""


def _meta(doc, *names: str) -> str | None:
    for name in names:
        for attr in ("property", "name", "itemprop"):
            hits = doc.xpath(f'//meta[translate(@{attr}, "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")'
                             f'="{name}"]/@content')
            for hit in hits:
                value = " ".join(str(hit).split())
                if value:
                    return value
    return None


def _json_ld(doc) -> list[dict]:
    out: list[dict] = []

    def walk(node):
        if isinstance(node, list):
            for x in node:
                walk(x)
        elif isinstance(node, dict):
            out.append(node)
            if isinstance(node.get("@graph"), list):
                walk(node["@graph"])

    for script in doc.xpath('//script[@type="application/ld+json"]'):
        text = re.sub(r"^\s*(?:<!--|//\s*<!\[CDATA\[|<!\[CDATA\[)|(?:-->|//\s*\]\]>|\]\]>)\s*$", "", script.text or "")
        for form in (text, re.sub(r",(?=\s*[}\]])", "", text)):  # a comma left before a closing bracket
            try:
                walk(json.loads(form, strict=False))
                break
            except (ValueError, TypeError, RecursionError):
                continue
    return out


def _types(node: dict) -> set[str]:
    kind = node.get("@type")
    return {str(t).lower() for t in (kind if isinstance(kind, list) else [kind]) if t}


def _ld_author(author, by_id: dict[str, dict]) -> str | None:
    """The author of a JSON-LD node: a name, an object with one, a reference to one ("@id"), or a list of them."""
    if isinstance(author, list):
        return ", ".join([n for a in author[:4] if not isinstance(a, list) and (n := _ld_author(a, by_id))]) or None
    if isinstance(author, dict):
        if not author.get("name"):
            author = by_id.get(str(author.get("@id")), {})
        author = author.get("name")
    return " ".join(author.split()) or None if isinstance(author, str) else None


TITLE_SEPARATORS = (" | ", " - ", " – ", " — ", " · ", " :: ", " » ", " / ")


def _key(text: str | None) -> str:
    return re.sub(r"\W+", "", (text or "").casefold())


def _brands(site_name: str | None, url: str | None) -> list[str]:
    """The names a site goes by: its own name, its host, the host's main label ("en.example.org" -> "example")."""
    out = [_key(site_name)] if site_name else []
    host = site_of(url) or ""
    if host:
        out.append(_key(host))
        labels = [x for x in host.split(".") if x]
        if len(labels) >= 2:
            out.append(_key(labels[-2]))
    return [x for x in out if len(x) >= 3]


def is_site(text: str | None, brands: list[str]) -> bool:
    """Whether ``text`` is the site's name and nothing else ("The Example" on example.org)."""
    k = _key(text)
    return bool(k) and any(k == b or (len(b) >= 5 and b in k and len(k) - len(b) <= 4) for b in brands)


def strip_site(title: str | None, site_name: str | None, url: str | None, *others: str | None) -> str | None:
    """A title without the site's name set off by a separator: after it ("Foo - Example wiki" -> "Foo"), only when
    that last part names the site (its name, its host) or the part before it is what the page shows elsewhere
    (``others``); or before it ("Example wiki - Foo"), only when that part is the site's name (``is_site``)."""
    if not title:
        return title
    brands = _brands(site_name, url)
    for sep in TITLE_SEPARATORS:
        head, _, tail = (x.strip() for x in title.partition(sep))
        if tail and is_site(head, brands) and not is_site(tail, brands):
            return tail
    for sep in TITLE_SEPARATORS:
        if sep not in title:
            continue
        head, tail = (x.strip() for x in title.rsplit(sep, 1))
        if not head or len(tail.split()) > 6:
            continue
        k = _key(tail)
        if (k and any(k in b or b in k for b in brands)) or any(o and _key(o) == _key(head) for o in others):
            return head
    return title


def choose_title(*, og: str | None, h1: str | None, page: str | None, headline: str | None,
                 site_name: str | None, url: str | None) -> str:
    """The title the page shows. The Open Graph title, the first <h1> and <title> (each without the site's name)
    first, none that is only the site's name; JSON-LD's ``headline`` only when none of them says anything, or when it agrees with one of them: on some
    sites it is a description sentence, not the title."""
    og_t = strip_site(og, site_name, url, h1, page)
    page_t = strip_site(page, site_name, url, h1, og)
    brands = _brands(site_name, url)
    if any(t and not is_site(t, brands) for t in (og_t, h1, page_t)):  # a site's name (the logo is often an <h1>)
        og_t, h1, page_t = (None if is_site(t, brands) else t for t in (og_t, h1, page_t))
    shown = [t for t in (og_t, h1, page_t) if t]
    if h1 and any(_key(h1) == _key(t) for t in (og_t, page_t) if t):
        return h1  # two of them agree: the heading on the page
    if og_t:
        return og_t
    if page_t and h1 and _key(h1) in _key(page_t):
        return h1
    if shown:
        return page_t or h1 or ""
    return headline or ""


# the JSON-LD types that describe an article; what the site says of a "WebPage" counts after all of them
ARTICLE_TYPES = {"article", "newsarticle", "blogposting", "report", "scholarlyarticle", "techarticle", "recipe", "howto",
                 "review", "analysisnewsarticle", "opinionnewsarticle", "reportagenewsarticle", "reviewnewsarticle",
                 "backgroundnewsarticle", "liveblogposting", "socialmediaposting", "discussionforumposting", "qapage",
                 "medicalwebpage", "advertisercontentarticle"}


def page_info(page_html: str, url: str | None) -> Extracted:
    """What the page says about itself (no readable text): title, author, site, language, publication date. The
    metadata first, then what the page shows (``services/article_facts.py``)."""
    from . import article_facts, article_shape

    doc = _doc(page_html)
    info = Extracted()
    nodes = _json_ld(doc)
    by_id = {n["@id"]: n for n in nodes if isinstance(n.get("@id"), str) and n.get("name")}
    articles = sorted((n for n in nodes if _types(n) & (ARTICLE_TYPES | {"webpage"})),
                      key=lambda n: not _types(n) & ARTICLE_TYPES)
    headline = None
    authors: list[str | None] = []
    for n in articles:
        info.published_at = info.published_at or parse_date(n.get("datePublished") or n.get("dateCreated"))
        authors.append(_ld_author(n.get("author"), by_id))
        if headline is None and isinstance(n.get("headline"), str):
            headline = " ".join(n["headline"].split()) or None
    info.site_name = _meta(doc, "og:site_name", "application-name")
    h1 = next((text for h in doc.xpath("//article//h1 | //main//h1") or doc.xpath("//h1")
               if (text := article_shape.heading_text(h))), None)
    info.title = choose_title(og=_meta(doc, "og:title", "twitter:title"), h1=h1,
                              page=" ".join((doc.findtext(".//title") or "").split()) or None, headline=headline,
                              site_name=info.site_name, url=url)
    authors += [_meta(doc, name) for name in ("author", "article:author", "parsely-author", "sailthru.author", "dc.creator")]
    authors.append(", ".join(dict.fromkeys(" ".join(str(a).split()) for a in
                                           doc.xpath("//meta[@name='citation_author']/@content")[:4])))
    # (a profile address is no name)
    info.byline = next((a for a in authors if a and not is_web(a)), None) or article_facts.author(doc)
    info.published_at = info.published_at or parse_date(_meta(
        doc, "article:published_time", "datepublished", "date", "dc.date", "dc.date.issued", "pubdate",
        "publish-date", "parsely-pub-date", "sailthru.date", "citation_publication_date", "citation_date")) \
        or article_facts.published(doc, parse_date)
    lang = (doc.get("lang") or doc.get("{http://www.w3.org/XML/1998/namespace}lang") or "").strip()
    if not lang:
        lang = _meta(doc, "og:locale", "language", "content-language") or ""
    m = re.match(r"^([A-Za-z]{2,3})(?:[-_][A-Za-z0-9]{2,8})?", lang)
    info.language = m[1].lower() if m else None
    canonical = doc.xpath('//link[translate(@rel, "CANONICAL", "canonical")="canonical"]/@href')
    if canonical and is_web(str(canonical[0])):
        info.canonical = urllib.parse.urljoin(url or "", str(canonical[0]))
    info.excerpt = _meta(doc, "og:description", "description", "twitter:description")
    return info


def extract(page_html: str, url: str | None, info: Extracted | None = None) -> Extracted:
    """The readable part of a page (``services/article_shape.py``) and what it says about itself (``info``:
    ``page_info`` of the page as it came, with its JSON-LD scripts; default: read from ``page_html``). The page should
    come through ``prepare`` first (picture addresses). Raises ValueError when nothing readable is found."""
    from . import article_shape

    info = info if info is not None else page_info(page_html, url)
    try:
        doc = _doc(page_html)
        article_shape.tidy(doc, url)
        rd = article_shape.Page(lhtml.tostring(doc, encoding="unicode", doctype="<!DOCTYPE html>"), url=url)
        content = article_shape.finish(rd.summary(html_partial=True, keep_all_images=True))
        if not info.title:
            info.title = " ".join((rd.short_title() or "").split())
    except Exception as exc:  # noqa: BLE001 - readability raises its own types for odd pages
        log.info("Readability gave up on %s (%s): the whole body is kept", url or "a page", exc)
        doc = _doc(page_html)
        body = doc.find(".//body")
        content = lhtml.tostring(body if body is not None else doc, encoding="unicode")
    info.content_html = content
    if not text_of(content).strip() and "<img" not in content:
        raise ValueError("No readable text found on the page")
    return info


def text_of(fragment: str) -> str:
    try:
        return lhtml.fragment_fromstring(fragment or "<div></div>", create_parent="div").text_content()
    except (etree.ParserError, ValueError):
        return ""


def words(markdown: str) -> int:
    """The number of words, without the addresses of links and pictures."""
    out = []
    for part in (markdown or "").split():
        start, end = part.find("("), part.rfind(")")
        out.append(part if start < 0 or end < start + 2 else f"{part[:start]} {part[end + 1:]}")
    return len(re.findall(r"\w+", re.sub(r"!\[|\]", " ", " ".join(out))))


# --- pictures -------------------------------------------------------------------------------------------------------

class Refused(Exception):
    """A picture that is not kept (too big, too many, not a picture)."""


def sniff(data: bytes) -> str | None:
    """The file type of a picture's bytes (".jpg", ".png", ".gif", ".webp", ".avif", ".svg") after decoding it, None
    for anything else. A raster picture must decode and stay below ``MAX_PIXELS``; an SVG must be an <svg> document."""
    head = data[:512].lstrip()
    if head[:5].lower() == b"<?xml" or head[:4].lower() == b"<svg" or head[:9].lower() == b"<!doctype":
        try:
            root = etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False,
                                                          load_dtd=False))
        except etree.XMLSyntaxError:
            return None
        return ".svg" if isinstance(root.tag, str) and root.tag.split("}")[-1].lower() == "svg" else None
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.width * im.height > MAX_PIXELS:
                return None
            fmt = im.format
            im.verify()
    except Exception:  # noqa: BLE001 - Pillow raises many types for a broken file
        return None
    return IMAGE_TYPES.get(fmt or "")


def decode_data_url(src: str) -> bytes | None:
    m = re.match(r"^data:([^,;]*)((?:;[^,;]*)*),(.*)$", src.strip(), re.S)
    if not m:
        return None
    try:
        if ";base64" in m[2].lower():
            return base64.b64decode(re.sub(r"\s+", "", m[3]), validate=False)
        return urllib.parse.unquote_to_bytes(m[3])
    except (binascii.Error, ValueError):
        return None


@dataclass
class Pictures:
    """The pictures of one article being written into ``folder`` (``<staging>/images``): numbered in their order,
    one file per content, within the caps."""
    folder: Path
    names: dict[str, str] = field(default_factory=dict)  # sha256 -> file name
    sources: dict[str, str] = field(default_factory=dict)  # file name -> where it came from
    total: int = 0
    skipped: int = 0

    def load(self, sources: dict[str, str]) -> None:
        """The pictures an article has already (name -> where it came from): new ones get the next numbers, a
        picture that is there already is not stored twice."""
        for name, source in sources.items():
            path = self.folder / name
            try:
                data = path.read_bytes()
            except OSError:
                continue
            self.names[hashlib.sha256(data).hexdigest()] = name
            self.sources[name] = source
            self.total += len(data)

    def add(self, data: bytes, source: str) -> str:
        """Stores the picture; returns its relative address ("images/003.png"). Raises Refused."""
        if len(data) > MAX_IMAGE_BYTES:
            raise Refused("too big")
        digest = hashlib.sha256(data).hexdigest()
        if digest in self.names:
            return "images/" + self.names[digest]
        if len(self.names) >= MAX_IMAGES:
            raise Refused("too many pictures")
        if self.total + len(data) > MAX_IMAGES_TOTAL:
            raise Refused("the pictures of the article are too big together")
        ext = sniff(data)
        if ext is None:
            raise Refused("not a picture")
        number = len(self.names) + 1
        while any(n.startswith(f"{number:03d}.") for n in self.sources):
            number += 1
        name = f"{number:03d}{ext}"
        self.folder.mkdir(parents=True, exist_ok=True)
        from .atomic import write_bytes

        write_bytes(self.folder / name, data)
        self.names[digest] = name
        self.sources[name] = source[:2048]
        self.total += len(data)
        return "images/" + name


Resolver = Callable[[str], bytes | None]


def localize(fragment: str, pictures: Pictures | None, resolve: Resolver | None, *,
             stored: bool = False) -> tuple[str, int]:
    """Every picture of ``fragment`` stored through ``pictures``: ``resolve(src)`` gives its bytes (None: cannot be
    had without a request the caller does not make; may raise). A stored picture points at "images/NNN.ext"; one
    that is not stored keeps its web address (shown as a link) or goes (a ``data:`` / local address that did not
    work). ``stored``: the text is an article's own, its "images/..." are the pictures it has already; in a page or a
    dropped note such an address is a picture like any other. Returns (the fragment, pictures left as remote
    addresses)."""
    root = lhtml.fragment_fromstring(fragment or "<div></div>", create_parent="div")
    remote = 0
    for img in list(root.iter("img")):
        src = (img.get("src") or "").strip()
        if stored and LOCAL_IMAGE.match(src):
            continue
        name = None
        if pictures is not None and src:
            try:
                data = decode_data_url(src) if src.lower().startswith("data:") else (resolve(src) if resolve else None)
                if data is not None:
                    name = pictures.add(data, "data:" if src.lower().startswith("data:") else src)
            except Refused as exc:
                if not is_web(src):  # a web picture stays a link (counted below); anything else is left out
                    pictures.skipped += 1
                log.info("Article picture %s not stored: %s", src[:120], exc)
            except Exception as exc:  # noqa: BLE001 - a fetch refused or failed: the picture stays a link
                if not is_web(src):
                    pictures.skipped += 1
                log.warning("Article picture %s not stored: %s", src[:120], exc)
        if name:
            img.set("src", name)
        elif is_web(src):
            remote += 1
        else:
            img.drop_tree()
    return _inner(root), remote


def picture_addresses(markdown: str) -> list[str]:
    """The addresses of the pictures a Markdown text shows."""
    root = lhtml.fragment_fromstring(markdown_html(markdown) or "<div></div>", create_parent="div")
    return [src for img in root.iter("img") if (src := (img.get("src") or "").strip())]


def _inner(root) -> str:
    return (root.text or "") + "".join(lhtml.tostring(c, encoding="unicode") for c in root)


# --- safe HTML and Markdown -----------------------------------------------------------------------------------------

def _keep_attr(tag: str, attr: str, value: str) -> str | None:
    if tag == "img" and attr == "src":
        return value if LOCAL_IMAGE.match(value) or is_web(value) or value.startswith("/api/articles/") else None
    if attr in ("width", "height"):
        return value if value.isdecimal() and len(value) < 6 else None
    return value


def sanitize(fragment: str) -> str:
    """The allow-list: text structure, links (http, https, mailto, relative), pictures; nothing that runs or loads."""
    return nh3.clean(fragment or "", tags=ALLOWED_TAGS, attributes=ALLOWED_ATTRIBUTES, url_schemes=URL_SCHEMES,
                     clean_content_tags=DROP_WITH_CONTENT, strip_comments=True, link_rel="noopener noreferrer nofollow",
                     attribute_filter=_keep_attr)


# "<" that Markdown would read as a tag and "&" that it would read as an entity (with the backslashes before them)
_TAG_START = re.compile(r"(?<!\\)(\\*)<(?=[A-Za-z/!?])")
_ENTITY_START = re.compile(r"(?<!\\)(\\*)&(?=#?\w+;)")


class _Converter(MarkdownConverter):
    """markdownify, with the text of the page kept text: a "<script>" or "Vec<T>" somebody writes about is no tag when
    the Markdown is read again (``sanitize`` would drop it, a script with everything after it), a fence is longer than
    any inside the code, a "|" in a table cell starts no new cell."""

    def escape(self, text, parent_tags):
        text = super().escape(text, parent_tags)
        text = _TAG_START.sub(r"\1\1\\<", text)
        return _ENTITY_START.sub(r"\1\1\\&", text)

    def convert_img(self, el, text, parent_tags):
        for name in ("alt", "title"):
            if el.get(name):
                el[name] = self.escape(" ".join(el[name].split()), parent_tags)
        return super().convert_img(el, text, parent_tags)

    def convert_pre(self, el, text, parent_tags):
        block = super().convert_pre(el, text, parent_tags)
        if "```" not in (text or ""):
            return block
        fence = "`" * (max(len(run) for run in re.findall(r"`{3,}", text)) + 1)
        before, _, rest = block.partition("```")
        code, _, after = rest.rpartition("```")
        return before + fence + code + fence + after

    def convert_td(self, el, text, parent_tags):
        return super().convert_td(el, re.sub(r"(?<!\\)\|", r"\\|", text), parent_tags)

    convert_th = convert_td


def to_markdown(fragment: str) -> str:
    md = _Converter(heading_style="ATX", bullets="-", strip=["span", "div", "section", "article", "aside"],
                    escape_misc=False, sup_symbol="<sup>", sub_symbol="<sub>").convert(fragment)
    md = re.sub(r"\n{3,}", "\n\n", md).strip()
    return md + "\n" if md else ""


def front_matter(fields: dict) -> str:
    import yaml

    clean = {k: v for k, v in fields.items() if v not in (None, "", [])}
    return "---\n" + yaml.safe_dump(clean, allow_unicode=True, sort_keys=False, width=1000) + "---\n\n"


def split_front_matter(text: str) -> tuple[dict, str]:
    """(the YAML front matter as a dict, the Markdown after it); ({}, text) without one or with one that does not read
    as a mapping."""
    import yaml

    if not text.startswith("---"):
        return {}, text
    m = re.match(r"^---[ \t]*\r?\n(.*?)\r?\n(?:---|\.\.\.)[ \t]*(?:\r?\n|$)", text, re.S)
    if not m:
        return {}, text

    class Loader(yaml.SafeLoader):
        def flatten_mapping(self, node):
            """No "<<" key (it takes over the fields of other mappings): nested, a few lines fill the memory. A header
            with one is read as text."""

    try:
        data = yaml.load(m[1], Loader)  # noqa: S506 - a SafeLoader
    except yaml.YAMLError:
        return {}, text
    if not isinstance(data, dict):
        return {}, text
    return {str(k).lower(): v for k, v in data.items()}, text[m.end():]


def _md():
    from markdown_it import MarkdownIt

    return MarkdownIt("commonmark", {"html": True, "linkify": False, "typographer": False}).enable(
        ["table", "strikethrough"])


def markdown_html(markdown: str) -> str:
    """Markdown to HTML (raw HTML in the Markdown is let through here: ``sanitize`` decides what stays)."""
    return _md().render(markdown or "")


_HEADING = re.compile(r"(#{1,6})\s+(\S.*)")


def heading(line: str) -> tuple[int, str] | None:
    """(level, plain text) of a Markdown heading line: no emphasis marks, link addresses or escapes."""
    m = _HEADING.match(line)
    text = m[2].rstrip().rstrip("#").rstrip() if m else ""
    return (len(m[1]), " ".join(text_of(sanitize(_md().renderInline(text))).split())) if text else None


def first_heading(markdown: str) -> str | None:
    """The first heading of level 1 or 2 anywhere in the text."""
    return next((h[1] for line in (markdown or "").splitlines() if (h := heading(line)) and h[0] <= 2 and h[1]), None)


def page_title(title: str, heading_text: str) -> str:
    """The heading a page's text opens with instead of ``title`` when the title says no more than that heading and,
    set off by a separator, where the page is ("Foo | Example" -> "Foo"). A heading that is only a word of the title
    changes nothing."""
    set_off = any(title.startswith(heading_text + sep) or title.endswith(sep + heading_text)
                  for sep in TITLE_SEPARATORS)
    return heading_text if heading_text and set_off else title


def render(markdown: str, image_url: Callable[[str], str], *, picture_label: str = "Picture") -> str:
    """The article's Markdown as safe HTML for the reader: local pictures at ``image_url(name)``, a picture with a
    remote address as a link to it (the reader never loads anything from another site), links opening a new tab."""
    root = lhtml.fragment_fromstring(sanitize(markdown_html(markdown)) or "<div></div>", create_parent="div")
    for img in list(root.iter("img")):
        src = img.get("src") or ""
        if LOCAL_IMAGE.match(src):
            img.set("src", image_url(src[len("images/"):]))
            img.set("loading", "lazy")
        else:
            link = lhtml.Element("a", href=src) if is_web(src) else lhtml.Element("span")
            link.text = f"[{picture_label}: {img.get('alt') or site_of(src) or ''}]".replace(": ]", "]")
            link.tail = img.tail
            img.getparent().replace(img, link)
    for a in root.iter("a"):
        href = a.get("href") or ""
        if href.startswith("#"):
            continue
        a.set("target", "_blank")
        a.set("rel", "noopener noreferrer nofollow")
    return _inner(root)


def xhtml_blocks(markdown: str, picture_label: str = "Picture") -> list[tuple[str, int, str]]:
    """The article as EPUB blocks: (kind, level, content) with kind "h" (level 1..3, plain text) or "x" (one top level
    element as XHTML; local pictures as ``../images/<name>``, remote ones as links)."""
    root = lhtml.fragment_fromstring(sanitize(markdown_html(markdown)) or "<div></div>", create_parent="div")
    for img in list(root.iter("img")):
        src = img.get("src") or ""
        if LOCAL_IMAGE.match(src):
            img.set("src", "../" + src)
            img.set("alt", img.get("alt") or "")
            for a in ("width", "height", "title"):
                img.attrib.pop(a, None)
        else:
            link = lhtml.Element("a", href=src) if is_web(src) else lhtml.Element("span")
            link.text = f"[{picture_label}]"
            link.tail = img.tail
            img.getparent().replace(img, link)
    out: list[tuple[str, int, str]] = []
    if root.text and root.text.strip():
        out.append(("x", 0, f"<p>{_xml_text(root.text.strip())}</p>"))
    for el in root:
        if not isinstance(el.tag, str):
            continue
        tail = el.tail
        el.tail = None
        if el.tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            text = " ".join(el.text_content().split())
            if text:
                out.append(("h", min(3, int(el.tag[1])), text))
        else:
            for a in el.iter("a"):
                for attr in ("target", "rel"):
                    a.attrib.pop(attr, None)
            out.append(("x", 0, _xhtml(el)))
        if tail and tail.strip():
            out.append(("x", 0, f"<p>{_xml_text(tail.strip())}</p>"))
    return out


def _xml_text(text: str) -> str:
    from xml.sax.saxutils import escape

    return escape(text)


_XML_BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")


def _xhtml(el) -> str:
    """One element as XHTML (namespace-free serialization the EPUB chapter wraps); characters XML cannot hold go."""
    for node in el.iter():
        if isinstance(node.tag, str):
            if node.text:
                node.text = _XML_BAD.sub("", node.text)
            if node.tail:
                node.tail = _XML_BAD.sub("", node.tail)
            for k, v in list(node.attrib.items()):
                node.set(k, _XML_BAD.sub("", v))
    return etree.tostring(el, method="xml", encoding="unicode")
