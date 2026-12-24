"""Saved articles: what a page or a Markdown file says is shown as it stands (a "<script>" somebody writes about, a
type "Vec<T>", code that holds a fence), and nothing of it ever runs: whatever hides in the saved HTML, the reader and
the EPUB get only the allowed elements, attributes and address schemes. Invented pages, no network."""

import re

import nh3
import pytest
from lxml import html as lhtml

from app.services import article_html as ah
from app.services import articles

URL = "https://example.com/posts/one"
LONG = ("This paragraph is long enough to be the text of the page, it has commas, several clauses, and it goes on for a "
        "while so that the readable part is found without any doubt at all.")


def page(body: str) -> str:
    return (f"<!doctype html><html lang='en'><head><title>A plain story</title></head><body><article>"
            f"<h1>A plain story</h1><p>First. {LONG}</p><p>Second. {LONG}</p>{body}<p>Last. {LONG}</p>"
            f"</article></body></html>")


def shown(markdown: str) -> tuple[str, str]:
    """The article as the reader and as the EPUB show it."""
    reader = ah.render(markdown, lambda name: f"/api/articles/1/images/{name}")
    epub = "".join(f"<h{level}>{ah._xml_text(content)}</h{level}>" if kind == "h" else content
                   for kind, level, content in ah.xhtml_blocks(markdown))
    return reader, epub


def saved(body: str) -> str:
    new, _prepared = articles.from_page(page(body), URL, None, None)
    return new.markdown


def scheme(address: str) -> str | None:
    """The scheme a browser reads in an address: control characters around it and tabs and line ends in it ignored."""
    m = re.match(r"^([a-z][a-z0-9+.-]*):", re.sub(r"[\t\r\n]", "", address.strip("".join(map(chr, range(33))))), re.I)
    return m[1].lower() if m else None


def assert_harmless(fragment: str, why) -> None:
    root = lhtml.fragment_fromstring(fragment or "<div></div>", create_parent="div")
    for el in root.iterdescendants():
        assert isinstance(el.tag, str) and el.tag in ah.ALLOWED_TAGS, (why, el.tag)
        for name, value in el.attrib.items():
            assert name in {"href", "src", "alt", "title", "width", "height", "colspan", "rowspan", "scope", "start",
                            "reversed", "datetime", "target", "rel", "loading"}, (why, name)
            if name in ("href", "src"):
                assert scheme(value) in {None, "http", "https", "mailto"}, (why, value)
    # a browser reads it the same way: an HTML5 parser finds nothing more to take away
    again = nh3.clean(fragment, tags=ah.ALLOWED_TAGS, link_rel=None, url_schemes=ah.URL_SCHEMES, attributes={
        tag: {"href", "src", "alt", "title", "width", "height", "colspan", "rowspan", "scope", "start", "reversed",
              "datetime", "target", "rel", "loading"} for tag in ah.ALLOWED_TAGS})
    assert len(re.findall(r"<[a-z]", again)) == len(re.findall(r"<[a-z]", fragment)), (why, fragment, again)


RUNS = [
    "<script>alert(1)</script>",
    "<SCRIPT SRC=//evil.example/x.js></SCRIPT>",
    "<scr<script>ipt>alert(1)</scr</script>ipt>",
    '<img src=x onerror="alert(1)">',
    "<img src='x' onerror='alert(1)' alt='\"><script>alert(1)</script>'>",
    '<p onclick="alert(1)" onmouseover=alert(1)>text</p>',
    '<details open ontoggle="alert(1)"><summary>s</summary>x</details>',
    '<a href="javascript:alert(1)">x</a>',
    '<a href=" &#106;ava&#115;cript:alert(1)">x</a>',
    '<a href="java\tscript:alert(1)">x</a>',
    '<a href="JaVaScRiPt:alert(1)">x</a>',
    '<a href="vbscript:msgbox(1)">x</a>',
    '<a href="data:text/html;base64,PHNjcmlwdD4=">x</a>',
    '<img src="javascript:alert(1)">',
    '<img src="data:image/svg+xml,<svg xmlns=\'http://www.w3.org/2000/svg\' onload=\'alert(1)\'/>">',
    '<svg onload="alert(1)"><circle/></svg>',
    '<svg><script>alert(1)</script></svg>',
    '<svg><a xlink:href="javascript:alert(1)"><text y="20">x</text></a></svg>',
    '<svg><p><style><img src=x onerror=alert(1)></style></p></svg>',
    '<svg><foreignObject><iframe srcdoc="<script>alert(1)</script>"></iframe></foreignObject></svg>',
    '<svg><animate onbegin=alert(1) attributeName=x dur=1s></svg>',
    '<math><mi xlink:href="javascript:alert(1)">x</mi></math>',
    '<math><mtext><table><mglyph><style><!--</style><img title="--&gt;&lt;img src=1 onerror=alert(1)&gt;"></table>'
    "</mtext></math>",
    '<math><annotation-xml encoding="text/html"><script>alert(1)</script></annotation-xml></math>',
    '<iframe src="https://evil.example"></iframe>',
    '<object data="x.swf"></object><embed src="x.swf">',
    '<form action="https://evil.example"><input name="a"><button>go</button></form>',
    "<style>body{display:none}</style>",
    '<p style="background:url(javascript:alert(1))">x</p>',
    '<base href="https://evil.example/">',
    '<meta http-equiv="refresh" content="0;url=https://evil.example">',
    '<template><script>alert(1)</script></template>',
    "<noscript><p title=\"</noscript><img src=x onerror=alert(1)>\"></noscript>",
    "<!--<img src='--><img src=x onerror=alert(1)>'>-->",
    '<a href="https://ok.example/" title="&quot; onmouseover=&quot;alert(1)">x</a>',
    "<p>&lt;script&gt;alert(1)&lt;/script&gt;</p>",  # only written about: shown, never run
    "<p>&lt;img src=x onerror=alert(1)&gt;</p>",
    "<p>\\&lt;script&gt;alert(1)&lt;/script&gt;</p>",
    "<p>&amp;lt;script&amp;gt;alert(1)</p>",
    "<p>[x](javascript:alert(1))</p>",
    "<pre>```\n&lt;/code&gt;&lt;script&gt;alert(1)&lt;/script&gt;\n```\n&lt;script&gt;alert(2)&lt;/script&gt;</pre>",
    "<table><tr><td>a|&lt;script&gt;alert(1)&lt;/script&gt;</td><td><script>alert(1)</script>b</td></tr></table>",
    # what the readable part keeps or moves on its own (article_shape.py): headings with links, notes, code, pictures
    f'<h2><a href="javascript:alert(1)">x</a></h2><p>{LONG}</p>',
    f'<h2><a href="https://ok.example/" onclick="alert(1)">x</a></h2><p>{LONG}</p>',
    f'<h2><span data-rl-heading-link="javascript:alert(1)">x</span></h2><p>{LONG}</p>',
    f'<h2 data-rl-heading-link="javascript:alert(1)">x<button onclick="alert(1)">x</button></h2><p>{LONG}</p>',
    f'<h2><button onclick="alert(1)">x</button></h2><p>{LONG}</p>',
    f'<h2><a href="data:text/html,<script>alert(1)</script>">x</a><svg onload="alert(1)"></svg></h2><p>{LONG}</p>',
    '<div class="footnotes"><script>alert(1)</script><p onclick="alert(1)">x <a href="javascript:alert(1)#x">y</a></p></div>',
    '<table><tr><td class="gutter"><pre>1</pre></td><td><pre>x<script>alert(1)</script><img src=x onerror=alert(1)></pre>'
    "</td></tr></table>",
    '<div class="code-toolbar"><pre>x<svg onload="alert(1)"></svg></pre></div>',
    '<ul onclick="alert(1)"><li><math><mi xlink:href="javascript:alert(1)">x</mi></math></li></ul>',
    '<img src="data:,"><noscript><img src="javascript:alert(1)" onerror="alert(1)" onload="alert(1)"></noscript>',
    '<figure><noscript><img src="https://ok.example/a.png" alt="&quot;><script>alert(1)</script>" onerror="alert(1)">'
    "</noscript></figure>",
    '<picture><source srcset="javascript:alert(1) 900w"><img onerror="alert(1)"></picture>',
    '<amp-img src="javascript:alert(1)" onerror="alert(1)" on="tap:x"></amp-img>',
    '<amp-img src="https://ok.example/a.png" onload="alert(1)"><noscript><img src=x onerror=alert(1)></noscript></amp-img>',
]


@pytest.mark.parametrize("bad", RUNS)
def test_nothing_of_a_saved_page_runs(bad):
    markdown = saved(bad)
    reader, epub = shown(markdown)
    for out in (reader, epub):
        assert_harmless(out, bad)
        assert "Last." in out, (bad, out)  # and nothing after it is lost


@pytest.mark.parametrize("bad", RUNS + [
    "[x](javascript:alert(1))", "[x](<java\nscript:alert(1)>)", "<javascript:alert(1)>", "![x](javascript:alert(1))",
    "[x]: javascript:alert(1)\n\n[x]", "![a](images/../../../etc/passwd)", "![\"onerror=\"alert(1)](images/001.png)",
])
def test_nothing_of_a_dropped_markdown_file_runs(bad, tmp_path):
    note = tmp_path / "note.md"
    note.write_text(f"# A note\n\nFirst words.\n\n{bad}\n", encoding="utf-8")
    new = articles.from_markdown(note, tmp_path, ah.Pictures(tmp_path / "images"))
    # the stored text, and the same text as a file somebody edited by hand
    for markdown in (new.markdown, note.read_text(encoding="utf-8")):
        for out in shown(markdown):
            assert_harmless(out, bad)


@pytest.mark.parametrize("html, text", [
    ("The &lt;script&gt; tag loads code, &lt;style&gt; paints it.", "The <script> tag loads code, <style> paints it."),
    ("Compare Vec&lt;T&gt; with Map&lt;K, V&gt;.", "Compare Vec<T> with Map<K, V>."),
    ("Write &lt;!-- a comment --&gt; or &lt;/div&gt; there.", "Write <!-- a comment --> or </div> there."),
    ("&lt;script&gt; opens the line", "<script> opens the line"),
    ("The folder C:\\&lt;name&gt; is yours", "The folder C:\\<name> is yours"),
    ("AT&amp;T writes &amp;copy; and &amp;lt;tag&amp;gt; and &amp;#169;", "AT&T writes &copy; and &lt;tag&gt; and &#169;"),
    ("a &lt; b, 3&lt;5, x &amp; y, AT&amp;T, I &lt;3 maps", "a < b, 3<5, x & y, AT&T, I <3 maps"),
])
def test_what_a_page_writes_about_code_stays_text(html, text):
    markdown = saved(f"<p>{html}</p>")
    for out in shown(markdown):
        root = lhtml.fragment_fromstring(out, create_parent="div")
        assert text in " ".join(root.text_content().split()), (markdown, out)
        assert "Last." in root.text_content()


def test_a_tag_in_a_heading_link_picture_and_cell_stays_text():
    markdown = ah.to_markdown(ah.sanitize(
        "<h2>The &lt;b&gt; element</h2><p><a href='/x'>About &lt;script&gt;</a></p>"
        "<table><tr><th>Tag</th><th>a|b</th></tr><tr><td>&lt;style&gt;</td><td>x|y <code>c|d</code></td></tr>"
        "</table><p><img src='https://cdn.example.org/p.png' alt='one\n&lt;script&gt; two'></p><p>Last.</p>"))
    for out in shown(markdown):
        root = lhtml.fragment_fromstring(out, create_parent="div")
        assert [h.text_content() for h in root.iter("h2")] == ["The <b> element"]
        assert "About <script>" in [a.text_content() for a in root.iter("a")]
        cells = [[c.text_content().strip() for c in tr] for tr in root.iter("tr")]
        assert cells == [["Tag", "a|b"], ["<style>", "x|y c|d"]]
        assert "Last." in root.text_content()


def test_code_that_holds_a_fence_stays_one_block():
    code = "Write a block:\n```python\nprint(1)\n```\nand ````four````.\n&lt;script&gt;x&lt;/script&gt;"
    markdown = saved(f"<pre><code>{code}</code></pre>")
    for out in shown(markdown):
        root = lhtml.fragment_fromstring(out, create_parent="div")
        blocks = [p.text_content().strip() for p in root.iter("pre")]
        assert blocks == [code.replace("&lt;", "<").replace("&gt;", ">")]
        assert "Last." in root.text_content()


def test_markdown_stays_readable():
    """Only what would be read as a tag or an entity is escaped."""
    assert ah.to_markdown("<p>1 &lt; 2 &amp; 3, AT&amp;T, <b>bold</b> C&amp;A</p>") == "1 < 2 & 3, AT&T, **bold** C&A\n"
    assert ah.to_markdown("<p>Vec&lt;T&gt; &amp;amp;</p>") == "Vec\\<T> \\&amp;\n"
