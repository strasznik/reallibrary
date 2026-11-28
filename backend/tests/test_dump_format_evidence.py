"""A Dump file that is evidently a single issue keeps its format: the library series' most common format (or a
sibling's edit) fills in only when the file itself says nothing. Otherwise a short single issue next to the
series' TPBs is proposed as a TPB, and on accept it is placed like a collected volume: issues of different runs
would be scattered over TPB series instead of splitting into their runs."""

import io
import zipfile
from pathlib import Path

from PIL import Image
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, OrganizeItem, Series
from app.services import organizer
from app.services.formats import COLLECTED, SINGLE, evident_class
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def make_issue(path: Path, pages: int, volume: int | None = None, fmt: str | None = None) -> Path:
    """A CBZ with ``pages`` tiny pages and a ComicInfo.xml (Volume = the run's start year, as in the files that
    hit the bug)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for i in range(pages):
            buf = io.BytesIO()
            Image.new("RGB", (8, 12), (i % 250, 20, 20)).save(buf, "JPEG", comment=f"{path}{i}".encode())
            zf.writestr(f"{i:03d}.jpg", buf.getvalue())
        fields = "".join(f"<{k}>{v}</{k}>" for k, v in (("Volume", volume), ("Format", fmt)) if v)
        zf.writestr("ComicInfo.xml", f"<?xml version='1.0'?><ComicInfo>{fields}</ComicInfo>")
    return path


def _item(db, comic) -> OrganizeItem:
    return db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id))


def test_evident_class_reads_the_files_own_signals():
    # a short issue-numbered file is a single issue, whatever a series says
    assert evident_class("issue", page_count=22, number_kind="issue", filename_hint=None) == SINGLE
    assert evident_class("one_shot", page_count=40, number_kind="none", filename_hint=None) == SINGLE
    # a collected format is never a fallback of detect_format: ComicInfo, the name or the page count said so
    assert evident_class("tpb", page_count=143, number_kind="vol", filename_hint=None) == COLLECTED
    assert evident_class("issue", page_count=22, number_kind="issue", filename_hint="tpb") == COLLECTED
    # no signal of its own: the series may decide
    assert evident_class("issue", page_count=70, number_kind="issue", filename_hint=None) is None  # long "003"
    assert evident_class("issue", page_count=3, number_kind="vol", filename_hint=None) is None  # short "v02"
    assert evident_class("issue", page_count=0, number_kind="issue", filename_hint=None) is None  # not read yet
    assert evident_class("unknown", page_count=22, number_kind="issue", filename_hint=None) is None


def test_single_issues_next_to_library_tpbs_stay_issues_and_split_into_runs(libs):  # noqa: F811
    comics_dir = libs / "Comics" / "Marvel" / "Night Rider"
    dump = libs / "Dump"
    with session_scope() as db:
        tpbs = [import_file(db, make_issue(comics_dir / name, 100, fmt="TPB")) for name in (
            "Night Rider v01 - Unchained (2022).cbz", "Night Rider v02 - Shadow (2023).cbz",
            "Night Rider v01 - Vicious Cycle (2007).cbz")]
        assert {c.format for c in tpbs} == {"tpb"}
        assert len({c.series_id for c in tpbs}) == 2  # two TPB lines of one name (v01 twice)

        old = [import_file(db, make_issue(dump / f"Night Rider {n:03d} (2001) (Digital).cbz", 22, volume=2001))
               for n in (1, 2, 3)]
        new = [import_file(db, make_issue(dump / f"Night Rider {n:03d} (2020) (Digital).cbz", 25, volume=2019))
               for n in (2, 3)]
        items = [organizer.propose(db, c) for c in old + new]
        # before the fix: "tpb", the library series' most common format
        assert [it.format for it in items] == ["issue"] * 5
        # the rest of the series still follows the library: same library, name, publisher folder
        assert {it.series for it in items} == {"Night Rider"}

        for it in items:
            organizer.apply_item(db, it)
        db.flush()
        for c in old + new:
            db.refresh(c)
        assert {c.format for c in old + new} == {"issue"}
        tpb_series = {c.series_id for c in tpbs}
        old_runs = {c.series_id for c in old}
        new_runs = {c.series_id for c in new}
        assert len(old_runs) == 1 and len(new_runs) == 1 and old_runs != new_runs  # one series per run
        assert not (old_runs | new_runs) & tpb_series  # not scattered over the TPB series
        assert db.get(Series, old_runs.pop()).year == 2001
        assert db.get(Series, new_runs.pop()).year == 2019
        # the TPB series keep their own year (a misplaced 2001 issue used to lower it to 2001)
        assert sorted(db.get(Series, s).year for s in tpb_series) == [2007, 2022]


def test_issues_next_to_a_lone_library_omnibus_stay_issues(libs):  # noqa: F811
    """Issues 001..025 next to the series' only library book, an omnibus, became omnibuses."""
    with session_scope() as db:
        omni = import_file(db, make_cbz(libs / "Comics" / "Marvel" / "Night Rider 2099" /
                                        "Night Rider 2099 Omnibus (2024).cbz"))
        assert omni.format == "omnibus"
        issue = import_file(db, make_issue(libs / "Dump" / "Night Rider 2099 001 (1994) (Digital).cbz", 23))
        item = organizer.propose(db, issue)
        assert item.format == "issue" and item.series == "Night Rider 2099"


def test_the_series_fills_in_when_the_file_says_nothing(libs):  # noqa: F811
    with session_scope() as db:
        lib_tpb = import_file(db, make_issue(libs / "Comics" / "Marvel" / "Day Walker" /
                                             "Day Walker v01 (2010).cbz", 100, fmt="TPB"))
        assert lib_tpb.format == "tpb"
        # 70 pages numbered like an issue: a thin TPB or a giant issue, the file cannot tell
        thin = import_file(db, make_issue(libs / "Dump" / "Day Walker 002 (2011).cbz", 70))
        assert thin.format == "issue"
        assert organizer.propose(db, thin).format == "tpb"
        # a short "v03": a volume by its name, too short to say so by pages
        short_vol = import_file(db, make_cbz(libs / "Dump" / "Day Walker v03 (2012).cbz"))
        assert organizer.propose(db, short_vol).format == "tpb"
        # the user's own choice for this comic always stays
        mine = import_file(db, make_issue(libs / "Dump" / "Day Walker 004 (2013).cbz", 70))
        organizer.update_item(db, organizer.propose(db, mine), {"format": "one_shot"})
        assert organizer.propose(db, mine).format == "one_shot"


def test_a_siblings_format_edit_does_not_flip_an_evident_issue_or_tpb(libs):  # noqa: F811
    dump = libs / "Dump"
    with session_scope() as db:
        tpb = import_file(db, make_issue(dump / "Moon Walker v01 (2020).cbz", 100))
        issue = import_file(db, make_issue(dump / "Moon Walker 001 (2020).cbz", 24))
        thin = import_file(db, make_issue(dump / "Moon Walker 002 (2020).cbz", 70))
        thin2 = import_file(db, make_issue(dump / "Moon Walker 003 (2020).cbz", 70))
        t, i, n, m = (organizer.propose(db, c) for c in (tpb, issue, thin, thin2))
        assert (t.format, i.format) == ("tpb", "issue")

        organizer.update_item(db, t, {"format": "omnibus"})
        # 0.27: an edit travels only inside its Dump frame; single issues are a run of their own there, TPBs not
        assert (i.format, n.format, m.format) == ("issue", "issue", "issue")

        organizer.update_item(db, n, {"format": "omnibus"})  # the issues' frame
        assert i.format == "issue"  # 24 pages: not an omnibus because its sibling is one
        assert m.format == "omnibus"  # no signal of its own: follows the edit
        assert organizer.propose(db, issue).format == "issue"  # re-analysis: the edited sibling leads, not here

        organizer.update_item(db, i, {"format": "one_shot"})
        assert t.format == "omnibus"  # the TPB stays collected
        assert db.get(Comic, issue.id).format == "issue"  # the comic itself is only changed on accept
