"""Version history for the admin panel (Admin -> Updates), read from HISTORY.md.

Each ``## <version> (<date>)`` or ``## <version> — <date>`` heading (or ``## Unreleased``) is a version; ``### Features`` and ``### Fixes`` sort
its entries. Other ``###`` groups and entries without a subsection (versions before 0.04) count as features.
A top-level ``- `` line starts an entry, an indented ``- `` line is a point under it, other indented lines continue
the line above. The file is static: parsed once and kept in memory.
"""

import re
from functools import lru_cache
from pathlib import Path

_VERSION = re.compile(
    r"^##\s+(?P<version>[^—–\-(]+?)\s*(?:(?:[—–-]\s*|\()(?P<date>\d{4}-\d{2}-\d{2})\)?)?\s*$"
)


def history_file() -> Path | None:
    """HISTORY.md next to VERSION: the repo root, or /app in the image."""
    here = Path(__file__).resolve()
    for candidate in (here.parents[2] / "HISTORY.md", here.parents[3] / "HISTORY.md"):
        if candidate.is_file():
            return candidate
    return None


def parse_history(text: str) -> list[dict]:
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
    return [v for v in versions if v["features"] or v["fixes"]]


@lru_cache(maxsize=1)
def version_history() -> list[dict]:
    path = history_file()
    return parse_history(path.read_text(encoding="utf-8")) if path else []
