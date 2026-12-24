"""Reading "Collecting Example Hero (2011) #1-6 and Annual #1" out of a page's text: text in, issue ranges out.

The text comes from a PDF's text layer, a ComicVine description or, most often, from OCR of the copyright page or the
back cover, where the list is small print over a drawing. So the reader expects damage: words run together
("COLLECTINGEXAMPLE HERO"), ``#`` read as 4, 8, + or *, a range written with "=", titles in any case, lists that never say
"collecting".

``read`` weighs every list-like passage of a text and returns the best one with a score, so that a caller with several
pages keeps the best page, not the first one with a hit:

* a passage opened by a phrase such as "collecting" or "originally published in ... as" (``_OPENERS``);
* without one, neighbouring lines of titles followed by ranges. Those need more: the book's own title, a run year, or
  several ranges. Credits ("Colorist #1-3") and advertisements of other books look alike and count against a passage.

Nothing here knows which titles exist: matching a misread title to a known one is ``contents``' work. Only the names of
the book itself help (``collected_names``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from .collected_names import Own, words


@dataclass
class IssueRange:
    title: str
    start: str
    end: str | None = None
    year: int | None = None
    guessed: bool = field(default=False, compare=False)  # the list names no title: the book's own stands in

    def label(self) -> str:
        year = f" ({self.year})" if self.year else ""
        rng = f"#{self.start}" + (f"–{self.end}" if self.end and self.end != self.start else "")
        return f"{self.title}{year} {rng}".strip()


@dataclass
class Reading:
    ranges: list[IssueRange] = field(default_factory=list)
    sentence: str | None = None
    score: float = 0.0

    @property
    def rank(self) -> tuple[float, int]:
        """What makes one reading better than another: its score, then the longer list."""
        return self.score, len(self.ranges)


ACCEPT = 1.5  # a passage scored lower is no list
CERTAIN = 5.0  # an opened list with a range of the book's own title: no further page can say it better
SENTENCE = 600  # characters of the passage kept with the comic
LONGEST = 900  # characters a list may run on after its opening words
VERSION = 4  # of this reader; a higher one reads the kept page texts again (``contents_text``)
MAX_ISSUES = 300  # in one range; more is a misread number
PROSE = 6  # words of running text before the first number that a list still may have
COMMA, AND, AMPERSAND = "\u201a", "\u204a", "\uff06"  # inside a title of the book's own name (``_keep_title``)
COUNTDOWN = 40
TITLE = 110  # characters a title may take

_OPENERS = re.compile(
    r"originally\s+published\s+by\s+[A-Z][\w.,&' ]{1,40}?\s+as\b"
    r"|(?:contains?\s+)?(?:materials?\s+)?(?:originally\s+)?(?:published|serialis?z?ed|presented|printed)\s+(?:in\s+)?"
    r"(?:(?:single|digital)['’]?\s+)?(?:(?:magazine|comic(?:\s*book)?|issue)\s+for(?:m(?:at)?)?\s+)?(?:as|in)\b(?:\s+issues?\s+of)?"
    r"|\bcollect(?:s|ing|ed\s+in|ed)?\b(?:\s+(?:issues?|together)\b)?(?:\s+of\b)?"
    r"|\breprint(?:s|ing)\b"
    r"|\b(?:magazine|comic(?:\s*book)?)\s+form(?:at)?\s+(?:as|in)\b"
    r"|\b(?:collection|volume|edition|omnibus|book|hardcover|paperback)\s+(?:also\s+)?(?:includes?|presents|presenting)\b"
    r"|\bcontain(?:s|ing)\b"
    r"|\b(?:zawiera|obejmuje|zawieraj[aą]cy)\b"
    r"|\b(?:pierwotnie|oryginalnie)\s+(?:opublikowan|wydan)\w*"
    r"|\b(?:opublikowan|wydan)\w*\s+(?:pierwotnie|oryginalnie)\b", re.IGNORECASE)
# "COLLECTINGEXAMPLE HERO": the opening word and the title read as one word
_GLUED = re.compile(r"\b(collecting|collects|reprinting)[\s:.]*(?=[A-Z][A-Z'\- ]{3,})", re.IGNORECASE)
_OPENING = re.compile(r"(?<![\w@])[A-Za-z][A-Za-z@]{7,11}(?=\s+(?:The\s+)?[A-Z])")  # may be a misread "Collecting"
_REAL_WORDS = {"connecting", "correcting", "selecting", "reflecting", "deflecting", "protecting", "projecting", "inspecting",
               "expecting", "directing", "detecting", "objecting", "rejecting", "injecting", "infecting", "suspecting",
               "respecting", "dissecting", "neglecting", "contesting", "interesting", "suggesting", "requesting",
               "recollecting", "conflicting", "contracting", "collection"}
_ONES = ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen",
         "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
_TENS = ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_NUMERAL = rf"(?:{'|'.join([*_ONES, *_TENS, 'hundred', 'zero'])})\b"
_IN_WORDS = rf"{_NUMERAL}(?:(?:[\s-]+|(?<=hundred)\s+and\s+){_NUMERAL})*"  # "one hundred fifty-three"
_ISSUES_IN_WORDS = re.compile(rf"\bissues?\s+({_IN_WORDS}|\d{{1,4}}(?=\s+and\s))"
                              rf"(?:\s+(through|thru|to|and)\s+({_IN_WORDS}|\d{{1,4}}\b))?", re.IGNORECASE)
_REMARK = re.compile(r"\((?:originally\s+|first\s+)?published\b[^()]{0,140}\)", re.IGNORECASE)
_ABBREVIATION = r"(?<!\bDr)(?<!\bMr)(?<!\bMs)(?<!\bMrs)(?<!\bSt)(?<!\bvs)(?<!\bVs)(?<!\bVol)(?<!\bvol)(?<!\bNo)(?<!\b[A-Z])"
_END = re.compile(
    r"(?i:copyright|©|\(c\)\s*\d|all\s+rights|first\s+(?:printing|edition)|printed\s+in|wszelkie\s+prawa|wydanie\s+i\b|"
    r"\bisbn|published\s+by|written\s+(?:and\s+\w+\s+)?by|ze?\s+scenariusz)"
    r"|[-–—]+\s*(?:BY|by)\b|\b(?:BY|by)\s+[A-Z][\w.]*\s+[A-Z]"
    r"|" + _ABBREVIATION + r"\.\s+(?=[A-Z][a-z])")
_MAKERS = re.compile(r"[^#\d]{0,250}?[-–—,;]\s*(?:plus|and\s+(?=materials?\s))\b"
                     r"(?:\s+(?:an?|the|his|her|\w+'s)\s[^#\d(]{4,90}?\sfrom\b|\s+the\s+classic\b)?", re.IGNORECASE)
_OWNER = re.compile(r"©\s*\d{4}[^;#]{0,120}?;\s*(?:and\s+)?(?=[A-Z][^;]{1,80}?\bNos?[.,]?\s*\d)")
_PARAGRAPH = re.compile(r"\n\s*\n")
_GOES_ON = re.compile(r"(?:[,;:&]|\b(?:and|oraz|i|plus|as|in|collecting|collects)|#)\s*$", re.IGNORECASE)

_YEAR = re.compile(r"[(\[{]\s*(?:((?:19|20)\d\d)[A-D8]?|[eo0Oz]0([0-3]\d))(?:\s*[-–—]\s*(?:\d{2,4}|present)?)?(?:\s+series)?\s*[)\]}]",
                   re.IGNORECASE)
_SPLIT = re.compile(r"(,|;|\band\b|\boraz\b|\bplus\b|\s&\s|\s(?-i:i)\s)", re.IGNORECASE)
_COMMA_PAIR = re.compile(r"\b[A-Za-z]+, [A-Za-z]+\b")
_AND_PAIR = re.compile(r"\b([A-Za-z]+)[ ]+(?:and|&)[ ]+(?=([A-Za-z]+)\b)", re.IGNORECASE)
_JOINS = re.compile(r"\s*(?:and|&|(?-i:i))\s*", re.IGNORECASE)  # a word that may also stand inside a title

# "issues 1-6 of Example Hero", "#7-12 of the Some Press comic book series Example Hero Volume Three"
_NUMBERS_OF = re.compile(
    r"(?:^\s*|\b(?i:issues?)\s+|(?<=[,;])\s*(?:and\s+)?(?=#))#?\s*(\d{1,4}(?:\s*[-–—]\s*#?\d{1,4})?)\s+(?i:of)\s+(?i:the\s+)?"
    r"(?:(?:[\w'.]+\s+){0,4}?(?i:comics?(?:[\s-]*book)?|mini|limited)[\s-]*(?i:series)\s+)?"
    rf"([A-Z][\w'!&:.\- {COMMA}{AND}{AMPERSAND}]{{2,80}}?)"
    r"(?=\s*(?:[,;(\n]|\.(?:\s|$)|\b(?i:along|plus|written|by|with|originally)\b|$|"
    r"\b(?i:and)\b(?!\s+(?:the\s+)?[A-Z][^#;,.(\d]{0,40}(?:[;,.(]|$))))")  # ("Example: God and the Devil;")
# "all 16 issues of Example Hero", "the complete 7 issue run of Example Hero"
_ALL_OF = re.compile(r"\b(?i:(?:the\s+)?(?:all|complete|entire)\s+(\d{1,3})[\s-]+issues?\s+(?:(?:run|series|mini-?series)\s+)?"
                     r"of\s+(?:the\s+)?)"
                     rf"([A-Z][\w'!&:.\- {COMMA}{AND}{AMPERSAND}]{{2,80}}?)"
                     r"(?=\s*(?:[,;(\n]|\.(?:\s|$)|\b(?i:and|along|plus|written|by|with)\b|$))")

# "of Ann Writer's award-winning series[, Example Hero]": the words up to "series" say nothing of its title
_ABOUT = re.compile(r"[^,;.(]{0,90}?\b(?:mini-?|maxi-?)?series\b(?:\s*[,:]\s*((?-i:[A-Z])[^,;.(]{2,80}))?|"
                    r"(?-i:[A-Z][\w.]+ [A-Z][\w.]+(?: (?:and|&) [A-Z][\w.]+ [A-Z][\w.]+)?'s [a-z])", re.IGNORECASE)

# "the epic six-issue miniseries": all of the book's own series
_WHOLE = re.compile(rf"\s*the\s+(?:[\w'-]+\s+){{0,3}}?({_IN_WORDS}|\d{{1,2}})\s?[-\s]\s?(?:issue|part)\s+"
                    r"(?:[\w'-]+\s+){0,3}?(?:(?:mini|maxi)-?)?series\b", re.IGNORECASE)

_DASH = r"\s*[-–—~]\s*"
_MARKED = re.compile(r"(?:#|\b(?:nos?|nr|issues?|numbers?|progs?|zeszyt\w*)\b\.?)\s*#?\s*(-?\d{1,4}(?:\.\d{1,2})?)"
                     r"(?:" + _DASH + r"#?\s*(\d{1,4}))?(?![\d/])", re.IGNORECASE)
_BARE_RANGE = re.compile(r"(?<![\w.\-/])(\d{1,4})" + _DASH + r"#?\s*(\d{1,4})(?![\w-])")
_BARE_NUMBER = re.compile(r"(?<![\w.\-/'])(\d{1,5})\s*[.)]?\s*$")
_LONE = re.compile(r"\s*#?\s*(\d{1,4})\s*[.)]?\s*")
_LISTED = re.compile(r"\W*[A-Z][^\n#]{1,80}?#\s?\d")  # "Example Hero #1-6 ...": a line of a list
_TITLE_WORD = r"(?:(?:[A-Z\d+&'(]|\W)\S*|of|the|and|a|an|in|to|for|on|vs?\.?)"
_NAMED = re.compile(rf"{_TITLE_WORD}(?:\s+{_TITLE_WORD}){{0,9}}")  # nothing but a title
_TITLED = re.compile(r"(?=.*[A-Za-zÀ-ž]{3})[A-ZÀ-Ž0-9]")  # a new title between two ranges
# a line that ends in an issue ("#1-6 |", "#1-5, 8"), another title below it: a comma was meant
_LINE_ENDS = re.compile(r"(#\s?\d+(?:[-–—]#?\d+)?|\d[-–—]#?\d+|,\s*\d+)[^\w\n,;]*(?:[a-z]{1,2}\b[^\w\n,;]*)?\n\s*(?=[A-Z])")
_NO_ISSUES = re.compile(r"(?:.*\s)?(?:chapters?|parts?|pages?)$|(?:volumes?|vols?|books?|tomes?|strips?|episodes?|years?|ages?)$",
                        re.IGNORECASE)  # what "chapters 12-23" counts
_SENTENCE = re.compile(r"(?:were|was|is|are|its?|their|has|have)\b", re.IGNORECASE)
_VOLUMES = re.compile(r"\b(?:vols?\b\.?|volumes?)\s*$", re.IGNORECASE)  # "Example Hero Vols. 1-9": books, not issues
_LINE_RANGE = re.compile(r"#?\s*(?<![\w.\-/])(\d{1,4})" + _DASH + r"#?\s*(\d{1,4})(?![\w-])")

_LEAD = re.compile(
    r"^(?:by\s*:\s*|(?:and|also|plus|includ(?:es|ing)|comprising|featuring|as|in|of|from|(?-i:i)|oraz|w|jako|z|the\s+pages\s+of|issues?\s+of|"
    r"(?:also\s+)?known\s+as|this\s+(?:volume|book|collection)(?:\s+(?:are|is))?|the\s+(?:double|giant|over)[\s-]?sized(?:\s+issue)?|"
    r"(?:the\s+)?(?:complete|entire)\s+(?:(?:limited|mini|maxi)[\s-]*)?series|the\s+comic(?:[\s-]*book)?\s+series|(?:materials?|stories|selections?|portions?|"
    r"excerpts?|pages|chapters)\s+(?:originally\s+published\s+)?(?:from|of|in)|materia\w*|opublikowan\w*|wydan\w*|"
    r"pierwotnie|oryginalnie|zeszyt\w*|magazyn\w*|numer\w*|komiks\w*|collect(?:s|ing|ed)?|reprint(?:s|ing)?)\b[\s:.]*|&\s*)+",
    re.IGNORECASE)
_FORM = re.compile(r"^.*\b(?:mag\w*|comic(?:\s*book)?|issue)\b[^#\d]{0,30}?\bfor(?:m(?:at)?)?\s+(?:as|in|1n)\b\s*", re.IGNORECASE)
# "the complete Example: Falling story from Example Comics": the comics are what follows
# "an incredible romp with the Example from Example Comics", "their first work together: 1996's Example"
_TOLD = re.compile(r"^.*(?:\bfrom|\b(?:19|20)\d\d's)\s+(?=[A-Z\d])")
# "the award-winning Example", "the heart-wrenching Example"
_PRAISE = re.compile(r"^(?:.*\b(?:nominated|winning|acclaimed|selling|smash|hit)|(?:the|an?)(?:\s+[a-z][\w-]*){1,3})\s+(?=[A-Z])")
# "in two trade paperbacks! Collecting Example Hero", "a tale! Example Hero", "Example Hero #agavant and Sidekick"
_BEFORE = re.compile(r"^.*\b(?i:collecting|collects)\b[\s:.]*(?=[A-Z])|^\s*[a-z][^!#]*!\s+(?=[A-Z])|^.*#\s?[a-z]{2,}\W+(?:and\s+)?(?=[A-Z])")
_CREDITED = re.compile(r"^\W*[^()]*\((?=(?!vol)[A-Z][^()]*[a-z]{3}[^()]*$)")  # "Ann Writer (Example Hero #1-6)"
_SCRAPS = re.compile(r"^(?:[a-z]{1,4}\s+)+(?=[A-Z][A-Z0-9' :&!?.,\-]{3,}$)")  # before a title in capitals
# "the Some Press comic book Example", "the Some Press Comics series Example"
_PRESS = re.compile(r"^\s*the\s+[\w' ]{2,30}?\s+(?:comic[\s-]book(?:\s+series)?|[Cc]omics?\s+series)\s+(?=[A-Z])")
_STORY = re.compile(r"^.*\b(?:story|stories|material|tales?|chapters?)\s+(?:[a-z]+\s+){0,4}(?:from|in)\s+(?=[A-Z\d])")
_TAIL = re.compile(r"[\s,.:;\-–—]*\b(?:vol(?:ume)?\.?\s*(?:\d{1,2}|[ivx]+|one|two|three|four|five)|issues?|nos?\.?|nr\.?|"
                   r"numbers?|progs?|zeszyt\w*|the\s+comic\s+book|vols?\.?|"
                   r"(?-i:(?:(?:mini|limited)[\s-]?)?series))\s*$", re.IGNORECASE)
_FORM_OF = re.compile(r"\bform\b", re.IGNORECASE)  # "published in single magazine form in": a list of the publisher
_ISBN = re.compile(r"\bisbn\b", re.IGNORECASE)
_RECORD = re.compile(r"\b(?:Description|Summary|Contents|Series)\s?:|\bLCCN\b")
_PRICE = re.compile(r"[$£€]\s?\d")
_BESIDE = re.compile(r"^(?:(?:king[\s-]size|giant[\s-]size)\s+)?(?:annuals?|specials?)$", re.IGNORECASE)

# people and legal lines beside numbers ("Colorist #1-3"), and other books on sale
_CREDITS = re.compile(
    r"\b(?:vc'?s|letter(?:er|ers|s|ing)|colou?r(?:ist|ists|s|ing)|artists?|writers?|pencil(?:er|ers|s)|ink(?:er|ers|s)|"
    r"editors?|director|manager|vp|svp|president|covers?|variants?|relations|senior|pages?|sales|marketing|credits|layouts?|"
    r"designer|research|manufactur\w*|licens\w*)\b", re.IGNORECASE)
# a credit in place of a title ("Colorist #1-3"); inside a title the same words are its own ("Director of ...")
_PERSON = re.compile(r"^(?:vc'?s|letter(?:er|ers|s|ing)|colou?r(?:ist|ists|s|ing)|artists?|writers?|pencil(?:er|ers|s)|"
                     r"ink(?:er|ers|s)|editors?|covers?|variants?|pages?|layouts?)\b(?!\s+\w+\s*:)|"
                     r"\b(?:vp|svp|president|manager|relations|marketing|manufactur\w*|licens\w*|designer)\b", re.IGNORECASE)
_ADVERT = re.compile(r"[$£€]\s?\d|\bisbn|\bon\s+sale\b|\bcoming\s+soon\b|\balso\s+available\b|\bother\s+(?:books|titles)\b|"
                     r"\blook\s+for\b|\bavailable\s+now\b|\bmsrp\b", re.IGNORECASE)


def _one_title(before: str, after: str) -> bool:
    """ "Hero" + "Sidekick" are one title around an "and"; "Hero: Origins" + "Hero: Endings" are two."""
    a, b = (_LEAD.sub("", x.strip()).casefold().split() for x in (before, after))
    return bool(a and b) and (COMMA in before or ":" not in before and len(a) <= 5 and a[0] != b[0])


def _count(text: str) -> int:
    """"one hundred fifty-three" -> 153."""
    total = 0
    for word in re.findall(r"[a-z]+", text.lower()):
        if word == "hundred":
            total = max(total, 1) * 100
        elif word in _ONES:
            total += _ONES.index(word) + 1
        elif word in _TENS:
            total += (_TENS.index(word) + 2) * 10
    return total


def _number(text: str) -> int:
    return int(text) if text.isdecimal() else _count(text)


def _in_digits(m: re.Match) -> str:
    """"issues one through four" -> "issues #1-4", "issues forty-nine and fifty" -> "issues #49-50"."""
    first = _number(m.group(1))
    if m.group(3) is None:
        return f"issue #{first}"
    last = _number(m.group(3))
    return f"issues #{first}-{last}" if m.group(2).lower() != "and" or last == first + 1 else f"issues #{first} and #{last}"


def _one_number(m: re.Match) -> str:
    """"#1 46-153" -> "#146-153"."""
    whole, last = m.group(1) + m.group(2), m.group(3)
    return whole if len(whole) == len(last) and int(whole) < int(last) else m.group(0)


def _year(m: re.Match) -> str:
    """"(20 | 3)", "(202 1)" and "(1961!)" -> the year, when it can be one."""
    year = re.sub(r"[|Il]", "1", re.sub(r"[\s.!,]", "", m.group(1)))
    return f"({year})" if 1930 <= int(year) <= 2049 else m.group(0)


def _opening(m: re.Match) -> str:
    """"Caifecting Example Hero", "G@ollecting Example Hero": the opening word of a list, misread."""
    word = m.group(0).lower()
    if not word.endswith(("cting", "sting")) or word in _REAL_WORDS or word == "collecting":
        return m.group(0)
    return "Collecting" if SequenceMatcher(None, word, "collecting", autojunk=False).ratio() >= 0.7 else m.group(0)


def _repair(text: str) -> str:
    """The usual damage of a page reader undone, where only one reading makes sense."""
    text = _OPENING.sub(_opening, _REMARK.sub(" ", _ISSUES_IN_WORDS.sub(_in_digits, text)))
    text = re.sub(r"(?<=#\d)[°•·](?=\d)", "-", text)
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    text = re.sub(r"\b1(?=\s+(?:Am|AM)\b)", "I", text)
    text = re.sub(r"(?i)#\s?1\s+(?=(?:[\w-]+\s+){0,3}?best[\s-]?sell)", "", text)  # "the #1 bestselling series"
    text = re.sub(r"(?<=#)(\d{1,2}) (\d{1,2})(?=\s?[-–—]\s?(\d{2,3})\b)", _one_number, text)
    text = re.sub(r"\(\s?([12][\s.]?[09][\s.]{0,2}[\d|Il][\s.]{0,2}[\d|Il])[\s!.,]*\)", _year, text)
    text = re.sub(r"(?<=[a-z]{3}) s (?=[A-Z])", "'s ", text)  # "Tomorrow s Heroes"
    text = re.sub(r"(?<=\d)\s*=\s*(?=\d)", "-", text)
    text = re.sub(r"(?<=\d)\s*-\s*\"\s*(?=\d)", "-", text)
    text = re.sub(r"(?<=\d)\s?[-–—]{2,}\s?(?=#?\d)", "-", text)
    text = re.sub(r"(?<=[\s*#+])[Il|](?=\s?[-–—]\s?\d)", "1", text)  # "HERO I-6", "*|-6"
    text = re.sub(r"#\s?[Il|\]](?=[\s,;.)]|$)", "#1", text)
    text = re.sub(r"(?<=[\s)])[+*](?=\d{1,4}(?:\s|[,;.)]|$))", "#", text)  # "(2003) +56"
    # "+ 1-4", "«20-33", "£11-15", "+F1-4", ";/1-5"
    text = re.sub(r"(?:(?<=\s)|(?<=\)))(?:[+*«»°]\s?|;/|4?£\s?|\+F)(?=\d{1,4}(?:\.\d)?\s*[-–—]\s*\d)", "#", text)
    text = re.sub(r"#\s*[:.\"]\s*(?=\d)", "#", text)
    text = re.sub(r"(?<=\s)[48](?=#\d)", "", text)  # "4#600-603"
    text = re.sub(r"#\s*(?:1/2|½)(?!\d)", "#0.5", text)
    text = re.sub(r"(?i)(#\s?\d{1,4})\]?\s+(?:through|thru|to)\s+(?=#?\d{1,4}\b)", r"\1-", text)
    text = re.sub(r"(?<=\w )[\\|](?=\s*(?:,|and\b|&))", "1", text)  # "HERO SPECIAL |, "
    text = re.sub(r"(?<=\s)4-1(?=\s*(?:[,;.)]|and\b|$))", "#-1", text, flags=re.IGNORECASE)
    text = re.sub(r"\b(N[oO]),(?=\s\d)", r"\1.", text)
    text = re.sub(r"(?i)(?<=\bno\. )(\d{1,3}):(?=\d{1,3}\b)", r"\1-", text)
    text = re.sub(r"(?<=[A-Za-z)])#", " #", text)
    text = re.sub(r"(?<=[A-Za-z])(?=\((?:19|20)\d\d\))", " ", text)
    return _GLUED.sub(lambda m: m.group(1) + " ", text)


def _keep_title(text: str, own: str) -> str:
    """The commas and the "and" inside a title ("Hero: Black, White & Blood", "Hero: Rise and Fall") made ``COMMA``,
    ``AND`` and ``AMPERSAND``, so that they do not end it: those of the book's own name and of the known form."""
    inside = {m.group(0).casefold() for m in _COMMA_PAIR.finditer(own)} | {"black, white"}
    text = _COMMA_PAIR.sub(lambda m: m.group(0).replace(",", COMMA) if m.group(0).casefold() in inside else m.group(0), text)
    text = re.sub(r"(?i)\b(\w+)[,‚] white, (?:&|and) (\w+)", rf"\1{COMMA} White{COMMA} {AMPERSAND} \2", text)
    for before, after in {(m.group(1).casefold(), m.group(2).casefold()) for m in _AND_PAIR.finditer(own)}:
        text = re.sub(rf"\b({re.escape(before)}\s+)(and|&)(?=\s+{re.escape(after)}\b)",
                      lambda m: m.group(1) + (AMPERSAND if m.group(2) == "&" else AND), text, flags=re.IGNORECASE)
    return text


def _shown(text: str) -> str:
    return text.replace(COMMA, ",").replace(AND, "and").replace(AMPERSAND, "&")


def _numbered(text: str) -> re.Match | None:
    return _MARKED.search(text) or _BARE_RANGE.search(text)


def _runs_over(before: str, after: str) -> bool:
    """A list that goes on after a blank line: a comma or an "and" says so, its title has no numbers yet, or the next
    line is another title with its numbers."""
    if not before.strip() or _GOES_ON.search(before):
        return True
    if not _numbered(before) and re.match(r"\s*#?\d{1,4}\s*(?:[,;&]|and\b)", after):  # "Example\n\n36, Hero 1"
        return len(before) <= TITLE
    line, number = after.lstrip().split("\n", 1)[0], _numbered(after[:TITLE])
    if number is None or _ADVERT.search(line) or _CREDITS.search(after[: number.start()]):
        return False
    if _numbered(before):
        return _LISTED.match(line) is not None and _OPENERS.match(line) is None
    return len(before) <= TITLE and not _END.search(after[: number.start()])


def _passage(text: str, start: int) -> str:
    """The list opened before ``start``: to its end, over a paragraph break only when it plainly goes on."""
    chunk = re.sub(r"^[.:;,_](?=\s)|^\s*[a-z]{1,3}\.\s+(?=[A-Z])", "", text[start: start + LONGEST])
    at = 0
    while (gap := _PARAGRAPH.search(chunk, at)) is not None:
        if not _runs_over(chunk[: gap.start()], chunk[gap.end():]):
            chunk = chunk[: gap.start()]
            break
        at = gap.end()
    return _until_end(chunk)


def _until_end(chunk: str) -> str:
    """``chunk`` up to the words that end a list, without the makers and owners named inside it ("Hero #1-5 - by Ann
    Writer - plus Villain #3", "HERO No. 1-3. ™ & © 2014 Ann Writer; VILLAIN No. 1-3. ™ & © 2015 ...")."""
    end = _END.search(chunk)
    if end is None:
        return chunk
    more = (_MAKERS if re.search(r"\bby\b", end.group(0), re.IGNORECASE) else _OWNER).match(chunk, end.start())
    return chunk[: end.start()] + (", " + _until_end(chunk[more.end():]) if more else "")


def _plain(title: str) -> str:
    """A title in capitals as it is mostly written."""
    if title.isupper() and len(title) > 3:
        title = re.sub(r"[A-Z0-9']+", lambda m: m.group(0).capitalize(), title)
        title = re.sub(r"(?<=\s)(Of|The|And|In|A|An)\b", lambda m: m.group(1).lower(), title)
        title = re.sub(r"(?<=[:–—-]\s)(of|the|and|in|a|an)\b", lambda m: m.group(1).capitalize(), title)
        title = re.sub(r"\bX-men\b", "X-Men", title)
        title = re.sub(r"\b(?:Ii|Iii|Iv|Vi|Vii|Viii|Ix)\b", lambda m: m.group(0).upper(), title)
    return title


def _title(raw: str) -> str:
    raw = _BEFORE.sub("", _LEAD.sub("", _FORM.sub("", _CREDITED.sub("", raw))))
    raw = _PRESS.sub("", _STORY.sub("", raw))
    raw = re.sub(r"^(?:[^\w(]|_)+", "", re.sub(r"\s+", " ", raw))
    raw = _SCRAPS.sub("", _LEAD.sub("", _PRAISE.sub("", raw)))
    if told := _TOLD.match(raw):
        before = re.sub(r"from\s*$", "", told.group(0)).strip()
        if '"' in before or not _NAMED.fullmatch(before):  # ("Mice from Mars" is a title)
            raw = raw[told.end():]
    raw = re.sub(r"\s*#\s*\D{1,4}$", "", raw)  # "Example Hero # da" before "#1-4"
    raw = re.sub(r"(?<=\w)\s*\([12]\d[\w%|.! ]{1,4}\)\s*#?\s*$", "", raw)  # "(196%)": a year nobody can tell any more
    before = None
    while before != raw:
        before, raw = raw, _TAIL.sub("", re.sub(r"[#\s,.:;\-–—|_\"(]+$", "", raw))
    title = re.sub(r"^[^\w(]+", "", raw).strip()
    if title.count("(") != title.count(")"):
        title = re.sub(r"\s*\([^)]*$", "", title)
    return _shown(_plain(title))


def _span(start: str, end: str | None, marked: bool) -> tuple[str, str | None] | None:
    """The range as printed: "41-33" was "#1-33", "4475-486" "#475-486", "1139-42" "#39-42", a ``marked`` "#141-45" is
    short for 141-145 and "#893-889" is a series numbered downwards. None: no range of issues."""
    if end is None:
        return start, None
    if start.lstrip("-").isdecimal() and int(start) > int(end):
        whole = start[: -len(end)] + end if len(start) > len(end) else ""
        if marked and len(start) == len(end) and int(start) - int(end) <= COUNTDOWN:
            start, end = end, start
        elif marked and whole and int(whole) > int(start):
            end = whole
        elif start[0] in "48" and len(start) > 1 and int(start[1:]) <= int(end):
            start = str(int(start[1:]))
        elif not marked and start.startswith("11") and len(start) == len(end) + 2 and int(start[2:]) <= int(end):
            start = str(int(start[2:]))
        else:
            return start, None
    if float(end) - float(start) > MAX_ISSUES:
        return None
    return start, None if float(start) == float(end) else end


def _run_named(chunk: str, own: Own) -> str:
    """"issues 1-6 of Example Hero" turned round into "Example Hero #1-6". Words that only describe the series ("of Ann
    Writer's award-winning series") name none: the numbers are of the book's own then."""
    def turned(m: re.Match) -> str:
        title, numbers = m.group(2), m.group(1).replace("#", "")
        about = _ABOUT.match(chunk, m.start(2))
        if about and own.names and not own.knows(title):
            title = about.group(1) if about.group(1) and own.knows(about.group(1)) else ""
        title = re.sub(r"\band\b", AND, title).replace("&", AMPERSAND)  # all of it is one title
        return f" {title} #{numbers} "

    if own.names and (whole := _WHOLE.match(chunk)) and (issues := _number(whole.group(1))) > 1:
        return f" #1-{issues} " + chunk[whole.end():]
    return _ALL_OF.sub(lambda m: f" {m.group(2)} #1-{m.group(1)} ", _NUMBERS_OF.sub(turned, chunk))


def _hits(seg: str, listed: bool) -> list[tuple[int, int, str, str | None, bool]]:
    """(start, end, first number, last number, marked with "#") of every range in one part of a list."""
    marked = [(m.start(), m.end(), m.group(1), m.group(2), "#" in m.group(0)) for m in _MARKED.finditer(seg)]
    bare = [(m.start(), m.end(), m.group(1), m.group(2), False) for m in _BARE_RANGE.finditer(seg)
            if not 1900 <= int(m.group(1)) <= 2050 and not any(a < m.end() and m.start() < b for a, b, *_ in marked)]
    found = sorted([*marked, *(bare if not marked or _LISTED.match(seg) else [])])
    if found or not (m := _BARE_NUMBER.search(seg)):
        return found
    # a number without a mark: after a title in capitals ("HERO ANNUAL 1"), or any title of a list of such numbers
    before, number = seg[: m.start()], m.group(1)
    if listed and len(number) == 4 and number[0] in "48":  # a "#" read as a digit
        number = number[1:]
    if listed and (glued := re.fullmatch(r"(20[0-3]\d)([1-9])", number)):  # "Example 20221": #1 of "Example 2022"
        return [(m.start() + 4, m.end(), glued.group(2), None, False)]
    if len(number) > 3 and (not listed or len(number) > 4 or 1900 <= int(number) <= 2099) \
            or int(number) >= 60 and re.search(r"\bannual\s*$", before, re.IGNORECASE):  # "Annual 98" is of 1998
        return []
    if re.search(r"[A-Z]{2,}", before) or listed and _NAMED.fullmatch(before.strip()):
        return [(m.start(), m.end(), number, None, False)]
    return []


def _one_more(seg: str, last: IssueRange, signs: bool) -> str | None:
    """The 8 of "#1-6, 8": a part that is nothing but a later number. ``signs``: the list writes "#", so the 4 of "#363
    and 4415" was one."""
    if (m := _LONE.fullmatch(seg)) is None:
        return None
    number, after = m.group(1), float(last.end or last.start)
    if signs and "#" not in seg and number[0] in "48" and number[1:2] not in ("", "0") and float(number[1:]) > after:
        number = number[1:]
    return number if float(number) > after and not 1900 <= float(number) <= 2099 else None


def ranges_in(chunk: str, *, typed: bool = False, own: Own | None = None, listed: bool = False) -> list[IssueRange]:
    """The ranges of one passage, in its order. ``typed``: a list a person wrote, where a word such as "Cover" is part
    of a title and not a credit. ``own``: the names of the book, which mend a title and stand in for a missing one.
    ``listed``: the passage is known to be a list, so a number after a title is an issue."""
    own = own or Own()
    out: list[IssueRange] = []
    title, year, guessed = "", None, False
    chunk = _run_named(_LINE_ENDS.sub(r"\1, ", chunk).replace("\n", " "), own)
    parts = _SPLIT.split(chunk)
    carried = ""  # "Hero and" of "Hero and Sidekick #1-5": no number yet, and the word may belong to the title
    for i, (seg, after) in enumerate(zip(parts[::2], [*parts[1::2], ""], strict=True)):
        seg, carried = carried + seg, ""
        if not re.search(r"\d", _YEAR.sub(" ", seg)) and _JOINS.fullmatch(after) and _one_title(seg, parts[2 * i + 2]):
            carried = f"{seg.strip()} {after.strip()} "
            continue
        years = [(m.start(), int(m.group(1) or f"20{m.group(2)}")) for m in _YEAR.finditer(seg)]
        seg = _YEAR.sub(lambda m: " " * len(m.group(0)), seg)
        if out and title and (listed or "#" in seg) and (lone := _one_more(seg, out[-1], "#" in chunk)):
            out.append(IssueRange(title, lone, None, year, guessed))
            continue
        hits, done, first = _hits(seg, listed), 0, len(out)
        for n, (start, end, low, high, marked) in enumerate(hits):
            if not marked and high and not typed and _VOLUMES.search(seg[done:start]) \
                    and not (listed and len(own.series) > 2 and own.knows(_VOLUMES.sub("", _title(seg[done:start]))) == 1):
                title, done = "", end
                continue
            printed = _title(seg[done:start])
            head = _plain(own.spell(printed)) if not typed else printed
            letters = re.sub(r"[^A-Za-zÀ-ž0-9]", "", head)
            if out and _SENTENCE.match(printed):
                title = ""
                break
            if n and not _TITLED.match(printed):
                head = ""  # "#1-6 TM #8": still the title before
            elif head and _NO_ISSUES.match(printed) and not typed:
                title, done = "", end  # "Example Hero parts 1-5 from Example Comics #28-32"
                continue
            elif head and (len(letters) < 2 or len(head) > 90 or not typed and (_PERSON.search(head) or "#" in head)):
                title = ""  # a scrap or a person: the numbers after it are not the last title's
                break
            here = [y for at, y in years if done <= at < start] or [y for at, y in years if len(hits) == 1 or at >= end][:1]
            if head:
                beside = _BESIDE.match(head) and title and not _BESIDE.search(title)
                title, guessed = f"{title} {head}" if beside else head, guessed and beside
                year = here[0] if here else None
            elif not title:
                if not (own.series and (marked or seg[start].isalpha())) or high and float(low) > float(high):
                    break
                # "Example Hero II, issues #1-6", else the book's own series
                named = _title(parts[0]) if i == 1 and after != ";" and _NAMED.fullmatch(_title(parts[0]) or "-") else ""
                title, guessed, year = (own.spell(named), False, None) if len(named) > 2 else (own.run, True, None)
            done = end
            if low[0] == "-" and low != "-1" and high is None:  # only #-1 was ever printed: "#12-14 and #-1" or "#1-3"
                low, high = ("-1", None) if out and out[-1].title == title else ("1", low[1:])
            span = _span(low, high, marked)
            if span is not None:
                out.append(IssueRange(title, *span, year or (here[0] if here else None), guessed))
        rest = seg[done:] if hits else ""
        if _JOINS.fullmatch(after) and _TITLED.match(_title(rest)) and _NAMED.fullmatch(rest.strip()) \
                and re.match(r"\s*[A-Za-z]", parts[2 * i + 2]) and _one_title(rest, parts[2 * i + 2]):
            carried = f"{rest.strip()} {after.strip()} "  # "Hero #1 Sidekick and Friend #1"
        if len(out) > first and _BESIDE.search(title) and len(out) > 1:
            title = re.sub(r"\s+(?:(?:king|giant)[\s-]size\s+)?(?:annuals?|specials?)$", "", title, flags=re.IGNORECASE)
    seen, unique = set(), []
    for r in out:
        key = (r.title.casefold(), r.start, r.end)
        if key not in seen:
            seen.add(key)
            unique.append(r)
    return unique


def _unopened(text: str) -> tuple[str, bool] | None:
    """Neighbouring lines of titles followed by ranges, for a list that never says "collecting", and whether credits
    stand beside them (the head of one part of the book then, not the list of all of it)."""
    lines = [line.strip(" \t|_/\\") for line in text.split("\n")]
    hits = []
    for i, line in enumerate(lines):
        m = _LINE_RANGE.search(_YEAR.sub(" ", line))
        if m is None or 1900 <= int(m.group(1)) <= 2050 or _ADVERT.search(line) or _CREDITS.search(line):
            continue
        head = _YEAR.sub(" ", line)[: m.start()]
        # "Some Person (#1-3)" is a credit, "Example Hero Vols. 1-9" is the publisher's catalogue
        if re.search(r"\([^()A-Za-z]*$", head) or "#" not in m.group(0) and _VOLUMES.search(head):
            continue
        if re.search(r"\bcollect(?:s|ing|ed)\b", head, re.IGNORECASE):
            continue  # an opened list, whatever stands before the word
        capitals = re.search(r"[A-Z]{3,}", head) and not re.search(r"[a-z]{3,}", head)
        if ("#" in m.group(0) or capitals) and re.search(r"[A-Za-z]{3}", head) \
                and not re.search(r"\b(?:ages?|years?|pages?)\s*$", head, re.IGNORECASE):
            hits.append(i)
    if not hits:
        return None
    blocks: list[list[int]] = []
    for i in hits:
        if blocks and i - blocks[-1][-1] <= 2:
            blocks[-1].append(i)
        else:
            blocks.append([i])
    block = max(blocks, key=len)
    first = block[0]
    if re.match(r"(?:of|the|and|in|for|to)\b", lines[first]):  # its title began on the line before
        first = next((i for i in range(first - 1, max(-1, first - 4), -1) if lines[i]), first)
    kept = [line for line in lines[first: block[-1] + 2] if not _CREDITS.search(line)]
    around = [line for line in lines[: first] if line][-3:] + [line for line in lines[block[-1] + 1:] if line][:2]
    return " ".join(kept), any(_CREDITS.search(line) for line in around)


def _score(ranges: list[IssueRange], passage: str, own: Own, opened: bool) -> float:
    score = min(4, sum(1 for r in ranges if r.end)) + 0.5 * min(4, sum(1 for r in ranges if r.year)) + 2 * opened
    score += 2.5 * max((own.knows(r.title) for r in ranges if not r.guessed), default=0)
    numbers = [m.end() for m in (*_MARKED.finditer(passage), *_BARE_RANGE.finditer(passage))]
    if _CREDITS.search(passage[: max(numbers, default=0)]):  # (credits after the list are the next paragraph)
        score -= 1 if opened else 3
    if _ADVERT.search(passage):
        score -= 4
    if any(re.search(r"[^\w\s:&'!?.,\-–/()+]", r.title) for r in ranges):
        score -= 1
    before = passage[: min(numbers, default=0)]
    if len([w for w in re.findall(r"\b[a-z]{4,}\b", before) if w not in words(ranges[0].title)]) > PROSE:
        score -= 2  # two columns read as one, or a sentence of the story
    return score


def read(text: str | None, own: str = "") -> Reading:
    """The best list of collected issues in ``text``; without one an empty ``Reading``. ``own``: the book's own names, a
    line each and its series first; a real list usually repeats one."""
    if not text:
        return Reading()
    text, book = _keep_title(_repair(text), own), Own.of(own)
    catalogue = len(_ISBN.findall(text)) >= 3 and len(_PRICE.findall(text)) >= 2  # other books, each with its list
    best = Reading()
    # a library's record may be that of the first volume: less than what the book itself says
    passages = [(m.group(0), _passage(text, m.end()), True,
                 2 if _RECORD.search(text, max(0, m.start() - 250), m.start()) else 0) for m in _OPENERS.finditer(text)]
    if (lines := _unopened(text)) is not None:
        passages.append(("", lines[0], False, int(lines[1])))
    for opener, chunk, opened, less in passages:
        listed = opened and (_numbered(chunk) or _FORM_OF.search(opener)) is not None
        issues = "issues " if re.search(r"issues?\W*$", opener, re.IGNORECASE) else ""
        ranges = ranges_in(issues + chunk, own=book, listed=listed)
        if not ranges or not opened and not any(r.end for r in ranges):
            continue
        score = _score(ranges, chunk, book, opened) - 3 * catalogue - less
        got = Reading(ranges, _shown(re.sub(r"\s+", " ", opener + chunk).strip()[:SENTENCE]), score)
        if score >= ACCEPT and got.rank > best.rank:
            best = got
    return best
