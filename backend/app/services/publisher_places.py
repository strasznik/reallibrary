"""The place of publication and a second publisher out of a book's publisher name, as library
catalogues and Anna's Archive names write it ("Munich ; New York : Prestel", "London. Constable, imprint of Little,
Brown Book Group", "Avalon Publishing; Moon Travel", "X ; Y (発売)").

``tidy(text)`` is part of ``publishers.clean_name``, the one rule every book publisher goes through (file metadata,
Anna's Archive names, the AI, the ISBN catalogues, Dump proposals, the publisher names pass). It only takes off what is
clearly a place or a second name and prefers leaving a name as it is over guessing:
- leading places with a separator: "Place : Publisher", "Place ; Place : Publisher", "Place. Publisher",
  "Place ; Place Publisher" (two or more places joined by ";"); never one place without a separator ("London Lamp
  Studios", "Cambridge University Press" stay);
- trailing places after commas: "Publisher, Place[, Region]";
- "X, imprint of Y" keeps the imprint's own name X (imprints stay apart: "Helion (Sensus)");
- two publishers joined by ";": the first, unless a role in brackets marks it as the distributor ("(発売)",
  "(distributor)", "(dystrybucja)");
- a result that would be only a place is never written: the name stays.

``review(name)`` names what stays unclear (a place only, "Princeton"; a series and cut places, "Routledge studies in
example topics, Abingdon, New"): Admin -> Tools -> Publisher names lists it with a proposal where one is obvious, and only
the user's click changes it (``publisher_names``)."""

import re
import unicodedata

# Common places of publication (EN/US/UK, DE/AT/CH, other European, JP, PL). Words that are also common publisher
# names or ordinary words ("Reading", "Bath", "Lincoln", "Phoenix", "Victoria", "Richmond") are left out on purpose.
_PLACE_NAMES = """
London|New York|New York City|Oxford|Cambridge|Princeton|Boston|Chicago|Philadelphia|Washington D.C.|Baltimore|
San Francisco|Los Angeles|San Diego|San Jose|Seattle|Portland|Berkeley|Oakland|Stanford|Palo Alto|Santa Monica|
Santa Barbara|Santa Fe|Thousand Oaks|Newbury Park|Beverly Hills|Hoboken|Upper Saddle River|Englewood Cliffs|
Indianapolis|Minneapolis|Saint Paul|St. Paul|Ann Arbor|New Haven|Ithaca|Chapel Hill|Austin|Houston|Dallas|Atlanta|
Nashville|Detroit|Cleveland|Denver|Boulder|Salt Lake City|Sebastopol|Redmond|Emeryville|Somerville|Waltham|Lanham|
Westport|Honolulu|Boca Raton|Novato|Kansas City|Hauppauge|Amherst|Evanston|Cincinnati|Pittsburgh|Charlottesville|
Bloomington|New Brunswick|Totowa|Toronto|Montreal|Vancouver|Ottawa|Sydney|Melbourne|Brisbane|Auckland|Wellington|
Edinburgh|Glasgow|Manchester|Birmingham|Abingdon|Abingdon-on-Thames|Milton Park|Basingstoke|Harlow|Chichester|
Milton Keynes|Harmondsworth|Dublin|Cardiff|Belfast|Brighton|Bristol|Leeds|Liverpool|Singapore|Hong Kong|New Delhi|
Delhi|Mumbai|Dordrecht|Amsterdam|Leiden|Rotterdam|Utrecht|The Hague|Den Haag|Brussels|Bruxelles|Antwerp|Paris|Lyon|
Geneva|Genève|Genf|Lausanne|Bern|Basel|Zürich|Vienna|Wien|Salzburg|Graz|Innsbruck|Munich|München|Muenchen|Berlin|
Hamburg|Frankfurt|Frankfurt am Main|Köln|Cologne|Stuttgart|Leipzig|Dresden|Düsseldorf|Hannover|Hanover|Bonn|Mainz|
Freiburg|Heidelberg|Nürnberg|Nuremberg|Göttingen|Tübingen|Weinheim|Darmstadt|Wiesbaden|Bielefeld|Münster|Ostfildern|
Madrid|Barcelona|Lisbon|Lisboa|Rome|Roma|Milan|Milano|Turin|Torino|Florence|Firenze|Venice|Venezia|Bologna|Naples|
Napoli|Prague|Praha|Brno|Bratislava|Budapest|Vilnius|Riga|Tallinn|Kiev|Kyiv|Lviv|Lwów|Moscow|Moskva|Moskwa|
St. Petersburg|Saint Petersburg|Stockholm|Oslo|Copenhagen|København|Helsinki|Athens|Istanbul|Tel Aviv|Jerusalem|
Beijing|Peking|Shanghai|Seoul|Taipei|Tokyo|Tōkyō|Osaka|Ōsaka|Kyoto|Kyōto|Yokohama|Nagoya|Kobe|Sapporo|Fukuoka|
東京|東京都|大阪|京都|横浜|名古屋|神戸|札幌|福岡|
Warszawa|Warsaw|Kraków|Cracow|Poznań|Wrocław|Gdańsk|Gdynia|Sopot|Łódź|Katowice|Gliwice|Lublin|Toruń|Bydgoszcz|
Szczecin|Białystok|Olsztyn|Rzeszów|Kielce|Opole|Częstochowa|Radom|Bielsko-Biała|Zielona Góra|Gorzów Wielkopolski|
Koszalin|Słupsk|Elbląg|Płock|Tarnów|Nowy Sącz|Sosnowiec|Zabrze|Bytom|Chorzów|Tychy|Rybnik|Legnica|Wałbrzych|
Jelenia Góra|Kalisz|Siedlce|Zamość|Przemyśl|Suwałki|Ząbki|Piaseczno|Pruszków|Izabelin|Kostrzyn|Czerwonak|Łomianki|
Józefów|Otwock|Legionowo|Wieliczka|Wołowiec
"""


def fold(text: str) -> str:
    """Lower case without diacritics ("Kraków" -> "krakow", "Łódź" -> "lodz")."""
    text = text.replace("ł", "l").replace("Ł", "L")
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)).casefold()


PLACES: frozenset[str] = frozenset(p.strip() for p in _PLACE_NAMES.replace("\n", "").split("|") if p.strip())
_FORMS = sorted(PLACES | {fold(p) for p in PLACES}, key=len, reverse=True)
# "New", "San", "Frankfurt am": the start of a place name cut by a length limit ("..., Abingdon, New")
CUT_PLACES: frozenset[str] = frozenset(
    fold(" ".join(words[:n])) for p in PLACES if len(words := p.split()) > 1 for n in range(1, len(words))
) - {fold(p) for p in PLACES} - {"the", "den"}  # "Crown Publishing Group, The": an article, no cut "The Hague"


def _place_pattern(form: str) -> str:
    return r"\s+".join(re.escape(w) for w in form.split())


_STATES = ("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK "
           "OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC UK US").split()
_ABBREVIATIONS = ("N.Y.", "N.J.", "D.C.", "Mass.", "Calif.", "Conn.", "Ill.", "Pa.", "Penn.", "Md.", "Va.", "Mich.",
                  "Minn.", "Wis.", "Fla.", "Ga.", "Tex.", "Colo.", "Ore.", "Wash.", "Tenn.", "Ind.", "Ont.", "Oxon.",
                  "U.K.", "U.S.A.", "U.S.")
_REGIONS = ("England", "Scotland", "Wales", "Ireland", "United Kingdom", "Great Britain", "USA", "United States",
            "Germany", "Deutschland", "Japan", "Poland", "Polska", "France", "Canada", "Australia", "Switzerland",
            "Austria", "Italy", "Spain", "Netherlands", "Belgium", "Sweden", "Norway", "Denmark", "Finland", "China",
            "Korea", "India", "Israel", "Oxon", "Oxfordshire", "Middlesex", "Surrey", "Kent", "Hampshire",
            "Massachusetts", "California", "New Jersey", "New York", "Illinois", "Texas", "Maryland", "Virginia",
            "Pennsylvania", "Connecticut", "Michigan", "Minnesota", "Ohio", "Indiana", "Colorado", "Florida",
            "Oregon", "Wisconsin", "Tennessee", "Ontario", "Quebec", "Bavaria", "Bayern")
# a region after a place ("Hoboken, NJ", "Cambridge, Mass.", "Abingdon, Oxon", "Munich, Germany"): case kept
_QUAL = (r"(?:\s*,\s*(?-i:" + "|".join(sorted((re.escape(a) for a in _ABBREVIATIONS), key=len, reverse=True))
         + r"|(?:" + "|".join(_STATES) + r"|" + "|".join(_place_pattern(r) for r in sorted(_REGIONS, key=len,
                                                                                            reverse=True))
         + r")(?![\w-])))")
_ETC = r"(?:\s*\[?(?:etc\.?|u\.\s?a\.?|et\s+al\.?|i\s+in\.?|\.\.\.|…)\]?)?"
_UNKNOWN = r"(?:s\.\s?l\.|b\.\s?m\.|n\.\s?p\.)"  # "[S.l.]", "[b.m.]", "[N.p.]": no place named
_ONE = re.compile(r"\s*(?:\[\s*)?(?:(?:" + "|".join(_place_pattern(f) for f in _FORMS) + r")(?![\w-])|" + _UNKNOWN
                  + r")(?:\s*\])?" + _QUAL + r"{0,2}" + _ETC, re.I)
_JOIN = re.compile(r"\s*(?:;|,|&|/|\band\b|\bund\b|\bet\b|\bi\b)\s*", re.I)
# words that make a place the start of a publisher's own name ("London ; Oxford University Press")
_GOES_ON = {"university", "univ.", "press", "publishing", "publishers", "publisher", "publications", "books", "verlag",
            "college", "institute", "review", "night", "studios", "studio", "school", "museum", "society", "times",
            "house", "uitgeverij", "up"}
_IMPRINT = re.compile(r"(?:,\s*|\s+|\s*\(\s*)(?:an?\s+)?(?:imprint|division|subsidiary)\s+of\b.*$", re.I)
_DISTRIBUTOR = re.compile(r"[\(\[（]\s*(?:発売|発売元|販売|販売元|distributor|distribution|distributed\s+by|dystrybucja|"
                          r"dystrybutor|wyłączny\s+dystrybutor|sprzedaż|vertrieb|auslieferung)\s*[\)\]）]"
                          r"|^\s*distributed\s+by\b", re.I)
_ROLE = re.compile(r"\s*[\(\[（]\s*(?:発売|発売元|販売|販売元|発行|発行所|発行元|distributor|distribution|distributed\s+by|"
                   r"dystrybucja|dystrybutor|wyłączny\s+dystrybutor|sprzedaż|vertrieb|auslieferung|publisher|wydawca|"
                   r"verlag)\s*[\)\]）]", re.I)
_SERIES = re.compile(r"\s+(?:advances|studies|series|library|classics|handbooks?|companions?|introductions?|"
                     r"perspectives|readers?|guides?|monographs?|textbooks?)\b", re.I)
EDGE = " ,;:-–—/|"


def _places(text: str, pos: int = 0) -> tuple[list[re.Match], list[str]]:
    """The places at ``pos`` joined by ";", ",", "&", "and", ... and the joins between them."""
    found: list[re.Match] = []
    joins: list[str] = []
    m = _ONE.match(text, pos)
    while m and m.end() > m.start():
        found.append(m)
        j = _JOIN.match(text, m.end())
        nxt = _ONE.match(text, j.end()) if j else None
        if not j or not nxt:
            break
        joins.append(j.group().strip())
        m = nxt
    return found, joins


def all_places(text: str | None) -> bool:
    """The whole text names places only ("Princeton", "London ; New York", "Hoboken, NJ")."""
    text = (text or "").strip(EDGE)
    if not text.strip("."):
        return False
    found, _ = _places(text)
    return bool(found) and not text[found[-1].end():].strip(EDGE + ".")


def _leading(text: str) -> tuple[str | None, str | None]:
    """(rest after leading places, rest after "Place, ..."): the first is taken off, the second only proposed."""
    found, joins = _places(text)
    comma = None
    for k in range(len(found), 0, -1):
        end = found[k - 1].end()
        after = text[end:]
        rest = None
        if m := re.match(r"\s*[:;]\s*(?=\S)", after):
            rest = after[m.end():]
        elif m := re.match(r"\.\s+(?=\S)", after):
            rest = after[m.end():]
        elif m := re.match(r"\s+(?=\S)", after):
            first = after[m.end():].split()[0].casefold().strip(",.")
            if (";" in joins[:k - 1] or text[:end].rstrip().endswith(".")) and first not in _GOES_ON:
                rest = after[m.end():]
        elif (m := re.match(r"\s*,\s*(?=\S)", after)) and comma is None:
            comma = after[m.end():]
        if rest is not None and re.search(r"[^\W\d_]", rest) and not all_places(rest):
            return rest, None
    return None, comma if comma and not all_places(comma) else None


def _first_publisher(text: str) -> str:
    """"A; B" -> "A"; a name with a distributor's role in brackets goes ("X ; Y (発売)" -> "X")."""
    parts = [p.strip(EDGE) for p in text.split(";")]
    parts = [p for p in parts if p]
    if len(parts) < 2:
        return text
    keep = [p for p in parts if not _DISTRIBUTOR.search(p)] or parts
    keep = [p for p in keep if not all_places(p)] or keep
    return _ROLE.sub("", keep[0]).strip(EDGE) or keep[0]


_TRAILING_YEAR = re.compile(r"[\s,]*\b(?:1[5-9]|20)\d\d\s*$")
_CAMPUS = re.compile(r"\bUniversity\s+of\s+[^,]+$", re.I)  # "University of California, Berkeley": one name


def _trailing(text: str) -> str:
    """"Publisher, Place[, Region]" -> "Publisher"; 0.90: a year after it goes too ("Bellona SA, Warszawa 2012",
    "Wiley, 2012"), and a university's campus stays ("University of California, Berkeley"; its press's place
    goes: "University of California Press, Berkeley")."""
    for m in re.finditer(r",", text):
        head = text[:m.start()].strip(EDGE)
        if not head or all_places(head):
            continue
        tail = text[m.end():]
        bare = _TRAILING_YEAR.sub("", tail)
        if all_places(bare) and _CAMPUS.search(head) and not re.search(r"(?i)\bpress\b", head):
            return text
        if all_places(bare) or (bare != tail and not bare.strip(EDGE + ".")):
            return head
    return text


def tidy(text: str) -> str:
    """The publisher's own name without places of publication and a second publisher (see the module's doc). Never
    a place alone: such a value comes back as it was."""
    if not text or not text.strip():
        return text
    text = " ".join(text.split())  # runs of spaces cost the patterns quadratic time
    out = _IMPRINT.sub("", text).strip(EDGE)
    rest, _ = _leading(out)
    if rest is not None:
        out = rest.strip(EDGE)
    out = _first_publisher(out)
    out = _trailing(out).strip(EDGE)
    if not out or all_places(out) or not re.search(r"[^\W\d_]", out):
        return text
    return out


def _proposal(part: str, known: dict[str, str] | None, key) -> str | None:
    """A publisher's name at the start of a series name ("Routledge studies in example topics" -> "Routledge")."""
    part = part.strip(EDGE)
    if m := _SERIES.search(part):
        head = part[:m.start()].strip(EDGE)
        if head and not all_places(head):
            return head
    words = part.split()
    for n in range(len(words) - 1, 0, -1):
        cand = " ".join(words[:n])
        if known and key(cand) in known and not all_places(cand):
            return known[key(cand)]
    return part if part and not all_places(part) else None


def review(name: str | None, known: dict[str, str] | None = None, key=None) -> dict | None:
    """What stays unclear in a cleaned publisher name, for the user's review: {"reason", "proposal"} or None.
    "place": only a place ("Princeton"), or a place with a comma or an unknown place before a colon ("Somewhere :
    Publisher"); "places": places between commas or a cut place after a name ("Routledge studies in example topics,
    Abingdon, New"). ``known``: {key(name): name} of the library's publishers, for the proposal."""
    from .filename_parser import series_key

    key = key or series_key
    text = (name or "").strip(EDGE)
    if not text:
        return None
    if all_places(text):
        return {"reason": "place", "proposal": None}
    _, comma = _leading(text)
    if comma:
        return {"reason": "place", "proposal": tidy(comma.strip(EDGE)) or None}
    if m := re.search(r"\s:\s|(?<=\w):\s", text):
        left, right = text[:m.start()].strip(EDGE), text[m.end():].strip(EDGE)
        if left and right and not re.search(r"\d", left):
            return {"reason": "place", "proposal": tidy(right)}
    parts = [p.strip() for p in text.split(",")]
    if len(parts) >= 2 and (any(all_places(p) for p in parts[1:]) or fold(parts[-1].strip(EDGE + ".")) in CUT_PLACES):
        return {"reason": "places", "proposal": _proposal(parts[0], known, key)}
    return None
