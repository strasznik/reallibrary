"""The jobs a user started for themselves: somebody who is not an administrator reads the messages of these, and only of
their own (a page they saved, a book they sent or converted). Every other job names files and folders of the library."""

from __future__ import annotations

import json

from ..models import Job, User
from .pages import before_a_path

# their messages name only the user's own page, article or book; ``params.user_id`` says whose job it is
TYPES = ("article_fetch", "convert_book", "send_to_kindle")


def is_own(job: Job, user: User) -> bool:
    if job.type not in TYPES:
        return False
    try:
        params = json.loads(job.params_json or "{}")
    except ValueError:
        return False
    return isinstance(params, dict) and params.get("user_id") == user.id


def shown_message(status: str, message: str | None) -> str | None:
    """The message; why a job failed without the folders of the server (an error of the disk names them). What it did
    names the user's own thing only, and a title may hold a slash."""
    if not message or status in ("queued", "running", "done"):
        return message
    return before_a_path(message) or None
