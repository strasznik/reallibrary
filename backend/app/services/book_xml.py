"""The XML and XHTML inside e-books, as books hold it rather than as the standard asks.

Nearly every EPUB is written in UTF-8 and parses at once. The rest is readable too: a document in the encoding its
declaration or its ``<meta>`` names (old Polish, Russian, Chinese and Japanese books), a blank line before the XML
declaration, an HTML entity ("&nbsp;") or a bare "&" in the package. The parser's own guard against entities that blow up
stays in force: a repaired text goes through the same parser.
"""

import re
import xml.etree.ElementTree as ET
from html.entities import html5
from xml.sax.saxutils import escape

_DECLARED = re.compile(rb"""\s{0,100}<\?xml[^>]{0,200}?\bencoding\s*=\s*["']([A-Za-z0-9_.:-]{2,40})["']""")
_AMPERSAND = re.compile(r"&(#[0-9]{1,7};|#[xX][0-9A-Fa-f]{1,6};|[A-Za-z][A-Za-z0-9]{0,31};)?")
_XML_ENTITIES = {"amp;", "lt;", "gt;", "quot;", "apos;"}


def decode(data: bytes) -> str:
    """A document as text: UTF-8 when its bytes are that, whatever it says of itself; else as declared; what does not decode
    becomes U+FFFD."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        from .article_html import decode_html

        declared = _DECLARED.match(data)
        return decode_html(data, declared[1].decode("ascii") if declared else None)


def _entity(m: re.Match) -> str:
    name = m[1]
    if name is None:
        return "&amp;"
    if name[0] == "#" or name in _XML_ENTITIES:
        return m[0]
    return escape(html5.get(name, m[0]))


def parse(data: bytes) -> ET.Element:
    """The root of an XML document; ``ET.ParseError`` when it is no XML even after the repairs above."""
    try:
        return ET.fromstring(data)
    except (ET.ParseError, ValueError, LookupError):  # the last two: an encoding the parser lacks
        text = decode(data).lstrip()
        if "<!ENTITY" not in text:  # a document with names of its own means those
            text = _AMPERSAND.sub(_entity, text)
        return ET.fromstring(text)
