"""Version history for the admin panel (Admin -> Updates), read from HISTORY.md.

Each ``## <version> (<date>)`` or ``## <version> — <date>`` heading (or ``## Unreleased``) is a version; ``### Features`` and ``### Fixes`` sort
its entries. Other ``###`` groups and entries without a subsection (versions before 0.04) count as features.
A top-level ``- `` line starts an entry, an indented ``- `` line is a point under it, other indented lines continue
the line above. The file is static: parsed once and kept in memory.

``HISTORY.pl.md`` (next to it, the same structure: the same versions, sections and bullets in the same order) holds
the Polish text: ``localized`` pairs the two by version, section and position. A version or a section without its
Polish twin (or with a different number of bullets) stays English and says so (``in_english``).
"""

import re
from functools import lru_cache
from pathlib import Path

_VERSION = re.compile(
    r"^##\s+(?P<version>[^—–\-(]+?)\s*(?:(?:[—–-]\s*|\()(?P<date>\d{4}-\d{2}-\d{2})\)?)?\s*$"
)


UNRELEASED = "Unreleased"
LANGS = ("en", "pl")


def history_file(name: str = "HISTORY.md") -> Path | None:
    """HISTORY.md (or its Polish twin ``HISTORY.pl.md``) next to VERSION: the repo root, or /app in the image."""
    here = Path(__file__).resolve()
    for candidate in (here.parents[2] / name, here.parents[3] / name):
        if candidate.is_file():
            return candidate
    return None


def parse_history(text: str, keep_empty: bool = False) -> list[dict]:
    versions: list[dict] = []
    section = "features"
    entry: dict | None = None
    target: list | None = None  # where a continuation line goes: the entry text or its last point
    for raw in text.splitlines():
        line = raw.rstrip()
        if line.startswith("## "):
            m = _VERSION.match(line)
            versions.append({"version": (m.group("version") if m else line[3:]).strip(),
                             "date": m.group("date") if m else None, "features": [], "fixes": []})
            section, entry, target = "features", None, None
            continue
        if not versions:
            continue  # the introduction above the first version
        if line.startswith("### "):
            section = "fixes" if line[4:].strip().lower().startswith("fix") else "features"
            entry, target = None, None
            continue
        if line.startswith("- "):
            entry = {"text": line[2:].strip(), "points": []}
            versions[-1][section].append(entry)
            target = None
            continue
        stripped = line.strip()
        if not stripped:
            continue
        if entry is None:
            continue
        if stripped.startswith("- ") and raw.startswith(" "):
            entry["points"].append(stripped[2:].strip())
            target = entry["points"]
            continue
        if target is not None and target:
            target[-1] += " " + stripped
        else:
            entry["text"] += " " + stripped
    # an empty Unreleased section is left out
    return versions if keep_empty else [v for v in versions if v["features"] or v["fixes"]]


@lru_cache(maxsize=4)
def _read(name: str, keep_empty: bool = False) -> list[dict]:
    path = history_file(name)
    return parse_history(path.read_text(encoding="utf-8"), keep_empty) if path else []


def version_history() -> list[dict]:
    return _read("HISTORY.md")


def polish_history() -> list[dict]:
    return _read("HISTORY.pl.md")


def release_order() -> list[str]:
    """Every released version of HISTORY.md, newest first, also one without entries (Unreleased left out). Versions
    are labels: their order is the file's order, never a comparison of numbers (1.9 comes before 1.10)."""
    return [v["version"] for v in _read("HISTORY.md", True) if v["version"] != UNRELEASED]


def _section(en: list[dict], pl: list[dict] | None) -> tuple[list[dict], bool]:
    """The Polish entries when the twin section has exactly as many bullets (paired by position), else the English
    ones; and whether the English ones were used."""
    if pl is not None and len(pl) == len(en):
        return [{"text": p["text"], "points": p["points"] if len(p["points"]) == len(e["points"]) else e["points"]}
                for e, p in zip(en, pl, strict=True)], False
    return en, bool(en)


def localized(versions: list[dict], lang: str, polish: list[dict] | None = None) -> list[dict]:
    """``versions`` (parsed HISTORY.md) in ``lang``: Polish text from HISTORY.pl.md where the twin exists, else the
    English text with ``in_english`` set (per version: ``features_in_english`` / ``fixes_in_english``)."""
    if lang != "pl":
        return [v | {"in_english": False} for v in versions]
    twins = {v["version"]: v for v in (polish_history() if polish is None else polish)}
    out = []
    for v in versions:
        twin = twins.get(v["version"])
        features, f_en = _section(v["features"], twin["features"] if twin else None)
        fixes, x_en = _section(v["fixes"], twin["fixes"] if twin else None)
        out.append(v | {"features": features, "fixes": fixes, "features_in_english": f_en,
                        "fixes_in_english": x_en, "in_english": f_en or x_en})
    return out
