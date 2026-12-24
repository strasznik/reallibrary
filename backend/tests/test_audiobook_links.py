"""Which book an audiobook is, by name (services/audiobook_links.py ``name_matches``): the same work under the names
files give it, never another volume or another author's book. Invented names, no database."""

from types import SimpleNamespace

import pytest

from app.models import Comic
from app.services import audiobook_links as links

ANN = "Ann Vale"


def _match(book: tuple[str, str], title: str, author: str | None) -> float | None:
    """The confidence that the audiobook is the book ("title", "author"), None when it is not offered."""
    index = links._index_of([Comic(id=1, title=book[0])], {1: [book[1]]})
    found = links.name_matches(index, SimpleNamespace(title=title, author=author))
    return found[0][1] if found else None


@pytest.mark.parametrize("book, title, author, confidence", [
    ("Winter Ferry", "Winter Ferry (audiobook)", ANN, 0.95),
    ("Winter Ferry", "Winter Ferry: A Novel", ANN, 0.85),
    # a question is the main title
    ("Who Moved the Ferry?", "Who Moved the Ferry? A story of change", ANN, 0.85),
    # the series and the number before the title, on either side
    ("Winter Ferry", "Harbour Tales 4: Winter Ferry", ANN, 0.8),
    ("Harbour Tales 4: Winter Ferry", "Winter Ferry", ANN, 0.8),
    ("Harbour Tales. Tom 4 - Winter Ferry", "Winter Ferry", ANN, 0.8),
    # letters of a wrong code page in the audiobook's names
    ("Złota żegluga", "Z³ota ¿egluga", "Ann Vale", 0.95),
    # no author in the audiobook: only the whole or the main title counts
    ("Winter Ferry", "Winter Ferry", None, 0.6),
    ("Winter Ferry", "Harbour Tales 4: Winter Ferry", None, None),
    # another volume, another author, a title that only shares its start or its number
    ("Harbour Tales 3: Summer Ferry", "Harbour Tales 4: Winter Ferry", ANN, None),
    ("Harbour Tales - Tom 1", "Harbour Tales - Tom 2", ANN, None),
    ("Winter Ferry", "Harbour Tales 4: Winter Ferry", "Bob Dune", None),
    ("Winter Ferry", "Winter Harbour", ANN, None),
    ("Night", "Harbour Tales 4: Night", ANN, None),  # too short to be sure
    ("Route 66", "Route 67: Winter Ferry", ANN, None),
])
def test_the_same_work_under_two_names(book, title, author, confidence):
    assert _match((book, ANN), title, author) == confidence


def test_the_author_is_compared_after_the_letters_are_put_right():
    assert _match(("Winter Ferry", "Józef Łąkowski"), "Winter Ferry", "Józef £¹kowski") == 0.95
    assert _match(("Winter Ferry", "Józef Łąkowski"), "Winter Ferry", "Józef Lipski") is None
