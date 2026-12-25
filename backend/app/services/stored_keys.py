"""Series keys stored outside ``series.key``, brought over when ``series_key`` learns to keep more letters
(``migrations._letter_keys``): what an undo makes a series from (a merge, an accepted group of the series report, the
trash, a split, a rename), the magazines the user keeps apart and the answers about creative runs. Without it a series
that comes back would have its old key: the next file of its name starts a second series.

Database only, idempotent, and cheap once done: only rows that hold a letter outside ASCII are read, and a key that is
the one of its name today is left alone."""

from __future__ import annotations

import json
import re
import unicodedata

from sqlalchemy import text

from .filename_parser import ascii_key, keyed_anew, series_key


def _keyed_anew(*columns: str) -> str:
    """SQL: one of the texts may hold a name with another ``series_key`` than before: a character outside printable
    ASCII (JSON may write it as an escape), or the signs of "C++" and "C#"."""
    return "(" + " OR ".join(f"{c} GLOB '*[^ -~]*' OR {c} LIKE '%\\u%' OR {c} LIKE '%++%' OR {c} LIKE '%#%'"
                             for c in columns) + ")"


def _now(key: str | None, names) -> str | None:
    """The key of today for a stored one made from one of the ``names`` by the older rule, else None."""
    base, at, suffix = (key or "").partition("@")
    for name in names:
        if name and base and base == ascii_key(name) and base != (new := series_key(name)):
            return new + at + suffix
    return None


def _load(raw):
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


class _Keys:
    """The keys of the series there are, per library."""

    def __init__(self, conn):
        self.of_id, self.of_library, self._heads = {}, {}, {}
        for series_id, library_id, key, name in conn.execute(text("SELECT id, library_id, key, name FROM series")):
            self.of_id[series_id] = (library_id, key or "", name)
            self.of_library.setdefault(library_id, {})[key or ""] = name

    def free(self, library_id, key: str, year) -> str:
        """``key``, or the one of another run of the name when a series of the library has it (never one of the two
        for the other: as in the migration of ``series.key``)."""
        taken = self.of_library.get(library_id, {})
        base, _at, suffix = key.partition("@")
        out, n = key, 2
        if out in taken:
            run = suffix.split("-")[0] or str(year or "x")
            out = f"{base}@{run}"
            while out in taken:
                out, n = f"{base}@{run}-{n}", n + 1
        return out

    def heads(self, library_id) -> dict[str, str]:
        """old key of a name -> today's one, for the series of a library; a key some series has today stays."""
        if library_id not in self._heads:
            names = self.of_library.get(library_id, {})
            now = {key.split("@")[0] for key in names}
            self._heads[library_id] = {old: series_key(name) for name in names.values()
                                       if name and keyed_anew(name) and (old := ascii_key(name)) != series_key(name)
                                       and old not in now}
        return self._heads[library_id]

    def row(self, row, library_id, names=(), series_id=None) -> bool:
        """Brings the ``key`` of a stored series row over. A series that is there again (or still) under its old id
        has it already."""
        if not isinstance(row, dict) or not (new := _now(row.get("key"), [row.get("name"), *names])):
            return False
        live = self.of_id.get(series_id)
        same = live and live[0] == library_id and live[1].split("@")[0] == new.split("@")[0]
        row["key"] = live[1] if same else self.free(library_id, new, row.get("year"))
        return True


def bring_over(conn, tables: set[str]) -> int:
    keys = _Keys(conn)
    moved = 0
    for step in (_merges, _fixes, _trash, _splits, _renames, _apart, _creative):
        moved += step(conn, tables, keys)
    return moved


def _update(conn, table: str, column: str, row_id: int, value) -> int:
    conn.execute(text(f"UPDATE {table} SET {column} = :v WHERE id = :id"),
                 {"v": json.dumps(value, ensure_ascii=False), "id": row_id})
    return 1


def _merges(conn, tables, keys) -> int:
    if "series_merges" not in tables:
        return 0
    moved = 0
    for row_id, library_id, raw, comics in conn.execute(text(
            "SELECT id, library_id, source_json, comics_json FROM series_merges WHERE undone_at IS NULL"
            f" AND {_keyed_anew('source_json', 'comics_json')}")).all():
        source = _load(raw)
        if keys.row(source, library_id, [name for _id, name in _load(comics) or []]):
            moved += _update(conn, "series_merges", "source_json", row_id, source)
    return moved


def _fixes(conn, tables, keys) -> int:
    if "series_fixes" not in tables:
        return 0
    moved = 0
    for row_id, library_id, raw, comics in conn.execute(text(
            "SELECT id, library_id, series_json, comics_json FROM series_fixes WHERE undone_at IS NULL"
            f" AND {_keyed_anew('series_json', 'comics_json')}")).all():
        stored = _load(raw) or {}
        names: dict = {}
        for _comic, series_id, name, *_more in _load(comics) or []:
            names.setdefault(str(series_id), []).append(name)
        changed = [keys.row(row, library_id, names.get(sid, ()), int(sid)) for sid, row in stored.items()
                   if sid != "target"]
        if any(changed):
            moved += _update(conn, "series_fixes", "series_json", row_id, stored)
    return moved


def _trash(conn, tables, keys) -> int:
    from .trash import SERIES_ROW

    if not {"trash_items", "comics"} <= tables:
        return 0
    moved = 0
    for row_id, raw, name in conn.execute(text(
            "SELECT t.id, t.snapshot_json, c.series_name FROM trash_items t LEFT JOIN comics c ON c.id = t.comic_id"
            f" WHERE t.snapshot_json LIKE :row AND {_keyed_anew('t.snapshot_json', 'c.series_name')}"),
            {"row": f'%"{SERIES_ROW}"%'}).all():
        snap = _load(raw) or {}
        row = snap.get(SERIES_ROW)
        if isinstance(row, dict) and keys.row(row, row.get("library_id"), [name], row.get("id")):
            moved += _update(conn, "trash_items", "snapshot_json", row_id, snap)
    return moved


def _split_log(log, keys) -> bool:
    """A split's log (``run_split.apply_groups``): the series before and after, and the same of its targets."""
    if not isinstance(log, dict):
        return False
    source = log.get("source") or {}
    library_id, changed = source.get("library_id"), False
    for entry in [source, *(log.get("targets") or [])]:
        for state in ("before", "after"):
            changed |= keys.row(entry.get(state), library_id, (), entry.get("id"))
    return changed


def _splits(conn, tables, keys) -> int:
    moved = 0
    if "run_checks" in tables:
        for row_id, raw in conn.execute(text(
                "SELECT id, payload_json FROM run_checks WHERE payload_json LIKE '%\"_applied\"%'"
                f" AND {_keyed_anew('payload_json')}")).all():
            payload = _load(raw) or {}
            applied = payload.get("_applied")
            if isinstance(applied, dict) and _split_log(applied.get("log"), keys):
                moved += _update(conn, "run_checks", "payload_json", row_id, payload)
    done = _setting(conn, tables, "_series_fix_splits")
    if isinstance(done, list) and any([_split_log(d.get("log"), keys) for d in done if isinstance(d, dict)]):
        moved += _set(conn, "_series_fix_splits", done)
    return moved


def _renames(conn, tables, keys) -> int:
    """The old key an undone rename gives back (the new one follows ``series.key`` in the migration)."""
    moved = 0
    if "series_renames" in tables:
        for row_id, library_id, key, name in conn.execute(text(
                f"SELECT id, library_id, old_key, old_name FROM series_renames WHERE undone_at IS NULL"
                f" AND {_keyed_anew('old_name')}")).all():
            if new := _now(key, [name]):
                conn.execute(text("UPDATE series_renames SET old_key = :k WHERE id = :id"),
                             {"k": keys.free(library_id, new, None), "id": row_id})
                moved += 1
    if {"book_renames", "comics"} <= tables:
        for row_id, library_id, key, *names in conn.execute(text(
                "SELECT r.id, c.library_id, r.old_series_key, r.old_series_row_name, r.old_series_name"
                " FROM book_renames r JOIN comics c ON c.id = r.comic_id WHERE r.undone_at IS NULL"
                " AND r.old_series_key IS NOT NULL"
                f" AND {_keyed_anew('r.old_series_row_name', 'r.old_series_name')}")).all():
            if new := _now(key, names):
                conn.execute(text("UPDATE book_renames SET old_series_key = :k WHERE id = :id"),
                             {"k": keys.free(library_id, new, None), "id": row_id})
                moved += 1
    return moved


def _setting(conn, tables, key: str):
    if "settings" not in tables:
        return None
    return _load(conn.execute(text("SELECT value FROM settings WHERE key = :k"), {"k": key}).scalar())


def _set(conn, key: str, value) -> int:
    conn.execute(text("UPDATE settings SET value = :v WHERE key = :k"), {"k": key, "v": json.dumps(value)})
    return 1


def _apart(conn, tables, keys) -> int:
    """``magazines.APART``: [library id, series key]."""
    from .magazines import APART

    kept = _setting(conn, tables, APART)
    if not isinstance(kept, list) or not kept:
        return 0
    out = []
    for entry in kept:
        if isinstance(entry, list) and len(entry) == 2 and entry[1] not in keys.of_library.get(entry[0], {}):
            base, at, suffix = str(entry[1]).partition("@")
            entry = [entry[0], keys.heads(entry[0]).get(base, base) + at + suffix]
        out.append(entry)
    return _set(conn, APART, out) if out != kept else 0


def _older_person_key(name: str) -> str:
    """``series_match.person_key`` as it was: a letter outside ASCII did not count."""
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().casefold()
    words = [w for w in re.sub(r"[^a-z ]", " ", plain).split() if w not in ("jr", "sr", "ii", "iii")]
    return f"{words[0][0]} {words[-1]}" if len(words) > 1 else "".join(words)


def _writer_keys(conn, tables, keys, library_id: int, head: str) -> dict[str, str]:
    """older key of a writer -> today's one, for the comics of the series of a title."""
    from .series_match import person_key

    ids = [i for i, (library, key, _name) in keys.of_id.items() if library == library_id and key.split("@")[0] == head]
    query = text("SELECT DISTINCT creators_json FROM comics WHERE series_id = :id"
                 f" AND {_keyed_anew('creators_json')}")
    out = {}
    for series_id in ids if "comics" in tables else ():
        for (raw,) in conn.execute(query, {"id": series_id}):
            creators = _load(raw)
            for name in (creators.get("writer") or []) if isinstance(creators, dict) else ():
                if isinstance(name, str) and (old := _older_person_key(name)) != (new := person_key(name)):
                    out[old] = new
    return out


def _creative(conn, tables, keys) -> int:
    """``creative_runs.SETTING``: the answers are kept per ``pair_key`` (library, title key, two years, writer)."""
    from .creative_runs import SETTING, pair_key

    known = _setting(conn, tables, SETTING)
    if not isinstance(known, dict) or not known:
        return 0
    out, writers = {}, {}
    for pair, answer in known.items():
        parts = pair.split("|")
        if len(parts) == 5 and parts[0].isdecimal():
            library_id, head, first, second, writer = int(parts[0]), *parts[1:]
            head = keys.heads(library_id).get(head, head)
            if (library_id, head) not in writers:
                writers[library_id, head] = _writer_keys(conn, tables, keys, library_id, head)
            pair = pair_key(library_id, head, first, second, writers[library_id, head].get(writer, writer))
        out[pair] = answer
    return _set(conn, SETTING, out) if out != known else 0
