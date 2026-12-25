import json
from types import SimpleNamespace

from app.services.coverage import compress, issue_notes, series_coverage


def comic(id, fmt, number=None, collected=None, language=None, cv=None):
    from app.services.filename_parser import number_value

    return SimpleNamespace(
        id=id, format=fmt, number=number, number_value=number_value(number) if number else None, number_last=None,
        title=None, collected_json=json.dumps(collected or []), collected_status="found" if collected else "na",
        language=language, file_name=f"file-{id}.cbz", cv_volume_id=cv,
    )


def rng(start, end, title="Saga"):
    return {"title": title, "start": str(start), "end": str(end) if end else None,
            "label": f"{title} #{start}" + (f"–{end}" if end else "")}


def test_coverage_mixes_issues_tpb_and_omnibus():
    comics = [
        comic(1, "issue", "1"), comic(2, "issue", "2"), comic(3, "issue", "7"),
        comic(10, "tpb", "1", [{"title": "Saga", "start": "1", "end": "6", "label": "Saga #1–6"}]),
        comic(11, "omnibus", "1", [
            {"title": "Saga", "start": "1", "end": "12", "label": "Saga #1–12"},
            {"title": "Free Comic Book Day", "start": "1", "end": None, "label": "Free Comic Book Day #1"},
        ]),
    ]
    cov = series_coverage("Saga", comics)
    status = {e["n"]: e["status"] for e in cov["numbers"]}
    assert status["1"] == "both" and status["7"] == "both"   # issue + inside the omnibus
    assert status["3"] == "collected"                         # only in TPB / omnibus
    assert cov["stats"]["missing"] == 0 and cov["max"] == "12"
    tpb = next(e for e in cov["editions"] if e["comic_id"] == 10)
    assert tpb["covers"] == [str(n) for n in range(1, 7)] and tpb["overlap"] == ["1", "2"]
    assert tpb["overlap_ranges"] == ["1-2"]
    omni = next(e for e in cov["editions"] if e["comic_id"] == 11)
    assert omni["other_ranges"] == ["Free Comic Book Day #1"]
    notes = issue_notes(cov, {10: "TPB Vol. 1", 11: "Omnibus Vol. 1"})
    assert notes[1] == ["TPB Vol. 1", "Omnibus Vol. 1"] and notes[3] == ["Omnibus Vol. 1"]


def test_coverage_reports_missing_issues():
    cov = series_coverage("Batman", [comic(1, "issue", "1"), comic(2, "issue", "4")])
    assert [e["n"] for e in cov["numbers"] if e["status"] == "missing"] == ["2", "3"]


def test_markers_count_issue_tpb_and_omnibus_copies_with_their_files():
    comics = [
        comic(1, "issue", "1"), comic(2, "issue", "1"),  # the same issue twice
        comic(10, "tpb", "1", [rng(1, 6)]),
        comic(11, "omnibus", "1", [rng(1, 12)]),
        comic(12, "story_arc", None, [rng(5, 6)]),  # a story arc counts as a TPB (T)
    ]
    cov = series_coverage("Saga", comics)
    by_n = {e["n"]: e for e in cov["numbers"]}
    assert by_n["1"]["marks"] == {"issue": 2, "tpb": 1, "omnibus": 1}
    assert [(f["id"], f["kind"], f["mark"]) for f in by_n["1"]["files"]] == [
        (1, "issue", "issue"), (2, "issue", "issue"), (10, "tpb", "tpb"), (11, "omnibus", "omnibus")]
    assert by_n["1"]["files"][0]["label"] == "file-1.cbz"          # a single issue: its file name
    assert by_n["1"]["files"][2]["label"] == "TPB Vol. 1"          # an edition: its label, the file name beside it
    assert by_n["1"]["files"][2]["file"] == "file-10.cbz"
    assert by_n["5"]["marks"] == {"issue": 0, "tpb": 2, "omnibus": 1}
    assert [f["kind"] for f in by_n["5"]["files"]] == ["tpb", "omnibus", "story_arc"]
    assert by_n["9"]["marks"] == {"issue": 0, "tpb": 0, "omnibus": 1} and not by_n["9"]["repeat"]
    assert all(by_n[str(n)]["repeat"] for n in range(1, 7))   # TPB inside the omnibus: owned twice
    assert cov["stats"]["repeated"] == 6


def test_edition_overlaps_and_full_containment():
    comics = [
        comic(10, "tpb", "1", [rng(1, 6)]),
        comic(11, "tpb", "2", [rng(5, 10)]),
        comic(12, "omnibus", "1", [rng(1, 12)]),
        comic(13, "tpb", "9", [rng(40, 45)]),     # shares nothing
        comic(14, "tpb", "3", []),                 # contents unknown: never contained, never overlapping
        comic(15, "tpb", "1", [rng(1, 6)]),        # a second copy of TPB 1
        comic(3, "issue", "2"),
    ]
    cov = series_coverage("Saga", comics)
    ed = {e["comic_id"]: e for e in cov["editions"]}
    one = ed[10]
    # full containers first, then by the number of shared issues
    assert [(o["comic_id"], o["full"], o["same"], o["ranges"]) for o in one["overlaps"]] == [
        (12, True, False, ["1-6"]), (15, True, True, ["1-6"]), (11, False, False, ["5-6"])]
    assert one["contained_in"] == [12, 15] and one["overlap"] == ["2"]
    assert ed[11]["contained_in"] == [12]
    assert [o["comic_id"] for o in ed[11]["overlaps"]] == [12, 10, 15]
    assert ed[12]["contained_in"] == [] and {o["comic_id"] for o in ed[12]["overlaps"]} == {10, 11, 15}
    assert ed[12]["overlaps"][0]["label"] == "TPB Vol. 1"
    assert ed[13]["overlaps"] == [] and ed[14]["overlaps"] == [] and ed[14]["contained_in"] == []
    assert cov["stats"]["contained"] == 3  # 10, 11, 15 (12 holds them, 13 and 14 share nothing)


def test_another_language_is_no_repeat_and_no_overlap():
    comics = [
        comic(1, "issue", "1", language="en"), comic(2, "issue", "1", language="pl"),
        comic(10, "tpb", "1", [rng(1, 3)], language="pl"),
        comic(11, "omnibus", "1", [rng(1, 6)], language="en"),
        comic(12, "tpb", "2", [rng(4, 6)], language=None),  # unknown language: may be either, so it counts
    ]
    cov = series_coverage("Saga", comics)
    by_n = {e["n"]: e for e in cov["numbers"]}
    # #1: en issue + en omnibus repeat; the pl issue + pl TPB repeat too (each language on its own)
    assert by_n["1"]["marks"] == {"issue": 2, "tpb": 1, "omnibus": 1} and by_n["1"]["repeat"]
    assert [f["language"] for f in by_n["1"]["files"]] == ["en", "pl", "pl", "en"]
    assert by_n["2"]["repeat"] is False  # only the pl TPB and the en omnibus
    assert by_n["4"]["repeat"] is True   # the en omnibus and the TPB of unknown language
    ed = {e["comic_id"]: e for e in cov["editions"]}
    assert ed[10]["overlaps"] == [] and ed[10]["contained_in"] == [] and ed[10]["overlap"] == ["1"]
    assert ed[11]["overlap"] == ["1"] and [o["comic_id"] for o in ed[11]["overlaps"]] == [12]
    assert ed[12]["contained_in"] == [11]
    assert cov["stats"] == {"issue": 0, "collected": 5, "both": 1, "missing": 0, "repeated": 4, "contained": 1}
    # each single issue's "also in" names only editions of its language
    notes = issue_notes(cov, {10: "TPB Vol. 1", 11: "Omnibus Vol. 1"})
    assert notes == {1: ["Omnibus Vol. 1"], 2: ["TPB Vol. 1"]}


def test_two_runs_of_single_issues_in_one_series_are_no_repeat():
    comics = [comic(1, "issue", "5", cv=100), comic(2, "issue", "5", cv=200), comic(3, "issue", "6", cv=100),
              comic(4, "issue", "6")]
    by_n = {e["n"]: e for e in series_coverage("X", comics)["numbers"]}
    assert by_n["5"]["repeat"] is False and by_n["5"]["marks"]["issue"] == 2
    assert by_n["6"]["repeat"] is True  # no ComicVine volume on one of them: it may be the same issue


def test_without_overlaps_only_the_statuses():
    comics = [comic(1, "issue", "1"), comic(10, "tpb", "1", [rng(1, 3)])]
    cov = series_coverage("Saga", comics, overlaps=False)
    assert [e["status"] for e in cov["numbers"]] == ["both", "collected", "collected"]
    assert "marks" not in cov["numbers"][0] and "overlaps" not in cov["editions"][0]


def test_compress():
    assert compress([3, 1, 2, 5, 7.5, 8, 9, 2]) == ["1-3", "5", "7.5", "8-9"]
    assert compress([]) == []


def _entries(cov):
    return [(e["n"], e["status"], e.get("count", 1)) for e in cov["numbers"]]


def test_a_huge_number_makes_no_list_of_everything_below_it():
    """"Example Daily #20230115.cbz" next to "#1", "#2": one entry each, whatever the number is."""
    for big in ("20230115", "999999999999", "10000"):
        cov = series_coverage("Example Daily", [comic(1, "issue", "1"), comic(2, "issue", "3"), comic(3, "issue", big)])
        assert _entries(cov) == [("1", "issue", 1), ("2", "missing", 1), ("3", "issue", 1), (big, "issue", 1)]
        assert cov["stats"]["missing"] == 1 and cov["max"] == "3"
    only = series_coverage("Example Daily", [comic(1, "issue", "20230115"), comic(2, "issue", "20230116")])
    assert [e["n"] for e in only["numbers"]] == ["20230115", "20230116"] and only["stats"]["missing"] == 0
    assert (only["min"], only["max"]) == ("20230115", "20230116")


def test_a_long_gap_is_one_entry_of_the_map():
    cov = series_coverage("Example Weekly", [comic(1, "issue", "1"), comic(2, "issue", "2300"), comic(3, "issue", "2302")])
    assert _entries(cov) == [("1", "issue", 1), ("2–2299", "missing", 2298), ("2300", "issue", 1),
                             ("2301", "missing", 1), ("2302", "issue", 1)]
    assert cov["stats"]["missing"] == 2299 and cov["max"] == "2302"
    short = series_coverage("Example Weekly", [comic(1, "issue", "1"), comic(2, "issue", "102")])
    assert len(short["numbers"]) == 102  # a hundred cells are still cells


def test_one_far_number_of_a_collected_list_stands_alone():
    """A page number read as an issue, or "collecting #1-6 and #1000": nothing is missing in front of it."""
    issues = [comic(n, "issue", str(n)) for n in range(1, 5)]
    cov = series_coverage("Saga", [*issues, comic(10, "tpb", "1", [rng(1, 6), rng(7578, None)])])
    assert [e["n"] for e in cov["numbers"]] == ["1", "2", "3", "4", "5", "6", "7578"]
    assert cov["stats"]["missing"] == 0 and cov["max"] == "6"
    assert cov["numbers"][-1]["collected_in"] == [10]
    # not alone: a range, a file of that number, a number within reach of the others
    for far in (comic(11, "tpb", "2", [rng(500, 505)]), comic(11, "issue", "500")):
        assert series_coverage("Saga", [*issues, far])["stats"]["missing"] == 495
    assert series_coverage("Saga", [*issues, comic(11, "tpb", "2", [rng(290, None)])])["stats"]["missing"] == 285
    many = [comic(n, "issue", str(n)) for n in (150, 160)]
    assert series_coverage("Saga", [*many, comic(11, "tpb", "2", [rng(400, None)])])["stats"]["missing"] == 397
    # a list of single numbers only: the lowest one is the measure
    alone = series_coverage("Saga", [comic(11, "tpb", "2", [rng(3, None), rng(5, None), rng(4000, None)])])
    assert [e["n"] for e in alone["numbers"] if e["status"] != "missing"] == ["3", "5", "4000"]
    assert alone["stats"]["missing"] == 3
    one = series_coverage("Saga", [comic(11, "tpb", "2", [rng(1000, None)])])  # nothing to measure by: #1-999 no gap
    assert [e["n"] for e in one["numbers"]] == ["1000"] and one["stats"]["missing"] == 0


def test_annuals_numbered_by_their_years_miss_no_year():
    cov = series_coverage("Example Hero Annual", [comic(1, "annual", "1995"), comic(2, "annual", "1998")])
    assert _entries(cov) == [("1995", "issue", 1), ("1998", "issue", 1)] and cov["stats"]["missing"] == 0
    cov = series_coverage("Example Hero Annual", [comic(1, "annual", "1"), comic(2, "annual", "3")])
    assert [e["n"] for e in cov["numbers"] if e["status"] == "missing"] == ["2"]
