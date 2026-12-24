"""Corrections of stored creators (services/corrections.py): one person listed as two.

``authors.one_each`` reads the people of a role: without the ComicVine id some tools write behind a name into
ComicInfo.xml ("Ann Example [12345]"), and each person once ("Ana Ibáñez" and "Ana Ibanez" from two sources). Items
read before keep the names as they were stored: this kind offers them read again.

Why a review and no silent clean-up: every page that asks for a person compares ``authors.author_key``, which does not
see the id, so nothing depends on the rewrite; the names are what the user sees and what the metadata sidecar holds."""

from __future__ import annotations

import json
from collections.abc import Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Comic
from . import corrections
from .authors import CV_ID, one_each
from .library import locked_fields
from .tag_corrections import item_label

WITH_ID = "A ComicVine number stands behind a name"
TWICE = "One person is listed twice"


def _creators(text: str | None) -> dict | None:
    try:
        creators = json.loads(text or "{}")
    except ValueError:
        return None
    return creators if isinstance(creators, dict) else None


def _propose(db: Session) -> Iterator[corrections.Fix]:
    rows = db.execute(select(Comic.id, Comic.creators_json).where(
        Comic.creators_json.is_not(None), Comic.missing.is_(False), Comic.trashed.is_(False)).order_by(Comic.id))
    for comic_id, text in rows.all():
        creators = _creators(text)
        if not creators or not all(isinstance(names, list) and all(isinstance(n, str) for n in names)
                                   for names in creators.values()):
            continue
        clean = {role: one_each(names) for role, names in creators.items()}
        numbered = any(CV_ID.search(n) for names in creators.values() for n in names)
        if not numbered and all(len(clean[role]) == len(names) for role, names in creators.items()):
            continue
        comic = db.get(Comic, comic_id)
        yield corrections.Fix(
            "comic", comic_id, item_label(comic), {"creators_json": text},
            {"creators_json": json.dumps(clean, ensure_ascii=False)},
            WITH_ID if numbered else TWICE, "creators" not in locked_fields(comic))


corrections.register(corrections.Kind(
    key="creator_names", label="People listed twice or with a number",
    hint="Creators other tools wrote with a ComicVine number (“Ann Example [12345]”), and a person who is in one role "
         "twice under two spellings. The name stays once, without the number.",
    propose=_propose))
