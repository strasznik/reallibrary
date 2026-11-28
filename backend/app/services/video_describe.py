""""AI description" in a video course's Edit dialog.

The AI writes a catalogue description from what the app knows by name only (title, author or platform, chapter and
lesson titles, attachment names; never the video content) and at the same time proposes ONE category: a name of the
user's list when one fits, else a new short name (services/video_categories.py ``ai_choice``;
never over a locked category; a new name is added to the list only when the user saves). Nothing is saved here: the Edit dialog shows the text in its field and the category in its picker, and
the user's Save (``PATCH /videos/{id}``) is what writes them (product rule "proposals, not automation"). One AI call
through the provider chain (``ai.with_fallback``), so the usage row is written like every other AI call (job label
``manual:video_describe``). Language: the page's language (the user's own button, ``description_language`` "app"
mode); a course has no language of its own.
"""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy.orm import Session

from ..models import VideoCourse
from . import video_categories, videos

JOB = "manual:video_describe"
MAX_LESSONS = 120  # lesson titles sent at most (a local model's context is small)
MAX_ATTACHMENTS = 40

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["description", "category"],
    "properties": {
        "description": {"type": ["string", "null"], "description": "4-6 plain sentences: what the course teaches, "
                        "for whom, what it covers in order, the practical outcome"},
        "category": {"type": ["string", "null"], "description": "One name of video_categories when one fits, else "
                     "a new short category name (1-3 words)"},
    },
}

SYSTEM = (
    "You write catalogue descriptions for a private library of training video courses. You get the course's title, "
    "its author or platform, its chapter and lesson titles and the names of its attachments; you never see the videos. "
    "Describe the course in 4-6 plain sentences: what it teaches, for whom, what it covers in what order and what "
    "the learner can do afterwards. Base everything on the names given and on what you reliably know about this "
    "course; do not invent the author's biography, ratings or prices; no marketing language. If the names say too "
    "little to describe it, return null. Also choose the category: one name of video_categories (copied exactly as "
    "written there) when one fits the course's subject; only when none fits (or the list is empty), propose a NEW short "
    "category name of 1-3 words for the course's field (like 'Programming', 'Databases', 'DevOps'), in the language "
    "of the names already on the list (else in {language}), general enough for other courses too; never a course "
    "title or an author as a category. " + video_categories.ORDER_RULE + " Write in {language}. Answer with JSON "
    "matching the schema."
)


def context(db: Session, c: VideoCourse) -> dict:
    chapters = videos.chapters_of(c)
    lessons = []
    for x in c.lessons[:MAX_LESSONS]:
        ch = chapters[x.chapter].get("title") if 0 <= x.chapter < len(chapters) else ""
        lessons.append({"chapter": ch or "", "title": x.title})
    attachments, _ = videos.attachments_of(c)
    out = {
        "title": c.title, "author_or_platform": c.author or None,
        "chapters": [ch.get("title") for ch in chapters if ch.get("title")],
        "lessons": lessons, "lesson_count": c.lesson_count,
        "length_minutes": round(c.duration_s / 60) if c.duration_s else None,
        "attachments": [Path(a["rel_path"]).name for a in attachments[:MAX_ATTACHMENTS]],
        "video_categories": video_categories.category_list(db),
    }
    if c.lesson_count > MAX_LESSONS:
        out["lessons_note"] = f"the first {MAX_LESSONS} of {c.lesson_count} lessons"
    return out


def ask(settings: dict, data: dict) -> dict:
    from .ai import _ask

    system = SYSTEM.format(language=settings.get("_language", "English"))
    prompt = "Write the course description and choose its category.\n\n" + json.dumps(data, ensure_ascii=False,
                                                                                      indent=1)
    return _ask(settings, prompt, None, system, SCHEMA)


def propose(db: Session, c: VideoCourse, chain: list[dict]) -> dict:
    """{"description", "category", "category_new", "category_kept"}: the AI's text (None when it could not write one)
    and its category (a name of the list, or a new tidy name with ``category_new`` true: added to the list only when
    the user saves; None when it gave none or the user already chose the course's category: ``category_kept``
    then). Raises ai.AIError when no provider answered."""
    from .ai import with_fallback

    data = context(db, c)
    answer, _settings = with_fallback(chain, lambda s: ask(s, data), job=JOB)
    text = answer.get("description") if isinstance(answer, dict) else None
    text = text.strip() if isinstance(text, str) and text.strip() else None
    kept = video_categories.LOCK in videos.locked(c)
    category, new = (None, False) if kept else video_categories.ai_choice(db, c, (answer or {}).get("category"))
    return {"description": text, "category": category, "category_new": new, "category_kept": kept}
