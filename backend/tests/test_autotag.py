from app.services.autotag import matches
from app.services.library import own_tag_name
from app.services.tag_filter import words


def test_matches_composite_series_names():
    vocab = {"deadpool": ("Deadpool", "character"), "spiderman": ("Spider-Man", "character"),
             "cable": ("Cable", "character"), "xmen": ("X-Men", "team")}
    assert matches("Spider-Man/Deadpool", vocab) == {"spiderman", "deadpool"}
    assert matches("Deadpool & Cable", vocab) == {"deadpool", "cable"}
    assert matches("Deadpool Kills the Marvel Universe", vocab) == {"deadpool"}
    assert matches("The Spiderman Chronicles", vocab) == {"spiderman"}
    assert matches("Uncanny X-Men", vocab) == {"xmen"}
    assert matches("Cablevision Stories", vocab) == set()  # whole words only


def test_matches_reads_every_script_and_whole_words():
    names = {"".join(words(name)) for name in ("Złota Era", "Ночной Курьер", "Night Courier")}
    assert matches("Złota Era", names) == matches("zlota-era 3", names) == {"zlotaera"}
    assert len(matches("НОЧНОЙ КУРЬЕР 2", names)) == 1
    assert matches("Night Couriers", names) == matches("", names) == set()
    assert matches("The Night/Courier", names) == {"nightcourier"}


def test_a_name_as_the_user_writes_tags():
    for name in ("Night Courier", "Złota Era", "iPhone Stories", "Ночной Курьер", "黄昏の配達人", "ACT 2"):
        assert own_tag_name(name), name
    for name in ("night-courier", "night courier", "złota era", "ночной курьер", "2099", "5!", "", None):
        assert not own_tag_name(name), name
