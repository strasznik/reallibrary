"""The readable part of a saved page: readability-lxml finds it, this module puts right what that step gets wrong.

readability scores the blocks of a page and then cleans the winner by counting: a heading that is mostly a link, a
table or a list with little text, a block of code and everything whose class holds "foot" go, although documentation
sites link every heading to itself, a table of sizes is short by nature, and "footnotes" are part of the text. What
is no part of the text stays when it stands among the paragraphs: a cookie banner, a bar of share links, a newsletter
box.

* ``tidy`` changes the page before readability sees it: marks beside headings ("¶", "[edit]") go, a heading that links
  to itself keeps its text, one that links elsewhere above a text of its own keeps the link, notes get another class
  name, banners and boxes go;
* ``Page`` is readability's document with lists, tables and code kept unless they are mostly links;
* ``finish`` gives the headings their links back and turns a table that only sets line numbers beside code into the
  code.

It goes by structure and by whole words of class names and ids (``app/data/article_banner_words.json``,
``article_extra_words.json``), never by a site. A block goes only when it holds no table, code, main heading or long
paragraph, so a page about cookies or share prices keeps its text. Only what the reader shows changes: the copy of
the original page comes from ``article_html.prepare``. Safety is not decided here: whatever comes out goes through
``article_html.sanitize``."""

from __future__ import annotations

import copy
import re
import urllib.parse
from functools import lru_cache

from lxml import html as lhtml
from readability import Document

HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")
LONG = 200  # characters of a paragraph that is somebody's text, not a note in a box
OWN_TEXT = 120  # characters of the text under a linked heading that is a chapter, not a teaser
MOST = 50  # links or marks of one heading that are looked at
ONLY_A_HEADING = 40  # characters of a box that says "Share this:" and nothing else
MOSTLY_LINKS = 0.5  # the share of link text from which a list or a table is navigation
_LINK = "data-rl-heading-link"  # a heading's link while readability counts the links
_TEXT = "article-text"  # a class name readability counts as text
_MARK_CLASSES = {"mw-editsection", "headerlink", "anchorjs-link", "header-anchor", "heading-anchor"}
_NOTES = {"footnote", "footnotes", "endnote", "endnotes"}
# what may follow the word that says what a box is: "share-buttons", "newsletter-signup-form", "cookie-notice"
_BOX = frozenset("box bar button buttons link links icon icons list post posts article articles story stories signup "
                 "form block widget container wrapper inline banner slot unit section item items inner content root "
                 "notice policy law popup modal overlay dialog message info sdk host wall bottom top".split())
# boxes that are no text even without a link or a button in them, when they are short
_ALWAYS = {"ad", "ads", "advert", "advertisement", "sponsored", "newsletter", "reklama"}


@lru_cache(maxsize=2)
def _list(name: str) -> frozenset[str]:
    from .data_lists import merged

    return frozenset(merged(name))


def _size(el) -> int:
    return len(" ".join(el.text_content().split()))


def _letters(el) -> int:
    return len(re.findall(r"\w", el.text_content()))


def _link_share(el) -> float:
    return sum(_size(a) for a in el.iter("a")) / max(1, _size(el))


def _names(el) -> list[list[str]]:
    """The words of the classes and the id: "cookieBanner share-bar" -> [["cookie", "banner"], ["share", "bar"]]."""
    names = f"{el.get('class') or ''} {el.get('id') or ''}".split()
    return [[w for w in re.split(r"[^a-z0-9]+", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", n[:80]).lower()) if w]
            for n in names[:40]]


def _says(names: list[list[str]], words: frozenset[str]) -> set[str]:
    """The ``words`` that say what a box is: the last word of a name, or followed only by words for a box
    ("inline-share-buttons", not "share-prices")."""
    found = set()
    for name in names:
        for w in reversed(name):
            if w in words:
                found.add(w)
            if w not in _BOX:
                break
    return found


# --- headings -------------------------------------------------------------------------------------------------------

def _is_mark(el) -> bool:
    """A sign beside a heading that is no part of it: a link to the heading itself ("¶", "#"), "[edit]"."""
    if _MARK_CLASSES.intersection((el.get("class") or "").split()):
        return True
    return el.tag == "a" and not el.xpath(".//img") and (
        not _letters(el) or "#" in (el.get("href") or "") and el.get("aria-hidden") == "true")


def _drop_marks(heading) -> None:
    """The marks and the buttons of a heading go ("Copy link"), unless they hold the whole text of it."""
    for el in list(heading.iterdescendants("a", "span", "sup", "button"))[:MOST]:
        if el.tag == "button" or _is_mark(el):
            if _letters(el) and _letters(el) == _letters(heading):
                el.drop_tag()
            else:
                el.drop_tree()


def heading_text(heading) -> str:
    """The text of a heading without the marks beside it."""
    own = copy.deepcopy(heading)
    own.tail = None
    _drop_marks(own)
    return " ".join(own.text_content().split())


def _same_page(href: str, url: str | None) -> bool:
    if href.startswith("#") or not href:
        return True
    try:
        there, here = urllib.parse.urlsplit(href), urllib.parse.urlsplit(url or "")
    except ValueError:
        return False
    return bool(there.fragment) and (there.netloc.lower(), there.path) == (here.netloc.lower(), here.path)


class _Chapters:
    """Whether a linked heading stands over a text of its own: a list of products or of links with notes inside one
    article, not the teasers of a front page."""

    def __init__(self, doc):
        self.articles = len(list(doc.iter("article")))
        self.with_title: dict = {}

    def own_text(self, heading) -> bool:
        following = heading.getnext()
        if following is None or following.tag not in ("p", "ul", "ol", "pre", "figure", "img", "blockquote") \
                or _size(following) < OWN_TEXT or heading.tag not in ("h2", "h3", "h4"):
            return False
        article = None
        for up in heading.iterancestors():
            if up.tag in ("aside", "nav", "li", "footer"):
                return False
            if up.tag == "article" and article is None:
                article = up
        if article is None:
            return self.articles < 2
        if article not in self.with_title:
            self.with_title[article] = article.find(".//h1") is not None
        return self.with_title[article]


def _headings(doc, url: str | None) -> None:
    for el in doc.xpath(f"//*[@{_LINK}]"):  # only ours count
        del el.attrib[_LINK]
    for el in list(doc.iter("span", "sup")):
        if "mw-editsection" in (el.get("class") or "").split():  # also beside the heading, not only in it
            el.drop_tree()
    for button in doc.xpath("//summary//button"):
        button.drop_tag()
    chapters = _Chapters(doc)
    for heading in list(doc.iter(*HEADINGS)):
        _drop_marks(heading)
        links = list(heading.iter("a"))[:MOST]
        own_text = bool(links) and chapters.own_text(heading)
        for a in links:
            href = a.get("href") or ""
            if _same_page(href, url):
                a.drop_tag()
            elif own_text:
                a.tag = "span"
                a.set(_LINK, href)


# --- notes and boxes ------------------------------------------------------------------------------------------------

def _is_note(names: list[list[str]]) -> bool:
    return any(_NOTES.intersection(name) or ("foot" in name or "end" in name) and {"note", "notes"}.intersection(name)
               for name in names)


def _notes(doc) -> None:
    """Footnotes and the numbers that point at them, under names that do not say "foot"."""
    for el in list(doc.iter("div", "section", "aside", "ol", "ul", "footer", "sup", "a", "span", "li", "p")):
        if el.getparent() is None or not (el.get("class") or el.get("id")) or not _is_note(_names(el)):
            continue
        for x in list(el.iter("*")):
            if x.tag == "a" and not _letters(x) and "#" in (x.get("href") or ""):  # the arrow back to the text
                x.drop_tree()
            elif "foot" in f"{x.get('class')} {x.get('id')}".lower():
                x.attrib.pop("class", None)
                x.attrib.pop("id", None)
        if el.tag in ("aside", "footer"):
            el.tag = "div"
        if el.tag in ("div", "section", "ol", "ul"):
            el.set("class", _TEXT)


def _boxes(doc) -> None:
    """Cookie banners outside the text; share bars, newsletter boxes, "read also" lists and advertisements in it."""
    total = max(1, _size(doc))
    banner, extra = _list("article_banner_words"), _list("article_extra_words")
    for el in list(doc.iter("div", "section", "aside", "ul", "nav", "p", "dialog")):
        if el.getparent() is None or not (el.get("class") or el.get("id")):
            continue
        names = _names(el)
        cookies, extras = _says(names, banner), _says(names, extra)
        if not cookies and not extras or el.xpath("descendant::article|descendant::main|descendant::h1"):
            continue
        size = _size(el)
        acts = len(el.xpath(".//button|.//input|.//form|.//*[@role='button']")) + (el.get("role") == "dialog")
        if cookies:
            # (the list of partners and purposes behind a banner is often longer than the page)
            if (acts > 2 or size < 0.5 * total and (acts or el.find(".//a") is not None)) \
                    and not el.xpath("ancestor::article|ancestor::main"):
                el.drop_tree()
        elif size < 0.5 * total and not el.xpath(".//table|.//pre") \
                and not any(_size(p) >= LONG and _link_share(p) < 0.3 for p in el.iter("p")) \
                and (acts or _link_share(el) > 0.3 or size < LONG and extras & _ALWAYS
                     or size < ONLY_A_HEADING and el.find(".//img") is None):
            el.drop_tree()


def tidy(doc, url: str | None) -> None:
    """Prepares a parsed page for ``Page`` (changes it)."""
    _boxes(doc)
    _headings(doc, url)
    _notes(doc)


# --- the readable part ----------------------------------------------------------------------------------------------

class Page(Document):
    """readability's document. The two methods it asks before it throws a block away: which blocks stay whatever their
    counts say, and what a class name is worth."""

    def get_preserved_elements(self, node):
        kept = super().get_preserved_elements(node)
        judged: dict = {}

        def text_block(el) -> bool:
            if el not in judged:
                judged[el] = self.class_weight(el) >= 0 and _link_share(el) <= MOSTLY_LINKS
            return judged[el]

        for el in self.tags(node, "ul", "table"):
            if not text_block(el) or not _size(el) or el.xpath("ancestor::nav|.//form|.//input"):
                continue
            kept[el] = True
            for up in el.iterancestors():  # and what holds it
                if up is node or up in kept or up.tag not in ("div", "section") or not text_block(up):
                    break
                kept[up] = True
        for el in self.tags(node, "div", "section"):
            if (code := el.findall(".//pre")) and (self.class_weight(el) >= 0 or 2 * sum(map(_size, code)) >= _size(el)):
                kept[el] = True  # (a frame around code may be a "toolbar")
        for el in self.tags(node, "div", "section", "ul"):
            if el.get("class") == _TEXT:
                kept[el] = True
        return kept

    def class_weight(self, e):
        weight = super().class_weight(e)
        return max(weight, 0) if e.tag in ("table", "pre") else weight  # "highlighttable", "toolbar-code"


def finish(fragment: str) -> str:
    """The readable part as it goes on: the headings' links, code out of its line-number table."""
    if _LINK not in fragment and "<pre" not in fragment:
        return fragment
    root = lhtml.fragment_fromstring(fragment, create_parent="div")
    for el in root.xpath(f".//span[@{_LINK}]"):
        el.tag = "a"
        el.set("href", el.attrib.pop(_LINK))
    for table in list(root.iter("table")):
        code = [pre for pre in table.iter("pre") if re.search(r"[^\s\d]", pre.text_content())]
        if code and len(table.findall(".//tr")) <= 1:
            for pre in code:
                pre.tail = None
                table.addprevious(pre)
            table.drop_tree()
    return (root.text or "") + "".join(lhtml.tostring(c, encoding="unicode") for c in root)
