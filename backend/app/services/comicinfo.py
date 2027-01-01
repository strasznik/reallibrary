"""ComicInfo.xml (Anansi project schema) reader — metadata embedded in archives."""

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from .filename_parser import real_number, real_volume


@dataclass
class ComicInfo:
    series: str | None = None
    title: str | None = None
    number: str | None = None
    count: int | None = None
    volume: int | None = None
    year: int | None = None
    month: int | None = None
    summary: str | None = None
    notes: str | None = None
    publisher: str | None = None
    format: str | None = None
    manga: bool | None = None
    rtl: bool = False
    web: str | None = None
    language: str | None = None
    gtin: str | None = None  # 0.31: <GTIN> (an EAN-13; a book's is its ISBN-13)
    cv_issue_id: int | None = None
    cover_index: int | None = None
    creators: dict[str, list[str]] = field(default_factory=dict)
    tags: dict[str, list[str]] = field(default_factory=dict)


_CREATOR_FIELDS = {
    "Writer": "writer", "Penciller": "penciller", "Inker": "inker", "Colorist": "colorist",
    "Letterer": "letterer", "CoverArtist": "cover", "Editor": "editor",
}
_TAG_FIELDS = {
    "Characters": "character", "Teams": "team", "Locations": "location",
    "StoryArc": "arc", "Genre": "genre", "Tags": "tag",
}


def _split(value: str) -> list[str]:
    return [v.strip() for v in re.split(r"[,;]", value) if v.strip()]


def _int(value: str | None) -> int | None:
    try:
        return int(str(value).strip()) if value is not None else None
    except ValueError:
        return None


def parse_comicinfo(data: bytes) -> ComicInfo | None:
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return None

    def text(tag: str) -> str | None:
        el = root.find(tag)
        if el is None or el.text is None:
            return None
        return el.text.strip() or None

    info = ComicInfo(
        series=text("Series"),
        title=text("Title"),
        number=real_number(text("Number")),
        count=_int(text("Count")),
        volume=real_volume(_int(text("Volume"))),
        year=_int(text("Year")),
        month=_int(text("Month")),
        summary=text("Summary"),
        notes=text("Notes"),
        publisher=text("Publisher"),
        format=text("Format"),
        web=text("Web"),
        language=text("LanguageISO"),
        gtin=text("GTIN"),
    )
    if info.year is not None and not 1900 <= info.year <= 2100:
        info.year = None
    if info.month is not None and not 1 <= info.month <= 12:
        info.month = None  # "-1", "0" or "13": nothing a cover date can be
    manga = (text("Manga") or "").lower()
    if manga:
        info.manga = {"yes": True, "yesandrighttoleft": True, "no": False}.get(manga)  # "Unknown" says nothing
        info.rtl = manga == "yesandrighttoleft"
    for source in (info.web or "", info.notes or ""):
        if m := re.search(r"comicvine\.gamespot\.com/[^\s]*?/4000-(\d+)", source):
            info.cv_issue_id = int(m.group(1))
            break
        if m := re.search(r"\[(?:CVDB|Issue ID)\s*:?\s*(\d+)\]", source, re.I):
            info.cv_issue_id = int(m.group(1))
            break
    from .authors import one_each

    for xml_name, role in _CREATOR_FIELDS.items():
        if value := text(xml_name):
            info.creators[role] = one_each(_split(value))
    for xml_name, kind in _TAG_FIELDS.items():
        if value := text(xml_name):
            info.tags[kind] = _split(value)
    pages = root.find("Pages")
    if pages is not None:
        for page in pages.findall("Page"):
            if (page.get("Type") or "").lower() == "frontcover":
                info.cover_index = _int(page.get("Image"))
                break
    return info
