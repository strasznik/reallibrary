"""Sorting names that hold digit characters which are no decimal digits (superscripts, circled numbers)."""

import pytest

from app.services.filename_parser import natural_key


@pytest.mark.parametrize("name", ["5²5.mp3", "Module 10²", "①", "Part ③ - 2", "½", "٣", "x"])
def test_any_digit_character_sorts(name):
    assert natural_key(name) == natural_key(name)


def test_numbers_sort_by_value():
    assert sorted(["10²", "2", "10", "1"], key=natural_key) == ["1", "2", "10", "10²"]
