"""The readable part of a saved page (services/article_shape.py): headings, short tables, code and notes stay, cookie
banners, share bars and newsletter boxes go, and pages that use those words honestly lose nothing. Invented pages, no
network."""

import time

import pytest
from lxml import html as lhtml

from app.services import article_html as ah
from app.services import article_shape, articles

URL = "https://example.com/posts/one"
LONG = ("This paragraph is long enough to be the text of the page, it has commas, several clauses, and it goes on for a "
        "while so that the readable part is found without any doubt at all.")
TITLE = "Notes on a tall ship"


@pytest.fixture(autouse=True)
def _never_given_up(caplog):
    """An error in the readable part is caught and the whole page kept: here it is a failure."""
    with caplog.at_level("INFO", logger=ah.log.name):
        yield
    assert "gave up" not in caplog.text


def page(body: str, *, before: str = "", after: str = "", wrap: str = "article") -> str:
    return (f"<!doctype html><html lang='en'><head><title>{TITLE}</title></head><body>{before}<{wrap}><h1>{TITLE}</h1>"
            f"<p>First. {LONG}</p><p>Second. {LONG}</p>{body}<p>Last. {LONG}</p></{wrap}>{after}</body></html>")


def saved(html: str, url: str = URL) -> str:
    return articles.from_page(html, url, None, None)[0].markdown


@pytest.mark.parametrize("heading, expected", [
    ('<h2 id="i"><a href="#i">Installing</a></h2>', "## Installing\n"),
    ('<h2 id="i"><a href="/posts/one#i">Installing</a></h2>', "## Installing\n"),
    ('<h2>Installing <a class="headerlink" href="#i">¶</a></h2>', "## Installing\n"),
    ('<h2><a class="header-anchor" href="#i"><span>Installing</span></a></h2>', "## Installing\n"),
    ('<h2><a aria-hidden="true" href="#i">link</a>Installing</h2>', "## Installing\n"),
    ('<h2>Installing<button>Copy link</button></h2>', "## Installing\n"),
    ('<h2><button aria-expanded="false">Installing</button></h2>', "## Installing\n"),
    ('<h2>Installing<span class="mw-editsection">[<a href="/w/edit">edit</a>]</span></h2>', "## Installing\n"),
    ('<div class="mw-heading"><h2>Installing</h2><span class="mw-editsection">[edit]</span></div>', "## Installing\n"),
    ("<h3>Learning C#</h3>", "### Learning C#\n"),
    # a list of things with a text about each: the link stays too
    ('<h3><a href="https://shop.example/plane">A block plane</a></h3>',
     "### [A block plane](https://shop.example/plane)\n"),
])
def test_a_heading_with_links_stays(heading, expected):
    markdown = saved(page(f"{heading}<p>About it. {LONG}</p>"))
    assert expected in markdown and "[edit]" not in markdown and "Copy link" not in markdown and "¶" not in markdown


def test_a_mark_beside_the_title_is_no_part_of_it():
    html = page("").replace(f"<h1>{TITLE}</h1>", f'<h1>{TITLE}<a class="headerlink" href="#t">¶</a></h1>')
    new = articles.from_page(html.replace(f"<title>{TITLE}</title>", ""), URL, None, None)[0]
    assert new.title == TITLE and "¶" not in new.markdown


def test_the_teasers_of_a_front_page_stay_teasers():
    """Linked headings of several articles, or in a side column, are links to somewhere else."""
    teaser = '<article><h2><a href="/p{0}">Teaser {0}</a></h2><p>' + LONG + "</p></article>"
    doc = lhtml.document_fromstring(f"<body><h1>Site</h1>{teaser.format(1)}{teaser.format(2)}"
                                    f'<aside><h2><a href="/x">Side</a></h2><p>{LONG}</p></aside></body>')
    article_shape.tidy(doc, "https://example.com/")
    assert len(doc.xpath("//h2/a")) == 3 and not doc.xpath("//h2/span")


@pytest.mark.parametrize("block, kept", [
    ("<table><tr><th>Port</th><th>Depth</th></tr><tr><td>Kestrel Bay</td><td>3 m</td></tr></table>", "| Kestrel Bay | 3 m |"),
    ('<div class="code-example"><pre><code>open(port)</code></pre></div>', "open(port)"),
    ('<div class="code-toolbar"><pre>open(port)</pre><div class="toolbar"><button>Copy</button></div></div>', "open(port)"),
    ("<ul><li>flour</li><li>salt</li></ul>", "- flour\n- salt"),
    ('<section class="footnotes"><ol><li id="fn1"><p>See the second letter.</p></li></ol></section>',
     "See the second letter."),
    ('<aside class="foot-notes"><p>1. See the second letter, too.</p></aside>', "See the second letter, too."),
])
def test_short_blocks_of_the_text_stay(block, kept):
    assert kept in saved(page(block))


def test_a_note_and_the_number_that_points_at_it_stay():
    markdown = saved(page('<p>The mast broke.<sup class="footnote-ref"><a href="#fn1" id="fnref1">[1]</a></sup> '
                          + LONG + '</p>', after="").replace("</article>", '<div class="footnotes"><hr><ol><li id="fn1" '
                          'class="footnote-item"><p>In the spring of that year. <a href="#fnref1" '
                          'class="footnote-backref">↩</a></p></li></ol></div></article>'))
    assert "[1]" in markdown.replace("\\", "") and "In the spring of that year." in markdown and "↩" not in markdown


def test_a_listing_with_line_numbers_is_the_code_alone():
    markdown = saved(page('<figure class="highlight"><table><tr><td class="gutter"><pre>1\n2\n3</pre></td><td class="code">'
                          '<pre>log = open("a")\nfor line in log:\n    print(line)</pre></td></tr></table></figure>'))
    assert '```\nlog = open("a")\nfor line in log:\n    print(line)\n```' in markdown and "\n1\n2" not in markdown


def test_a_table_with_code_in_its_rows_stays_a_table():
    markdown = saved(page("<table><tr><th>Name</th><th>Example</th></tr><tr><td>open</td><td><pre>open(1)</pre></td></tr>"
                          "<tr><td>close</td><td><pre>close(1)</pre></td></tr></table>"))
    assert "| Name | Example |" in markdown and "open(1)" in markdown and "close(1)" in markdown


BANNER = ('<div id="{0}"><p>BOXTEXT We use cookies and similar tools to measure traffic, to remember your choices, and to '
          'show what fits you, with partners who may combine it with other data. Read more below, or accept all.</p>'
          "<button>Accept</button></div>")


@pytest.mark.parametrize("before", [
    BANNER.format("cookie-banner"), BANNER.format("CookieConsent"), BANNER.format("onetrust-banner-sdk"),
    BANNER.format("CybotCookiebotDialog"), BANNER.format("gdpr-popup"), BANNER.format("rodo"),
])
def test_a_cookie_banner_is_not_saved(before):
    for html in (page("", before=before), page("", after=before), page("", before=before, wrap="div")):
        markdown = saved(html)
        assert "BOXTEXT" not in markdown and "First." in markdown and "Last." in markdown


@pytest.mark.parametrize("box", [
    '<div class="share-buttons"><a href="#">BOXTEXT Share</a> <a href="#">Post</a> <button>Copy</button></div>',
    '<ul class="social-links"><li><a href="https://social.example/">BOXTEXT here</a></li></ul>',
    '<div class="newsletterSignup"><h3>BOXTEXT Our letter</h3><p>The best stories every morning.</p><form><input>'
    "<button>Sign up</button></form></div>",
    '<div class="ad-slot">BOXTEXT Advertisement</div>', '<div class="reklama"><p>BOXTEXT Reklama</p></div>',
    '<section class="related-posts"><h2>BOXTEXT Read also</h2><ul><li><a href="/a">Boats of the north</a></li>'
    '<li><a href="/b">Mills of the south</a></li></ul></section>',
    '<div id="jp-relatedposts"><h3>BOXTEXT Related</h3></div>',
    '<nav class="post-navigation"><a href="/a">BOXTEXT before</a></nav>',
    '<div class="tags">BOXTEXT <a href="/t/1">wood</a> <a href="/t/2">rope and sails</a></div>',
])
def test_a_box_among_the_paragraphs_is_not_saved(box):
    markdown = saved(page(box))
    assert "BOXTEXT" not in markdown and "Second." in markdown and "Last." in markdown


@pytest.mark.parametrize("block", [
    f'<section class="cookie-recipes"><h2>KEPT Cookies</h2><p>Mix butter and sugar. {LONG}</p></section>',
    f'<div class="share-prices"><p>KEPT A share costs twelve, and it cost ten a year ago. {LONG}</p></div>',
    '<div class="shares"><table><tr><th>Firm</th><th>Price</th></tr><tr><td>KEPT Mill</td><td>12</td></tr></table></div>',
    f'<div class="newsletter"><p>KEPT The first letter was sent by post. {LONG}</p></div>',
    f'<div class="social"><p>KEPT The village met on Sundays. {LONG}</p></div>',
])
def test_an_honest_use_of_those_words_stays(block):
    assert "KEPT" in saved(page(block))


def test_a_page_about_cookies_stays():
    html = page(f'<p>KEPT Third. {LONG}</p><a href="/x">more</a>').replace("<article>", '<article id="cookies" class="consent">')
    assert "KEPT" in saved(html) and "First." in saved(html)
    html = (f'<html><head><title>{TITLE}</title></head><body><div class="cookies"><p>KEPT First. {LONG}</p><p>{LONG}</p>'
            f'<p>{LONG} <a href="/x">more</a></p></div></body></html>')
    assert "KEPT" in saved(html)


def test_the_copy_of_the_original_keeps_the_boxes():
    """Only the text for the reader is tidied: the page stored as it was still has everything but its scripts."""
    html = page('<h2><a href="#i">Installing</a></h2>', before=BANNER.format("cookie-banner"))
    _new, prepared = articles.from_page(html, URL, None, None)
    assert "BOXTEXT" in prepared and "#i" in prepared


def test_a_page_nested_too_deep_is_refused_not_saved_empty():
    html = f"<html><body><article><h1>{TITLE}</h1>{'<div>' * 400}<p>{LONG}</p>{'</div>' * 400}</article></body></html>"
    with pytest.raises(ValueError, match="No readable text found"):
        saved(html)


def test_the_long_list_behind_a_banner_goes_too():
    partners = "".join(f"<li><input type='checkbox'>BOXTEXT Partner {i}, who measures and stores things</li>" for i in range(80))
    markdown = saved(page("", after=f'<div id="onetrust-consent-sdk"><ul>{partners}</ul><button>Save</button></div>'))
    assert "BOXTEXT" not in markdown and "Last." in markdown


@pytest.mark.parametrize("body", [
    '<div class="share"><a href="#">x</a>' * 200 + "</div>" * 200,
    "<h2>" + '<a class="headerlink" href="#x">¶</a>' * 20000 + "x</h2>",
    "<h2><a href='https://a.example/'>x</a></h2><p>" + "word " * 30 + "</p>",
    '<ul class="list"><li>one, two</li></ul>' * 5000,
    '<span class="byline autor">by</span>' * 20000,
    '<p class="' + "ad-" * 20000 + '">x</p>',
])
def test_an_odd_page_takes_no_long_time(body):
    begun = time.monotonic()
    ah.page_info(page(body), URL)
    saved(page(body))
    assert time.monotonic() - begun < 30
