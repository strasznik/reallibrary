from app.services.autotag import matches


def test_matches_composite_series_names():
    vocab = {"deadpool": ("Deadpool", "character"), "spiderman": ("Spider-Man", "character"),
             "cable": ("Cable", "character"), "xmen": ("X-Men", "team")}
    assert matches("Spider-Man/Deadpool", vocab) == {"spiderman", "deadpool"}
    assert matches("Deadpool & Cable", vocab) == {"deadpool", "cable"}
    assert matches("Deadpool Kills the Marvel Universe", vocab) == {"deadpool"}
    assert matches("The Spiderman Chronicles", vocab) == {"spiderman"}
    assert matches("Uncanny X-Men", vocab) == {"xmen"}
    assert matches("Cablevision Stories", vocab) == set()  # whole words only
