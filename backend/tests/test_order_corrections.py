"""What the user changed in an order by publication date: it names comics, not positions."""

from types import SimpleNamespace

from app.services import order_corrections as corrections


def _plan(text=None):
    return SimpleNamespace(corrections_json=text)


def _moves(*moves):
    return [{"id": i, "anchor": a, "side": s} for i, a, s in moves]


def test_nothing_changed_and_damaged_text_are_no_corrections():
    empty = {"out": set(), "in": set(), "moves": []}
    for plan in (None, _plan(), _plan("{"), _plan("[1]"), _plan('{"out": 3, "moves": [{"id": "x"}, 7]}')):
        assert corrections.read(plan) == empty
    plan = _plan("x")
    corrections.write(plan, empty)
    assert plan.corrections_json is None


def test_they_come_back_as_they_were_written():
    plan = _plan()
    data = {"out": {3, 1}, "in": {2}, "moves": _moves((4, 5, "after"))}
    corrections.write(plan, data)
    assert corrections.read(plan) == data


def test_a_move_puts_a_comic_next_to_its_neighbour_in_its_block():
    blocks = [[1, 2, 3], [4, 5]]
    assert corrections.applied(blocks, _moves((1, 4, "before"), (5, 2, "after"))) == {1, 5}
    assert blocks == [[2, 5, 3], [1, 4]]


def test_a_move_without_its_neighbour_does_nothing():
    blocks = [[1, 2, 3]]
    assert corrections.applied(blocks, _moves((1, 9, "after"), (9, 1, "after"), (2, 2, "after"))) == set()
    assert blocks == [[1, 2, 3]]


def test_new_comics_do_not_disturb_a_move():
    blocks = [[1, 10, 2, 11, 3]]
    corrections.applied(blocks, _moves((3, 1, "after")))
    assert blocks == [[1, 3, 10, 2, 11]]


def test_a_second_move_replaces_the_first():
    data = {"out": set(), "in": set(), "moves": _moves((1, 2, "after"))}
    data = corrections.moved(data, 1, 3, "after")
    assert data["moves"] == _moves((1, 3, "after"))
    assert corrections.moved(data, 1, None, "after")["moves"] == []


def test_a_move_another_comic_was_put_next_to_stays_in_the_story():
    """1 went after 3, 2 went after 1, then 1 went first: 2 stays after 3, where it was put."""
    data = {"out": set(), "in": set(), "moves": []}
    for step in ((1, 3, "after"), (2, 1, "after"), (1, 4, "before")):
        data = corrections.moved(data, *step)
    blocks = [[4, 1, 2, 3, 5]]
    corrections.applied(blocks, data["moves"])
    assert blocks == [[1, 4, 3, 2, 5]]
    assert corrections.moved(data, 1, None, "after")["moves"] == _moves((2, 1, "after"))
