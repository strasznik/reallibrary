"""0.53: "Tag cleanup proposals" on the Tags page.

Review the tags, drop single meaningless words and keep only those that name a character, a universe, ...:
a reviewed list the user ticks, never a write on its own. ``proposals`` reads every tag once and gives each user
tag (kind "tag"; plus ComicInfo genre markers such as "CVDB12345") at most one row:

* merge into a tag of a proper spelling the library has: the same name ("iron-man" -> the character "Iron Man",
  rule ``same_name``), the series of a character or team ("amazing-spider-man" -> "Spider-Man", ``series_of``), a
  title that starts with a ComicVine character's or team's name ("avengers-electric-rain" -> "Avengers",
  ``named_after``; not when a library series has exactly that name), an
  English tag of books only into its Polish name ("crime fiction" -> "Kryminał", ``polish``; only on an install whose
  language is Polish, services/book_tags.py: there book tags are kept in Polish);
* turn into a proper tag: a slug that names a character, team, franchise or universe keeps its comics under a proper
  spelling ("transformers" -> "Transformers", "what-if" -> the series' own "What If?"; ``keep``). This is the
  judgment bucket: the rules keep what they cannot decide, the AI (job ``tag_review_ai``) may say otherwise;
* delete: tool markers (``marker``), issue/scan slugs (``numbered``), collected editions and creators' runs
  (``collection``), publishers (``publisher``), creators the library knows (``creator``), plain words
  (``generic``).

Never proposed: characters, teams, locations, concepts, arcs (ComicVine's; a ``cv_id`` too), a tag the Tags page
shows as one with such a tag already (the same ``tags.tag_key``), a user tag the user wrote with capitals (theirs).
The AI's decisions and the user's "Not these" are ``TagCleanupMark`` rows. "Apply selected" is the job
``tag_cleanup_apply`` (main lane, the user's tier): per tag under DUMP_LOCK the same calls as the Tags page's delete and merge (``tags.delete_tag``: comics, ``ignored_tags``;
``tag_merge.merge``: comics, aliases, a merge log with Undo), the sidecars after the commit, ComicInfo.xml through
``jobs.queue_comicinfo``.
"""

import json
import logging
import re
from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Comic, Library, Tag, TagCleanupMark, comic_tags, utcnow
from .tag_filter import COLLECTION, MARKER, NUMBERED, fold, is_slug, junk_reason, words

log = logging.getLogger(__name__)

MERGE, RENAME, DELETE = "merge", "rename", "delete"
ACTIONS = (MERGE, RENAME, DELETE)
# rule -> action, in the order the page lists the groups
RULES = {
    "same_name": MERGE, "series_of": MERGE, "named_after": MERGE, "polish": MERGE, "ai_merge": MERGE,
    "keep": RENAME, "ai_keep": RENAME,
    MARKER: DELETE, NUMBERED: DELETE, COLLECTION: DELETE, "publisher": DELETE, "creator": DELETE,
    "generic": DELETE, "ai_delete": DELETE,
}
JUDGMENT = ("keep", "generic", "series_of", "named_after")  # what the AI review is asked about
PROPER_KINDS = ("character", "team", "location", "concept", "genre")  # never proposed; merge targets
NEVER = ("character", "team", "location", "concept", "arc")

PUBLISHER_KEYS = {"marvel", "marvelcomics", "dc", "dccomics", "image", "imagecomics", "idw", "idwpublishing", "boom",
                  "boomstudios", "dynamite", "valiant", "darkhorse", "darkhorsecomics", "disney", "egmont", "panini",
                  "viz", "vizmedia", "kodansha", "titan", "titancomics", "vertigo", "wildstorm", "aftershock",
                  "archie", "archiecomics", "oni", "onipress", "mucha", "taurus", "hanami", "waneko", "jpf",
                  "studiojg", "nonstopcomics", "scream", "egmontpolska", "kulturagniewu", "timof"}
# words of a series name around a hero's name ("amazing-spider-man", "king-spawn", "spawn-origins")
SERIES_WORDS = {"amazing", "spectacular", "ultimate", "uncanny", "invincible", "all", "new", "superior",
                "sensational", "mighty", "astonishing", "adventures", "adventure", "origins", "origin", "king",
                "curse", "of", "the", "marvel", "legends", "tales", "savage", "web", "sorcerer", "supreme", "comics",
                "presents", "unlimited", "untold", "immortal", "incredible", "avenging", "friendly", "neighborhood",
                "max", "noir", "solo", "chronicles", "team", "up", "journey", "into", "classic", "classics", "saga",
                "returns", "reborn", "rebirth", "forever", "infinity", "megazord", "verse"}


def generic_words() -> frozenset[str]:
    """Plain words that name nothing by themselves (seen as slugs of series name parts):
    ``app/data/tag_stop_words.json`` + the install's ``extra_tag_stop_words``."""
    from .data_lists import merged_set

    return merged_set("tag_stop_words")


# characters named by a plain word: a title starting with it is rarely about them ("death-note", "blade-runner")
COMMON_NAMES = {"death", "blade", "storm", "shadow", "night", "dark", "ghost", "time", "life", "star", "stars", "sun",
                "moon", "fire", "ice", "doom", "wolf", "angel", "devil", "hope", "rage", "war", "dream", "sleep",
                "chaos", "order", "light", "power", "magic", "spirit", "hunter", "hunters", "bishop", "king", "queen",
                "wonder", "batman beyond"}
# English tags of books -> Polish, on a Polish install only (book tags are kept in the install language)
EN_PL = {
    "fantasy": "Fantasy", "dark fantasy": "Dark fantasy", "horror": "Horror", "science fiction": "Fantastyka naukowa",
    "sci fi": "Fantastyka naukowa", "mystery": "Kryminał", "crime fiction": "Kryminał", "crime": "Kryminał",
    "detective fiction": "Kryminał", "thriller": "Thriller", "psychological thriller": "Thriller psychologiczny",
    "romance": "Romans", "biography": "Biografia", "autobiography": "Autobiografia", "memoir": "Wspomnienia",
    "history": "Historia", "philosophy": "Filozofia", "philosophy of science": "Filozofia nauki",
    "psychology": "Psychologia", "self help": "Poradnik", "guide": "Poradnik", "how to": "Poradnik",
    "nonfiction": "Literatura faktu", "non fiction": "Literatura faktu",
    "popular science": "Literatura popularnonaukowa", "science": "Nauka", "physics": "Fizyka",
    "quantum physics": "Fizyka kwantowa", "mathematics": "Matematyka", "programming": "Programowanie",
    "computer science": "Informatyka", "artificial intelligence": "Sztuczna inteligencja",
    "machine learning": "Uczenie maszynowe", "technology": "Technologia", "art": "Sztuka",
    "polish art": "Sztuka polska", "painting": "Malarstwo", "photography": "Fotografia", "surrealism": "Surrealizm",
    "music": "Muzyka", "rock music": "Muzyka rockowa", "music journalism": "Dziennikarstwo muzyczne",
    "polish culture": "Kultura polska", "polish fiction": "Literatura polska", "polish literature": "Literatura polska",
    "fiction": "Proza", "short stories": "Opowiadania", "ghost stories": "Opowieści o duchach",
    "video games": "Gry wideo", "games": "Gry", "collectibles": "Kolekcjonerstwo", "reference": "Leksykon",
    "encyclopedia": "Encyklopedia", "supernatural": "Nadprzyrodzone", "travel": "Podróże", "cooking": "Kulinaria",
    "business": "Biznes", "economics": "Ekonomia", "politics": "Polityka", "religion": "Religia", "health": "Zdrowie",
    "children": "Dla dzieci", "young adult": "Młodzieżowe", "adventure": "Przygoda", "war": "Wojna",
    "poetry": "Poezja", "drama": "Dramat", "comics": "Komiks", "essays": "Eseje", "journalism": "Reportaż",
    "reportage": "Reportaż", "humor": "Humor", "satire": "Satyra", "education": "Edukacja", "medicine": "Medycyna",
    "sociology": "Socjologia", "linguistics": "Językoznawstwo", "astronomy": "Astronomia", "biology": "Biologia",
    "chemistry": "Chemia", "radio": "Radio", "film": "Film", "cinema": "Kino", "architecture": "Architektura",
    "design": "Projektowanie", "management": "Zarządzanie", "finance": "Finanse", "security": "Bezpieczeństwo",
    "networking": "Sieci komputerowe", "databases": "Bazy danych", "operating systems": "Systemy operacyjne",
}
SMALL = {"a", "an", "and", "as", "at", "by", "for", "in", "of", "on", "or", "the", "to", "vs"}


@dataclass
class TagInfo:
    name: str
    kind: str
    cv_id: int | None
    comics: int  # comics carrying it (not missing)
    books: int  # of those, in Books libraries


@dataclass
class Evidence:
    """What the library knows besides its tags (database only): series names by fold, creators, publishers."""
    series: dict[str, str]
    creators: set[str]
    surnames: set[str]
    publishers: set[str]

    @classmethod
    def empty(cls) -> "Evidence":
        return cls({}, set(), set(), set())


def title_case(name: str) -> str:
    """"usagi-yojimbo" -> "Usagi Yojimbo", "curse-of-the-spawn" -> "Curse of the Spawn"."""
    parts = [w for w in re.split(r"[-_\s]+", name.strip()) if w]
    return " ".join(w if i and w in SMALL else w[:1].upper() + w[1:] for i, w in enumerate(parts))


def _tag_key(name: str) -> str:
    from .tags import tag_key

    return tag_key(name)


def _proper_index(infos: list[TagInfo]) -> dict[str, TagInfo]:
    """fold -> the tag of a proper spelling to merge into: ComicVine's kinds first (cv_id, most comics), then genres
    and user tags written with capitals (the user's, or earlier cleanups)."""
    best: dict[str, tuple] = {}
    for t in infos:
        if t.kind == "arc":
            continue
        own = t.kind == "tag"
        if own and (is_slug(t.name) or t.name == t.name.lower()):
            continue
        score = (t.kind in ("character", "team", "location"), bool(t.cv_id), not own, t.comics)
        key = fold(t.name)
        if key and (key not in best or score > best[key][0]):
            best[key] = (score, t)
    return {k: v[1] for k, v in best.items()}


def _series_of(tokens: list[str], index: dict[str, TagInfo]) -> TagInfo | None:
    """The character or team a series slug is about: its name at the start or the end, every other word a
    SERIES_WORDS word ("amazing-spider-man", "doctor-strange-sorcerer-supreme", "curse-of-the-spawn")."""
    for size in range(len(tokens) - 1, 0, -1):
        for start in (0, len(tokens) - size):
            name = "".join(tokens[start:start + size])
            hit = index.get(name)
            if hit is None or hit.kind not in ("character", "team") or len(name) < 4 or len(words(hit.name)) < 2:
                continue  # 0.53: a one-word hero ("daredevil-comics" is another Daredevil): the AI judges
            rest = tokens[:start] + tokens[start + size:]
            if rest and all(w in SERIES_WORDS for w in rest):
                return hit
    return None


def _named_after(tokens: list[str], index: dict[str, TagInfo]) -> TagInfo | None:
    """A title that starts with a ComicVine character's or team's name ("avengers-electric-rain" -> Avengers,
    "venom-carnage" -> Venom): the longest such start, at least 4 letters, at least one word after it."""
    for size in range(len(tokens) - 1, 0, -1):
        name = "".join(tokens[:size])
        hit = index.get(name)
        if hit is not None and hit.kind in ("character", "team") and hit.cv_id and len(name) >= 4 \
                and name not in generic_words() and name not in COMMON_NAMES and len(words(hit.name)) >= 2:
            return hit  # 0.53: never a one-word name ("venom-war", "solo-leveling"): only the AI may merge those
    return None


def rule_for(t: TagInfo, index: dict[str, TagInfo], same_key: set[str], ev: Evidence) -> dict | None:
    """The proposal for one tag (see the module text), or None."""
    reason = junk_reason(t.name, t.kind)
    if t.kind == "genre":
        return {"rule": MARKER} if reason == MARKER and not t.cv_id else None
    if t.kind != "tag" or t.cv_id:
        return None
    if reason == MARKER:
        return {"rule": MARKER}
    if _tag_key(t.name) in same_key:
        return None  # the Tags page shows it as one with a character/team/genre of that name already
    key = fold(t.name)
    if not key:
        return None
    proper = index.get(key)
    if proper is not None and proper.name != t.name:
        return {"rule": "same_name", "target": proper.name}
    if reason in (NUMBERED, COLLECTION):
        return {"rule": reason}
    plain = " ".join(words(t.name))
    from .book_tags import polish

    if t.comics and t.books >= t.comics and plain in EN_PL and polish():
        target = EN_PL[plain]
        if _tag_key(target) != _tag_key(t.name):
            hit = index.get(fold(target))
            return {"rule": "polish", "target": hit.name if hit else target}
        return None
    if not is_slug(t.name):
        return None  # written with capitals or spaces: the user's own (or an English book tag without a Polish one)
    tokens = words(t.name)
    if key in PUBLISHER_KEYS or key in ev.publishers:
        return {"rule": "publisher"}
    if key in ev.creators or (len(tokens) == 1 and len(key) >= 4 and key in ev.surnames and key not in ev.series):
        return {"rule": "creator"}
    hit = _series_of(tokens, index)
    if hit is not None:
        return {"rule": "series_of", "target": hit.name}
    if len(tokens) == 1 and key in generic_words():
        return {"rule": "generic"}
    hit = _named_after(tokens, index)
    if hit is not None and key not in ev.series:
        return {"rule": "named_after", "target": hit.name}
    return {"rule": "keep", "target": ev.series.get(key) or title_case(t.name)}


def propose(infos: list[TagInfo], ev: Evidence | None = None) -> list[dict]:
    """Every tag's proposal (pure: the projection script runs it on an export). Rows: name, kind, rule, action,
    target, comics, books."""
    ev = ev or Evidence.empty()
    index = _proper_index(infos)
    same_key = {_tag_key(t.name) for t in infos if t.kind in PROPER_KINDS}
    out = []
    for t in infos:
        found = rule_for(t, index, same_key, ev)
        if found is None:
            continue
        rule = found["rule"]
        out.append({"name": t.name, "kind": t.kind, "rule": rule, "action": RULES[rule],
                    "target": found.get("target"), "comics": t.comics, "books": t.books})
    return out


# --- the library's side -------------------------------------------------------------------------------------------

def inventory(db: Session) -> list[TagInfo]:
    """Every tag row with its comics (not missing) and how many of them are in Books libraries."""
    from .book_types import book_libraries

    books = set(db.scalars(book_libraries()))
    counts: dict[int, list[int]] = defaultdict(lambda: [0, 0])
    for tag_id, library_id, n in db.execute(
            select(comic_tags.c.tag_id, Comic.library_id, func.count())
            .join(Comic, Comic.id == comic_tags.c.comic_id).where(Comic.missing.is_(False))
            .group_by(comic_tags.c.tag_id, Comic.library_id)).all():
        counts[tag_id][0] += n
        if library_id in books:
            counts[tag_id][1] += n
    return [TagInfo(t.name, t.kind, t.cv_id, *counts.get(t.id, (0, 0))) for t in db.scalars(select(Tag))]


def evidence(db: Session) -> Evidence:
    from ..models import Publisher, Series

    dump = select(Library.id).where(Library.is_dump.is_(True))
    series: dict[str, str] = {}
    def nicer(name: str) -> tuple:  # "Spider-Man" over "Spider man" (capitals, hyphens), then the longer one
        return (sum(ch.isupper() for ch in name), "-" in name, len(name))

    for name in db.scalars(select(Series.name).where(Series.library_id.not_in(dump))):
        parts = words(name or "")
        keys = {"".join(parts)} | ({"".join(parts[1:])} if len(parts) > 1 and parts[0] == "the" else set())
        for key in keys:  # "The Amazing Spider-Man" also names the slug "amazing-spider-man"
            if key and (key not in series or nicer(name) > nicer(series[key])):
                series[key] = name
    creators, surnames = set(), set()
    for raw in db.scalars(select(Comic.creators_json).where(Comic.creators_json.is_not(None),
                                                            Comic.creators_json != "{}").distinct()):
        try:
            data = json.loads(raw or "{}")
        except ValueError:
            continue
        for names in (data.values() if isinstance(data, dict) else []):
            for person in names if isinstance(names, list) else []:
                if isinstance(person, str) and person.strip():
                    parts = words(person)
                    if len(parts) >= 2:
                        creators.add("".join(parts))
                        surnames.add(parts[-1])
                        if parts[-1] in ("jr", "sr") and len(parts) >= 3:
                            creators.add(parts[-2] + parts[-1])  # "romita-jr"
    publishers = {fold(n) for n in db.scalars(select(Publisher.name)) if n}
    publishers |= {fold(n) for n in db.scalars(select(Comic.publisher_name).where(
        Comic.publisher_name.is_not(None)).distinct()) if n}
    publishers.discard("")
    return Evidence(series, creators, surnames, publishers)


def marks(db: Session) -> dict[str, TagCleanupMark]:
    return {m.key: m for m in db.scalars(select(TagCleanupMark))}


def _with_marks(rows: list[dict], known: dict[str, TagCleanupMark], index_names: dict[str, str]) -> list[dict]:
    out = []
    for row in rows:
        mark = known.get(_tag_key(row["name"]))
        if mark is not None and mark.status == "rejected":
            continue
        if mark is not None and mark.status == "pending" and row["rule"] in JUDGMENT:
            row = dict(row, source=mark.source, note=mark.reason)
            if mark.action == DELETE:
                row.update(rule="ai_delete", action=DELETE, target=None)
            elif mark.action == MERGE and mark.target and fold(mark.target) in index_names \
                    and index_names[fold(mark.target)] != row["name"]:
                row.update(rule="ai_merge", action=MERGE, target=index_names[fold(mark.target)])
            elif mark.action in ("keep", RENAME, MERGE) and mark.target:
                row.update(rule="ai_keep", action=RENAME, target=mark.target)
            else:
                row.update(rule="ai_keep", action=RENAME)
        else:
            row = dict(row, source="rule", note=None)
        out.append(row)
    return out


def listing(db: Session) -> dict:
    """The Tags page's list: groups in RULES order, tags with comics only, most used first; how many judgment rows
    the AI has not reviewed; a running apply or review job."""
    from ..models import Job
    from .tags import ignored_keys

    infos = [t for t in inventory(db) if t.comics]
    ignored = ignored_keys(db)
    infos_all = inventory(db)
    rows = [r for r in propose(infos_all, evidence(db)) if r["comics"] and _tag_key(r["name"]) not in ignored]
    index_names = {k: v.name for k, v in _proper_index(infos_all).items()}
    known = marks(db)
    unreviewed = sum(1 for r in rows if r["rule"] in JUDGMENT and _tag_key(r["name"]) not in known)
    rows = _with_marks(rows, known, index_names)
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        groups[r["rule"]].append(r)
    jobs_now = {t: s for t, s in db.execute(select(Job.type, Job.status).where(
        Job.type.in_(("tag_cleanup_apply", "tag_review_ai")), Job.status.in_(("queued", "running")))).all()}
    return {
        "groups": [{"rule": rule, "action": RULES[rule],
                    "rows": sorted(groups[rule], key=lambda r: (-r["comics"], r["name"].casefold()))}
                   for rule in RULES if groups.get(rule)],
        "tags": len(infos), "unreviewed": unreviewed, "jobs": jobs_now,
        "rejected": sum(1 for m in known.values() if m.status == "rejected"),
    }


def reject(db: Session, names: list[str]) -> int:
    """The user's "Not these": not proposed again (a row per tag key)."""
    known = marks(db)
    n = 0
    for name in names:
        key = _tag_key(name)
        if not key:
            continue
        mark = known.get(key)
        if mark is None:
            mark = TagCleanupMark(key=key, name=name[:255], action="keep", source="owner")
            db.add(mark)
            known[key] = mark
        mark.status = "rejected"
        n += 1
    return n


def allow_again(db: Session) -> int:
    """Shows the tags the user set aside again."""
    rows = list(db.scalars(select(TagCleanupMark).where(TagCleanupMark.status == "rejected")))
    for m in rows:
        db.delete(m)
    return len(rows)


# --- applying the user's selection (job ``tag_cleanup_apply``) ---------------------------------------------------

def check_item(item) -> dict:
    if not isinstance(item, dict):
        raise ValueError("Bad item")
    name = " ".join(str(item.get("name") or "").split())[:255]
    action = item.get("action")
    target = " ".join(str(item.get("target") or "").split())[:255] or None
    if not name or action not in ACTIONS or (action != DELETE and not target):
        raise ValueError(f"Bad item: {name or '?'}")
    # 0.62: the user's own pick on the Tags page (bulk delete) may delete any tag, like the single delete does
    return {"name": name, "action": action, "target": target, **({"owner_pick": True} if item.get("owner_pick") else {})}


def apply_one(db: Session, item: dict, by: str | None) -> dict:
    """One tag: the Tags page's delete or merge (a rename is a merge into a new name). ValueError with the reason
    when it cannot be done (gone meanwhile, protected, an ignored target). The caller commits, writes the sidecars
    of ``comic_ids`` and queues them for ComicInfo.xml."""
    from . import tag_merge, tags

    rows = tags.tags_named(db, item["name"])
    if not rows:
        raise ValueError("This tag is gone")
    if not item.get("owner_pick") and any(t.kind in NEVER or t.cv_id for t in rows):
        raise ValueError("A ComicVine character, team, place or arc is never changed here")
    if item["action"] == DELETE:
        out = tags.delete_tag(db, item["name"], sidecars_now=False)
    else:
        out = tag_merge.merge(db, item["target"], [item["name"]], by=by, sidecars_now=False)
    for m in db.scalars(select(TagCleanupMark).where(TagCleanupMark.key == tags.tag_key(item["name"]))):
        db.delete(m)
    return out


def run_apply(db: Session, ctx, params: dict) -> str:
    from .. import jobs, locks
    from .tags import write_sidecars

    items = []
    for raw in params.get("items") or []:
        try:
            items.append(check_item(raw))
        except ValueError as exc:
            ctx.fail_item(str(raw)[:80], str(exc))
    by = params.get("by")
    ctx.update(total=len(items), progress=0)
    deleted = merged = comics = 0
    for i, item in enumerate(items):
        ctx.update(progress=i, message=item["name"])
        db.commit()
        with locks.background_hold():  # like DELETE /tags: a scan or an accept may write the same sidecars
            try:
                out = apply_one(db, item, by)
            except ValueError as exc:
                db.rollback()
                ctx.fail_item(item["name"], str(exc))
                continue
            db.commit()
            ids = out.pop("comic_ids", [])
            write_sidecars(db, list(db.scalars(select(Comic).where(Comic.id.in_(ids)))))
        jobs.queue_comicinfo(ids)
        comics += len(ids)
        if item["action"] == DELETE:
            deleted += 1
        else:
            merged += 1
    ctx.update(progress=len(items))
    return f"Tag cleanup: {merged} merged or renamed, {deleted} deleted ({comics} comics changed)"


# --- the AI's judgment (job ``tag_review_ai``) -----------------------------------------------------------------------

REVIEW_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["decisions"],
    "properties": {"decisions": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["name", "action", "target", "reason"],
        "properties": {
            "name": {"type": "string", "description": "The tag exactly as written in the list"},
            "action": {"type": "string", "enum": ["keep", "delete", "merge"]},
            "target": {"anyOf": [{"type": "string"}, {"type": "null"}],
                       "description": "keep: the proper spelling; merge: the existing character or team"},
            "reason": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        },
    }}},
}

REVIEW_SYSTEM = (
    "You review the tags of a private comic, manga and book collection. Most of these tags were made automatically "
    "from series names as slugs (lower case, hyphens). The owner wants to keep only tags that name a character, a "
    "team, a franchise or a universe. For each tag of the list ([name, number of comics, the rule's guess]) decide: "
    "'keep' when it names a character, team, franchise, universe or a well-known series world (Transformers, "
    "Witcher, Berserk, Usagi Yojimbo, What If), with 'target' its proper spelling ('Usagi Yojimbo', 'What If...?'); "
    "'merge' when it is a series of one character or team that is better tagged with that name ('target' the name, "
    "e.g. 'amazing-spider-man' -> 'Spider-Man'); 'delete' when it is a plain word, a fragment of a title that names "
    "nothing by itself, a publisher, a creator's name, a format, an edition or noise. When unsure, keep. Answer "
    "with JSON matching the schema."
)


def review_rows(db: Session) -> list[dict]:
    """The judgment rows the AI has not decided yet (most used first)."""
    from .tags import ignored_keys

    known = marks(db)
    ignored = ignored_keys(db)
    rows = [r for r in propose(inventory(db), evidence(db)) if r["rule"] in JUDGMENT and r["comics"]
            and _tag_key(r["name"]) not in known and _tag_key(r["name"]) not in ignored]
    return sorted(rows, key=lambda r: (-r["comics"], r["name"]))


def clean_decisions(data: dict, batch: list[dict]) -> list[dict]:
    names = {_tag_key(r["name"]): r for r in batch}
    out, seen = [], set()
    for d in (data or {}).get("decisions") or []:
        if not isinstance(d, dict) or not isinstance(d.get("name"), str):
            continue
        key = _tag_key(d["name"])
        if key not in names or key in seen or d.get("action") not in ("keep", "delete", "merge"):
            continue
        seen.add(key)
        target = d.get("target") if isinstance(d.get("target"), str) else None
        target = " ".join(target.split())[:255] if target else None
        if d["action"] == "keep" and target and fold(target) != fold(names[key]["name"]) \
                and not fold(target).startswith(fold(names[key]["name"])):
            target = None  # a keep only re-spells the name ("What If...?"), it never renames it
        reason = d.get("reason") if isinstance(d.get("reason"), str) else None
        out.append({"key": key, "name": names[key]["name"], "action": d["action"], "target": target,
                    "reason": reason.strip()[:300] if reason and reason.strip() else None})
    return out


def run_review(db: Session, ctx, provider: str | None, lang: str | None) -> str:
    from .. import settings_store
    from .ai import AIError, ProviderChain, _ask
    from .tag_merge import batch_size

    rows = review_rows(db)
    size = min(batch_size(db), 200)
    parts = [rows[i:i + size] for i in range(0, len(rows), size)]
    db.commit()
    chain = ProviderChain(settings_store.provider_chain(db, provider, lang))
    decided = failed = 0
    ctx.update(total=len(parts), progress=0)
    for i, part in enumerate(parts):
        ctx.update(progress=i, message=f"{part[0]['name']} … {part[-1]['name']}")
        prompt = "Review these tags.\n\n" + json.dumps([[r["name"], r["comics"], r["rule"]] for r in part],
                                                        ensure_ascii=False, separators=(",", ":"))
        try:
            while True:
                settings = chain.settings
                try:
                    data = _ask(settings, prompt, None, REVIEW_SYSTEM, REVIEW_SCHEMA)
                    chain.ok()
                    break
                except AIError as exc:
                    if chain.failed(exc) != "retry":
                        raise
        except AIError as exc:
            ctx.fail_item(i, str(exc))
            failed += 1
            if chain.stopped:
                return f"{chain.stop_message(exc)} (decided {decided} tags){chain.summary()}"
            continue
        known = marks(db)
        for d in clean_decisions(data, part):
            if d["key"] in known:
                continue
            db.add(TagCleanupMark(key=d["key"], name=d["name"], action=d["action"], target=d["target"],
                                  reason=d["reason"], source=f"ai:{settings.get('_provider_id')}",
                                  created_at=utcnow()))
            decided += 1
        db.commit()
    ctx.update(progress=len(parts))
    return (f"The AI reviewed {decided} of {len(rows)} tags ({len(parts)} AI calls"
            + (f", {failed} failed" if failed else "") + ") — see the Tags page" + chain.summary())
