"""Author, date, title and pictures of a saved page (services/article_html.py ``page_info`` and ``prepare``,
services/article_facts.py): the metadata in the forms sites write it, then what the page shows. Invented pages and
names, no network."""

import json
import time
from datetime import datetime

import pytest

from app.services import article_html as ah
from app.services import article_facts, articles, mhtml

URL = "https://example.com/posts/one"
LONG = ("This paragraph is long enough to be the text of the page, it has commas, several clauses, and it goes on for a "
        "while so that the readable part is found without any doubt at all, and then it goes on for a bit more.")


def page(top: str = "", *, head: str = "", before: str = "", body: str = "", after: str = "") -> str:
    return (f"<html><head><title>A tall ship</title>{head}</head><body>{before}<article><h1>A tall ship</h1>{top}"
            f"<p>First. {LONG}</p>{body}<p>{LONG}</p></article>{after}</body></html>")


def ld(*nodes, raw: str | None = None) -> str:
    return f'<script type="application/ld+json">{raw or json.dumps(nodes[0] if len(nodes) == 1 else list(nodes))}</script>'


@pytest.mark.parametrize("text, expected", [
    ("2026-03-04", (2026, 3, 4)), ("2026/03/04", (2026, 3, 4)), ("2026.3.4", (2026, 3, 4)),
    ("4 March 2026", (2026, 3, 4)), ("4th March, 2026", (2026, 3, 4)), ("March 4, 2026", (2026, 3, 4)),
    ("Mar. 4, 2026", (2026, 3, 4)), ("Wednesday, 4 Sept 2026 at 8:30", (2026, 9, 4)),
    ("4 marca 2026", (2026, 3, 4)), ("Opublikowano: 21 października 2025, 14:05", (2025, 10, 21)),
    ("4. März 2026", (2026, 3, 4)), ("4 de mayo de 2026", (2026, 5, 4)), ("4.03.2026", (2026, 3, 4)),
    ("04. 03. 2026", (2026, 3, 4)),
    ("03/04/2026", None),  # day or month first: nobody can tell
    ("31 February 2026", None), ("4 March", None), ("2026", None), ("yesterday", None), ("", None),
    ("In the spring of the year the ferry, which had sailed since 4 March 1926, was taken out of service for good", None),
])
def test_a_date_as_people_write_it(text, expected):
    got = article_facts.written_date(text)
    assert got == (datetime(*expected) if expected else None)
    assert ah.parse_date(text) == got


@pytest.mark.parametrize("head, author, day", [
    (ld({"@type": "NewsArticle", "author": {"@type": "Person", "name": "Ada Moss"}, "datePublished": "2024-02-03"}),
     "Ada Moss", "2024-02-03"),
    (ld({"@graph": [{"@type": "WebPage", "datePublished": "2020-05-05", "author": {"@id": "#site"}},
                    {"@type": ["BlogPosting"], "author": [{"@id": "#a"}, {"@id": "#b"}], "datePublished": "2021-06-07"},
                    {"@type": "Person", "@id": "#a", "name": "Ada Moss"}, {"@type": "Person", "@id": "#b", "name": "Ben Lark"},
                    {"@type": "Organization", "@id": "#site", "name": "The Site"}]}), "Ada Moss, Ben Lark", "2021-06-07"),
    (ld({"@type": "Recipe", "author": "Ola Berg", "datePublished": "2024-02-02T10:00:00Z"}), "Ola Berg", "2024-02-02"),
    (ld(raw='<!-- {"@type": "Article", "author": {"name": "Ada Moss",}, "datePublished": "2024-02-03",} -->'),
     "Ada Moss", "2024-02-03"),
    (ld(raw='{"@type": "Article", "headline": "a\nb", "author": "Ada Moss"}'), "Ada Moss", None),
    (ld(raw="{not json"), None, None),
    (ld({"@type": "Article", "author": {"@id": "#nobody"}}), None, None),
    (ld({"@type": "Product", "author": "Not Me", "datePublished": "2024-02-03"}), None, None),
    (ld({"@type": "Article", "author": "https://social.example/ada"}) + '<meta name="author" content="Ada Moss">',
     "Ada Moss", None),  # an address is no name
    ('<meta name="citation_author" content="Moss, Ada"><meta name="citation_author" content="Lark, Ben">'
     '<meta name="citation_publication_date" content="2019/11/08">', "Moss, Ada, Lark, Ben", "2019-11-08"),
])
def test_what_the_metadata_says(head, author, day):
    info = ah.page_info(page(head=head), URL)
    assert info.byline == author
    assert (info.published_at.date().isoformat() if info.published_at else None) == day


@pytest.mark.parametrize("top, author", [
    ('<p class="byline">By <a href="/ada">Ada Moss</a> · 6 min read</p>', "Ada Moss"),
    ('<p class="byline">Written by Ada Moss, 4 March 2026</p>', "Ada Moss"),
    ('<span class="byline">by Ada Moss<time>4 March 2026</time></span>', "Ada Moss"),
    ('<a rel="author" href="/ada">Ada Moss</a> <a rel="nofollow author" href="/ben">Ben Lark</a>', "Ada Moss, Ben Lark"),
    ('<span itemprop="author" itemscope><span itemprop="name">Ada Moss</span></span>', "Ada Moss"),
    ('<div class="autor">Autor: Łucja Żak</div>', "Łucja Żak"),
    ('<span class="author-name">Łucja Żak</span>', "Łucja Żak"),
    ('<p class="byline">Photographs and words from three summers in the valley, 1998-2001</p>', None),  # a sentence
    ('<p class="byline">by</p>', None),
    ('<p class="byline">Von Ada Moss, 4. März 2026</p>', "Ada Moss"), ('<p class="byline">von Moss</p>', "Moss"),
    ('<p class="byline">Par : Moss</p>', "Moss"), ('<p class="byline">Por Ada Moss · 6 min</p>', "Ada Moss"),
    ('<p class="byline">Di Liu</p>', "Di Liu"), ('<p class="byline">Par Lindqvist · 6 min read</p>', "Par Lindqvist"),
    ('<p class="byline">By Di Liu</p>', "Di Liu"), ('<p class="byline">Di Liu, Ada Moss</p>', "Di Liu, Ada Moss"),
])
def test_the_author_the_page_shows(top, author):
    assert ah.page_info(page(top), URL).byline == author


def test_the_name_of_somebody_else_is_no_author():
    comments = '<section class="comments"><div class="byline">Rude Reader</div><a rel="author" href="/x">Rude Reader</a></section>'
    side = '<aside><span class="byline">By Other Writer</span></aside>'
    assert ah.page_info(page(after=comments + side), URL).byline is None
    assert ah.page_info(page('<p class="byline">By Ada Moss</p>', before=side, after=comments), URL).byline == "Ada Moss"


@pytest.mark.parametrize("html, day", [
    (page('<time datetime="2026-03-04T08:30:00+01:00">4 March 2026</time>'), "2026-03-04"),
    (page("<time>21 marca 2025</time>"), "2025-03-21"),
    (page('<span class="entry-date">March 4, 2026</span>'), "2026-03-04"),
    (page('<div class="data">4 marca 2026</div>'), "2026-03-04"),
    (page('<meta itemprop="datePublished" content="2026-03-04">'), "2026-03-04"),
    (page(after='<div>x</div>', body='<footer><time datetime="2026-03-04">4 March</time></footer>'), "2026-03-04"),
    # the date of something else: a ticker before the article, a side column, a comment, the story itself
    (page('<time datetime="2026-03-04">4 March</time>', before='<article class="ticker"><time datetime="2001-01-01">'
          "then</time></article>"), "2026-03-04"),
    (page(after='<aside><time datetime="2001-01-01">then</time></aside>'), None),
    (page(after='<div class="comment"><time datetime="2026-03-09">9 March</time></div>'), None),
    (page(body='<p>On <time datetime="1940-05-12">12 May 1940</time> the ferry stopped.</p>'), None),
    (page(body='<div><span class="date">12 May 1940</span> the ferry stopped</div>'), None),
    (page('<time datetime="1940-05-12">12 May 1940</time>', head='<meta property="article:published_time" '
          'content="2019-05-12">'), "2019-05-12"),
])
def test_the_date_the_page_shows(html, day):
    got = ah.page_info(html, URL).published_at
    assert (got.date().isoformat() if got else None) == day


# --- pictures -------------------------------------------------------------------------------------------------------

def pictures(body: str, have=None) -> list[str]:
    from lxml import html as lhtml

    doc = lhtml.document_fromstring(ah.prepare(page(body=body), URL, have))
    return [img.get("src") for img in doc.iter("img")]


@pytest.mark.parametrize("body, expected", [
    # <source> has no end tag: a parser may put the picture inside it
    ('<picture><source srcset="/a.jpg 640w, /b.jpg 1400w"><img alt="x"></picture>', ["/b.jpg"]),
    ('<picture><source type="image/avif" srcset="/a.avif"><source type="image/webp" srcset="/a.webp"><source srcset="/a.jpg">'
     '<img></picture>', ["/a.jpg"]),
    ('<picture><source media="(max-width: 600px)" srcset="/phone.jpg"><source srcset="/wide.jpg"><img></picture>',
     ["/wide.jpg"]),
    ('<picture><source srcset="/big.jpg 1400w"><img src="/real.jpg"></picture>', ["/real.jpg"]),
    ('<picture><source srcset="/big.jpg 1400w"><img src="/photo-20x15.jpg"></picture>', ["/big.jpg"]),
    # the choices of the picture itself: the largest a tablet needs
    ('<img src="/s.jpg" srcset="/s.jpg 320w, /m.jpg 1600w, /l.jpg 4000w">', ["/m.jpg"]),
    ('<img src="/s.jpg" srcset="/s.jpg, /m.jpg 2x">', ["/m.jpg"]),
    ('<img srcset="https://cdn.example/w_900,h_400/5.jpg 900w,https://cdn.example/w_90,h_40/5.jpg 90w">',
     ["https://cdn.example/w_900,h_400/5.jpg"]),
    ('<img src="/s.jpg" srcset="/other-crop.jpg 1600w">', ["/s.jpg"]),  # not the same picture for sure
    # stand-ins until a script runs
    ('<img src="/img/spacer.gif" data-srcset="/1.jpg 600w, /2.jpg 1200w">', ["/2.jpg"]),
    ('<img src="/blank.png" data-src="/3.jpg">', ["/3.jpg"]),
    ('<img src="data:image/svg+xml,%3Csvg%20xmlns=%22http://www.w3.org/2000/svg%22%3E" data-lazy-srcset="/4.jpg 9w">',
     ["/4.jpg"]),
    # names that only look like one, as the only address
    ('<img src="/photos/loading-dock.jpg"><img src="/photos/lazy-cat.jpg">', ["/photos/loading-dock.jpg", "/photos/lazy-cat.jpg"]),
    # the picture for browsers without scripts
    ('<img class="lazy" src="data:image/gif;base64,R0lGODlhAQABAAAAACw="><noscript><img src="/real.jpg"></noscript>',
     ["/real.jpg"]),
    ('<figure><noscript><img src="/only.jpg" alt="only"></noscript></figure>', ["/only.jpg"]),
    ('<figure><span><img src="/blank.gif"></span><noscript><picture><source srcset="/a.webp"><img src="/real.jpg"></picture>'
     "</noscript></figure>", ["/real.jpg"]),
    ('<img src="/real.jpg"><noscript><img src="/same.jpg"></noscript>', ["/real.jpg", "/same.jpg"]),  # left as it is
    ('<amp-img src="/amp.jpg" width="4" height="3"></amp-img>', ["/amp.jpg"]),
])
def test_the_address_of_a_picture(body, expected):
    assert pictures(body) == [ah.urllib.parse.urljoin(URL, x) for x in expected]


def test_a_counting_pixel_is_never_taken_out_of_noscript():
    body = '<p>x<noscript><img height="1" width="1" src="https://count.example/?id=1"></noscript></p>'
    markdown = articles.from_page(page(body=body), URL, None, None)[0].markdown
    assert "count.example" not in markdown


def test_a_picture_at_hand_is_preferred():
    body = '<img src="/s.jpg" srcset="/s.jpg 320w, /m.jpg 1600w">'
    assert pictures(body, have=lambda a: a == "https://example.com/s.jpg") == ["https://example.com/s.jpg"]


@pytest.mark.parametrize("value, choices", [
    ("a.jpg", [("a.jpg", 0)]), ("a.jpg, b.jpg 2x", [("a.jpg", 0), ("b.jpg", 2000)]),
    ("a.jpg 100w,b.jpg 200w", [("a.jpg", 100), ("b.jpg", 200)]), ("a.jpg,b.jpg", [("a.jpg,b.jpg", 0)]),
    ("a,b.jpg 1.5x , ", [("a,b.jpg", 1500)]), ("a.jpg 100w 50h, b.jpg 7q", [("a.jpg", 100), ("b.jpg", 0)]),
    (" , ,", []), ("", []), ("a.jpg ((((", [("a.jpg", 0)]), ("a.jpg ..x", [("a.jpg", 0)]),
    ("a.jpg 800wide 640w", [("a.jpg", 640)]), ("a.jpg 1.2.3w", [("a.jpg", 0)]), ("a.jpg +2x", [("a.jpg", 2000)]),
])
def test_srcset_is_read_as_a_browser_reads_it(value, choices):
    assert ah._srcset(value) == choices


def test_long_addresses_and_lists_take_no_long_time():
    begun = time.monotonic()
    ah._srcset("a.jpg 1w, " * 50000)
    ah._srcset("(" * 200000)
    assert ah._srcset("a.jpg " + "1" * 60000 + ", b.jpg " + "." * 60000) == [("a.jpg", 0), ("b.jpg", 0)]
    ah._stand_in("/" + "pixel-" * 200000)
    ah._json_ld(ah._doc(ld(raw="{" + ", " * 100000)))
    assert time.monotonic() - begun < 10


# --- bytes and dropped files ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("data, charset, text", [
    ("“Zażółć”".encode("cp1250"), "windows-1250", "“Zażółć”"),
    ('<meta charset="windows-1250">„Zażółć”'.encode("cp1250"), None, '<meta charset="windows-1250">„Zażółć”'),
    ("It’s".encode("cp1252"), "iso-8859-1", "It’s"),  # as browsers read it
    ("It’s".encode("cp1252"), "US-ASCII", "It’s"),
    ("It’s".encode(), "no-such-charset", "It’s"),
    ("髙橋".encode("cp932"), "Shift_JIS", "髙橋"),
    (b"caf\xe9 \x81", "windows-1250", "café �"),  # one bad byte: the rest is still read
    (b"caf\xe9", "hex", "caf\ufffd"), (b"caf\xe9", "idna", "caf\ufffd"), (b"caf\xe9", "a\0b", "caf\ufffd"),  # no charsets of a text
    (b"\xef\xbb\xbfplain", "iso-8859-1", "plain"), ("Żuraw".encode("utf-16"), "utf-8", "Żuraw"),
])
def test_bytes_of_a_page(data, charset, text):
    assert ah.decode_html(data, charset) == text


@pytest.mark.parametrize("before", ["", "\n ", "\ufeff"])
def test_a_page_that_begins_with_an_xml_declaration(before):
    """XHTML, in the encoding its declaration names; an address asked for (``redirect_stub``) reads it as well."""
    declared = before + '<?xml version="1.0" encoding="{}"?>\n<!DOCTYPE html>\n'
    for encoding in ("utf-8", "iso-8859-2") if before != "\ufeff" else ("utf-8",):
        text = ah.decode_html((declared.format(encoding) + page(body="<p>Zażółć gęślą jaźń.</p>")).encode(encoding), None)
        new, prepared = articles.from_page(text, URL, None, None)
        assert new.title == "A tall ship" and "Zażółć gęślą jaźń." in new.markdown and "<?xml" not in prepared
    stub = declared.format("utf-8") + "<html><head><script>window.location.href = '/next';</script></head><body></body></html>"
    assert ah.redirect_stub(stub.lstrip("\ufeff"))


def test_an_mhtml_page_that_names_its_charset_only_inside():
    body = '<html><head><meta charset="windows-1250"><title>Żuraw</title></head><body>Zażółć</body></html>'.encode("cp1250")
    raw = (b"MIME-Version: 1.0\r\nContent-Type: multipart/related; boundary=\"b\"\r\n\r\n--b\r\nContent-Type: text/html\r\n"
           b"Content-Transfer-Encoding: 8bit\r\nContent-Location: https://example.com/a\r\n\r\n" + body + b"\r\n--b--\r\n")
    assert "Zażółć" in mhtml.parse(raw).html


@pytest.mark.parametrize("value, author", [
    ('"[[Ada Moss]]"', "Ada Moss"), ("[[Ada Moss]]", "Ada Moss"), ('["[[people/ada|Ada Moss]]", "Ben Lark"]', "Ada Moss, Ben Lark"),
    ("Ada [of] Moss", "Ada [of] Moss"),
])
def test_a_note_apps_link_around_the_author_goes(tmp_path, value, author):
    path = tmp_path / "note.md"
    path.write_text(f"---\nauthor: {value}\npublished: 4 marca 2026\n---\n# A tall ship\n\nText.\n", encoding="utf-8")
    new = articles.from_markdown(path, tmp_path, ah.Pictures(tmp_path / "images"))
    assert new.byline == author and new.published_at == datetime(2026, 3, 4)


TENS = "a0: &a0 [x, x, x, x, x, x, x, x, x, x]\n" + "".join(
    f"a{i}: &a{i} [{', '.join([f'*a{i - 1}'] * 10)}]\n" for i in range(1, 30))  # 10 to the power of 30 names


@pytest.mark.parametrize("header, title, author", [
    ("author: &a [Ada Moss, [Ben Lark, *a]]\n", "Ships", "Ada Moss"),  # a list in itself
    (TENS + "author: *a29\n", "Ships", "x"),
    ("author: {name: Ada Moss}\n", "Ships", None),  # no text
    ("a: &a {k: [&b [*a]]}\nauthor: [*a, Ada Moss]\n", "Ships", "Ada Moss"),
    ("a: &a {k: v}\nb:\n  <<: *a\n", "A tall ship", None),  # read as text, not as a header
])
def test_a_header_that_says_more_than_its_size_does_no_harm(tmp_path, header, title, author):
    path = tmp_path / "note.md"
    path.write_text(f"---\ntitle: Ships\n{header}---\n# A tall ship\n\nText.\n", encoding="utf-8")
    new = articles.from_markdown(path, tmp_path, ah.Pictures(tmp_path / "images"))
    assert new.title == title
    assert (new.byline or "").split(", ")[0] == (author or "") and len(new.byline or "") <= 512
