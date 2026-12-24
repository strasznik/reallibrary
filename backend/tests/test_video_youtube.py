""""Find on YouTube and download subtitles" for video lessons (services/video_youtube.py,
api/video_youtube.py): the YouTube id in a file name (positive and negative cases), search hits ranked by length and
the one within 2 s preselected, nothing downloaded or stored before the owner confirms, the remembered video per lesson
(kept across rescans, changeable, clearable), the author's subtitles first and YouTube's automatic captions as the
fallback ("YT auto", source youtube_auto), the language select with "All available", file names and
VideoSubtitleFile sources, overwrite safety (never an owner's file, never an author file replaced by automatic
captions), per-lesson errors and the stop after repeated network errors, never automatic, admins only. yt-dlp is
replaced by a fake runner: no test reaches YouTube. Made-up names only."""

import itertools
import json
import threading
from pathlib import Path

import pytest
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Job, VideoCourse, VideoSubtitleFile, VideoYoutubeMatch
from app.services import video_youtube as yt
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_videos import _admin, _reader, _row, _scan, _video_lib, videofiles

ID_A = "jNQXAC9IVRw"  # in lesson 1's name, bracket form
ID_B = "dQw4w9WgXcQ"  # in lesson 2's name, dash form
ID_C = "Ab3_dEf-9Gh"  # the search hit of lesson 3 (30 s, like the file)
ID_D = "Zz9yYxXwW1v"  # another search hit (5 minutes)
ID_E = "Qq1rRsStT2u"  # a search hit 1.5 s away
SRT = "1\n00:00:01,000 --> 00:00:02,000\n{text}\n"


def info(vid, *, duration=30, subs=("en",), auto=(), language="en", title=None, channel="Zchannel"):
    return {"id": vid, "title": title or f"Video {vid}", "channel": channel, "duration": duration,
            "language": language,
            "subtitles": {k: [{"ext": "srt", "url": f"https://example.invalid/{vid}/{k}"}] for k in subs},
            "automatic_captions": {k: [{"ext": "vtt", "url": f"https://example.invalid/{vid}/a/{k}"}] for k in auto}}


class FakeYtdlp:
    """Stands in for ``python -m yt_dlp``: answers -J (metadata), ytsearchN: (search) and --load-info-json (subtitle
    files written into -P) from tables; records every call. Never touches the network."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self.videos: dict[str, dict] = {}
        self.errors: dict[str, str] = {}  # video id -> stderr
        self.searches: dict[str, list[dict]] = {}
        self.vtt_only: set[str] = set()

    def __call__(self, args, timeout, should_stop):
        self.calls.append(list(args))
        assert "--skip-download" in args and "--ignore-config" in args
        assert not any(a in args for a in ("-x", "--extract-audio", "-f", "--format")), args
        target = args[-1]
        if "--load-info-json" in args:
            meta = json.loads(Path(args[args.index("--load-info-json") + 1]).read_text())
            folder = Path(args[args.index("-P") + 1])
            table = meta["subtitles"] if "--write-subs" in args else meta["automatic_captions"]
            for key in args[args.index("--sub-langs") + 1].split(","):
                if key in table:
                    if key in self.vtt_only:
                        (folder / f"{meta['id']}.{key}.vtt").write_text(
                            f"WEBVTT\n\n00:01.000 --> 00:02.000 align:start\n<00:00:01.200><c>{key}</c><c> auto</c>\n",
                            encoding="utf-8")
                    else:
                        kind = "author" if "--write-subs" in args else "auto"
                        (folder / f"{meta['id']}.{key}.srt").write_text(SRT.format(text=f"{kind} {key}"), encoding="utf-8")
            return 0, b"", ""
        if target.startswith("ytsearch"):
            query = target.split(":", 1)[1]
            entries = self.searches.get(query, [])
            return 0, json.dumps({"_type": "playlist", "entries": entries}).encode(), ""
        vid = target.rsplit("v=", 1)[-1]
        if vid in self.errors:
            return 1, b"", self.errors[vid]
        if vid in self.videos:
            return 0, json.dumps(self.videos[vid]).encode(), ""
        return 1, b"", f"ERROR: [youtube] {vid}: Video unavailable. This video is not available"

    def kinds(self):
        out = []
        for a in self.calls:
            out.append("download" if "--load-info-json" in a else "search" if a[-1].startswith("ytsearch") else "info")
        return out


@pytest.fixture
def fake(monkeypatch):
    f = FakeYtdlp()
    monkeypatch.setattr(yt, "_runner", f)
    monkeypatch.setattr(yt, "MIN_GAP_S", 0.0)
    monkeypatch.setattr(yt, "RATE_PAUSE_S", 0.0)
    monkeypatch.setattr(jobs, "_put", lambda *a, **kw: None)  # queued jobs stay queued (the tests run them)
    return f


class Ctx:
    job_id = 4343

    def __init__(self):
        self.failed, self.messages = [], []

    def update(self, progress=None, total=None, message=None):
        if message:
            self.messages.append(message)

    def fail_item(self, item_id, error):
        self.failed.append({"id": item_id, "error": error})

    def tally(self, **counts):
        return counts


_COURSES = itertools.count(1)


def _make(libs, title="Zyt Course") -> tuple[int, Path]:  # noqa: F811
    """A course of three lessons (an id in brackets, an id after a dash, none). The test database lives for the whole
    session: every call makes a course of its own (the title's search words stay "Zyt Course ...")."""
    with session_scope() as db:
        lib = _video_lib(db, libs)
        course = Path(lib.path) / f"Zyt Trainer {next(_COURSES)}" / title
        videofiles.make_video(course / f"01 Intro [{ID_A}].mp4")
        videofiles.make_video(course / f"02 Setup-{ID_B}.mp4")
        videofiles.make_video(course / "03 Variables and Loops.mp4")
        _scan(db, lib)
        return _row(db, course).id, course


def _lessons(cid):
    return _admin().get(f"/api/videos/{cid}/youtube").json()["lessons"]


def _run(cid, params=None) -> tuple[str, Ctx]:
    ctx = Ctx()
    with session_scope() as db:
        msg = yt.run(db, ctx, {"course_id": cid, "lessons": None, "language": "", "overwrite": False} | (params or {}))
    return msg, ctx


def _remember(cid, idx, vid):
    with session_scope() as db:
        c = db.get(VideoCourse, cid)
        rel = next(x.rel_path for x in c.lessons if x.idx == idx)
        yt.remember(db, c, rel, vid, title="t", source="search", by="test")
    return rel


def _detail_subs(client, cid, idx):
    d = client.get(f"/api/videos/{cid}").json()
    return next(x for x in d["lessons"] if x["idx"] == idx)["subtitles"]


# --- ids in file names ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name, expected", [
    (f"Title [{ID_B}].mp4", (ID_B, "bracket")),
    (f"Title-{ID_B}.mp4", (ID_B, "dash")),
    (f"{ID_B}.mp4", (ID_B, "stem")),
    (f"01 Intro [{ID_A}].webm", (ID_A, "bracket")),
    ("Talk [a-b_c1d2e3F].mkv", ("a-b_c1d2e3F", "bracket")),
    ("Talk [abcdefghijk].mp4", ("abcdefghijk", "bracket")),  # the bracket form is yt-dlp's default: no word check
    ("Some long title-Ab3_dEf-9Gh.mp4", ("Ab3_dEf-9Gh", "dash")),
    ("Lesson-xYzAbCdEfGh.mp4", ("xYzAbCdEfGh", "dash")),  # no digit, but case mixed inside
])
def test_ids_in_the_usual_ytdlp_forms_are_found(name, expected):
    assert yt.name_id(name) == expected


@pytest.mark.parametrize("name", [
    "Programming.mp4", "Masterclass.mp4", "INTRODUCTIO.mp4", "abcdefghijk.mp4", "Intro-to-Programming.mp4",
    "Hello-Programming.mp4", "01 - Introduction.mp4", "Lesson [abc].mp4", f"Title [{ID_B}] extra.mp4",
    "Lesson 12 - variables.mp4", "my-lesson-01.mp4", "Final_review.mp4", "advanced-sql.mp4", "a-b-c-d-e-f.mp4",
    f"Title [{ID_B}x].mp4", "Course-introduction.mp4",
])
def test_random_eleven_letter_words_are_no_ids(name):
    assert yt.name_id(name) is None


@pytest.mark.parametrize("text, vid", [
    (f"https://www.youtube.com/watch?v={ID_B}", ID_B), (f"https://youtu.be/{ID_B}?t=3", ID_B),
    (f"https://www.youtube.com/watch?feature=share&v={ID_B}&t=1", ID_B), (f"youtube.com/shorts/{ID_B}", ID_B),
    (f"https://m.youtube.com/embed/{ID_B}", ID_B), (f"  {ID_B} ", ID_B), ("https://example.com/watch?v=" + ID_B, None),
    ("not a link", None), (f"https://youtu.be/{ID_B}x", None), ("", None),
    ("https://www.youtube.com/embed/videoseries?list=PLabcdefghijkl", None),
])
def test_links_and_bare_ids(text, vid):
    assert yt.parse_link(text) == vid


def test_name_ids_are_confirmed_by_the_length():
    assert yt.name_confirmed(30, 31, "dash") is True and yt.name_confirmed(30, 40, "bracket") is False
    assert yt.name_confirmed(3600, 3630, "stem") is True  # 1 % of an hour
    assert yt.name_confirmed(0, 30, "bracket") is True and yt.name_confirmed(0, 30, "dash") is None
    assert yt.name_confirmed(0, 0, "bracket") is None


# --- search ranking -------------------------------------------------------------------------------------------------

def _hit(vid, duration, title="x"):
    return {"id": vid, "title": title, "channel": "c", "duration_s": duration, "thumbnail": yt.thumbnail(vid)}


def test_search_hits_are_ranked_by_length_and_the_close_one_preselected():
    hits = [_hit(ID_D, 300), _hit("Aa1aaaaaaaa", 0), _hit(ID_E, 31.5), _hit(ID_C, 30.4), _hit(ID_D, 300),
            _hit("Bb2bbbbbbbb", 45), _hit("Cc3cccccccc", 29), _hit("Dd4dddddddd", 60)]
    top, pick = yt.rank(hits, 30.0)
    assert [h["id"] for h in top] == [ID_C, "Cc3cccccccc", ID_E, "Bb2bbbbbbbb", "Dd4dddddddd"]  # 5, no duplicate
    assert pick == ID_C and top[0]["diff_s"] == pytest.approx(0.4)
    _top, pick = yt.rank([_hit(ID_D, 300), _hit(ID_E, 32.5)], 30.0)
    assert pick is None  # nothing within 2 s: no preselection, the owner chooses
    top, pick = yt.rank([_hit(ID_D, 300), _hit(ID_E, 30)], 0)
    assert pick is None and [h["id"] for h in top] == [ID_D, ID_E]  # the file's length unknown: YouTube's order


def test_search_words():
    assert yt.clean_title(f"03 - Variables [{ID_B}]") == "Variables"
    assert yt.clean_title("1.2 Setup_the_tools") == "Setup the tools"
    assert yt.queries("Zpython Course", "03 Variables and Loops") == ["Zpython Course Variables and Loops",
                                                                      "Variables and Loops"]
    assert yt.queries("Zcourse", "07") == ["Zcourse"]
    assert yt.clean_title(f"02 Setup_it-{ID_B}") == "Setup it" and yt.clean_title(ID_B) == ""
    assert yt.clean_title(f"1. Big_Talk [{ID_A}]") == "Big Talk" and yt.clean_title("x.y Plain") == "x.y Plain"
    assert yt.clean_title("10 Ways to Fail 1080p") == "10 Ways to Fail"  # a number that is part of the title stays


@pytest.mark.parametrize("stderr, kind", [
    ("ERROR: [youtube] x: Private video. Sign in if you've been granted access to this video", "private"),
    ("ERROR: [youtube] x: Video unavailable. This video has been removed by the uploader", "unavailable"),
    ("ERROR: [youtube] x: Sign in to confirm your age. This video may be inappropriate for some users.", "age"),
    ("ERROR: [youtube] x: Sign in to confirm you’re not a bot.", "rate"),
    ("ERROR: Unable to download webpage: HTTP Error 429: Too Many Requests", "rate"),
    ("ERROR: [youtube] x: Unable to download webpage: <urlopen error [Errno -3] Temporary failure in name resolution>",
     "network"),
    ("ERROR: something new from YouTube", "failed"),
])
def test_ytdlp_errors_get_a_clear_reason(stderr, kind):
    err = yt.classify("WARNING: noise\n" + stderr)
    assert err.kind == kind
    assert err.network == (kind in ("rate", "network"))
    if kind == "failed":
        assert str(err) == "yt-dlp failed: something new from YouTube"


# --- which tracks ---------------------------------------------------------------------------------------------------

def test_author_subtitles_first_then_automatic_captions_of_that_language_only():
    meta = info(ID_C, subs=("en-US", "de"), auto=("en-orig", "pl-en", "pl", "en"))
    picks, why = yt.pick_tracks(meta, "en")
    assert [(p.label, p.key, p.source) for p in picks] == [("en", "en-US", "youtube")] and why is None
    picks, _ = yt.pick_tracks(meta, "pl")  # no Polish from the author: YouTube's automatic "pl", never "pl-en"
    assert [(p.label, p.key, p.source) for p in picks] == [("pl", "pl", "youtube_auto")]
    picks, _ = yt.pick_tracks(info(ID_C, subs=(), auto=("en-orig", "en", "de-en")), "en")
    assert [(p.key, p.source) for p in picks] == [("en-orig", "youtube_auto")]
    picks, why = yt.pick_tracks(info(ID_C, subs=("en",), auto=("fr-en",)), "de")
    assert picks == [] and why == yt.NO_SUBS


def test_a_youtube_translation_is_the_last_resort_for_a_chosen_language_only():
    """Author > automatic (spoken language) > machine translation ("pl-en", "YT translation"); the
    translation only for a language the owner chose, never with "Automatic" or "All available"."""
    meta = info(ID_C, subs=("en",), auto=("en-orig", "pl-de", "pl-en", "pl-orig-x"), language="en")
    picks, why = yt.pick_tracks(meta, "pl")  # the translation from the spoken language (en) first
    assert [(p.label, p.key, p.source) for p in picks] == [("pl", "pl-en", "youtube_translated")] and why is None
    picks, _ = yt.pick_tracks(info(ID_C, subs=(), auto=("pl-de", "pl-fr"), language=None), "pl")
    assert [(p.key, p.source) for p in picks] == [("pl-de", "youtube_translated")]  # else the first by name
    # the spoken language unknown: from a language the author uploaded, English first (the test video jNQXAC9IVRw)
    picks, _ = yt.pick_tracks(info(ID_C, subs=("de", "en"), auto=("pl-de", "pl-en"), language=None), "pl")
    assert picks[0].key == "pl-en"
    picks, _ = yt.pick_tracks(info(ID_C, subs=("fr",), auto=("pl-de", "pl-fr"), language=None), "pl")
    assert picks[0].key == "pl-fr"
    # a better source of that language wins: automatic captions spoken in Polish, the author's Polish
    picks, _ = yt.pick_tracks(info(ID_C, subs=(), auto=("pl", "pl-en")), "pl")
    assert [(p.key, p.source) for p in picks] == [("pl", "youtube_auto")]
    picks, _ = yt.pick_tracks(info(ID_C, subs=("pl",), auto=("pl-orig", "pl-en")), "pl")
    assert [(p.key, p.source) for p in picks] == [("pl", "youtube")]
    # never with "Automatic" (the video's language) or "All available"
    only_translations = info(ID_C, subs=(), auto=("pl-en", "de-en"), language="pl")
    assert yt.pick_tracks(only_translations, "") == ([], yt.NO_SUBS)
    assert yt.pick_tracks(only_translations, yt.ALL) == ([], yt.NO_SUBS)
    assert yt.pick_tracks(info(ID_C, subs=(), auto=("de-en",), language=None), "de")[0][0].key == "de-en"


def test_automatic_language_and_all_available():
    meta = info(ID_C, subs=("de", "en-GB", "en", "live_chat"), auto=("en-orig",), language="en-US")
    picks, _ = yt.pick_tracks(meta, "")  # automatic: the video's own language
    assert [(p.label, p.key) for p in picks] == [("en", "en")]
    picks, _ = yt.pick_tracks(meta, yt.ALL)  # every author language; a second English variant keeps its key
    assert [(p.label, p.key, p.source) for p in picks] == [("de", "de", "youtube"), ("en", "en", "youtube"),
                                                           ("en-GB", "en-GB", "youtube")]
    picks, _ = yt.pick_tracks(info(ID_C, subs=(), auto=("fr-orig", "en-fr"), language=None), yt.ALL)
    assert [(p.label, p.source) for p in picks] == [("fr", "youtube_auto")]  # automatic: only the video's language
    picks, why = yt.pick_tracks(info(ID_C, subs=("de", "en"), auto=(), language=None), "")
    assert picks == [] and why == yt.NO_LANGUAGE
    assert yt.base_lang("iw") == "he" and yt.base_lang("pt-BR") == "pt" and yt.video_language(info(ID_C, subs=("iw",), language=None)) == "he"


def test_plan_skip_and_overwrite_rules():
    en_author = yt.Pick("en", "en", yt.SOURCE_AUTHOR)
    en_auto = yt.Pick("en", "en", yt.SOURCE_AUTO)
    owner_file = ("a.en.srt", "en", False, None)
    own_author = ("a.en.srt", "en", True, "youtube")
    own_auto = ("a.en.srt", "en", True, "youtube_auto")
    assert yt.plan([], [en_author], False, "a.mp4") == ([en_author], {"have": 0, "owner": 0})
    assert yt.plan([owner_file], [en_author], False, "a.mp4")[1]["have"] == 1
    assert yt.plan([("a.srt", "", False, None)], [en_author], False, "a.mp4")[0] == [en_author]  # unlabelled: no language
    assert yt.plan([owner_file], [en_author], True, "a.mp4") == ([], {"have": 0, "owner": 1})  # never the owner's
    assert yt.plan([own_auto], [en_author], True, "a.mp4")[0] == [en_author]  # the author's replaces YT auto
    assert yt.plan([own_author], [en_auto], True, "a.mp4") == ([], {"have": 1, "owner": 0})  # never the reverse
    assert yt.plan([("a.en.2.srt", "en.2", False, None)], [en_author], False, "a.mp4")[1]["have"] == 1
    # the third source: author > automatic > translated
    en_tr = yt.Pick("en", "en-de", yt.SOURCE_TRANSLATED)
    own_tr = ("a.en.srt", "en", True, "youtube_translated")
    assert yt.plan([own_tr], [en_auto], True, "a.mp4")[0] == [en_auto]
    assert yt.plan([own_tr], [en_author], True, "a.mp4")[0] == [en_author]
    assert yt.plan([own_auto], [en_tr], True, "a.mp4") == ([], {"have": 1, "owner": 0})
    assert yt.plan([own_author], [en_tr], True, "a.mp4") == ([], {"have": 1, "owner": 0})
    assert yt.plan([own_tr], [en_auto], False, "a.mp4") == ([], {"have": 1, "owner": 0})  # only with "overwrite"
    assert yt.plan([owner_file], [en_tr], True, "a.mp4") == ([], {"have": 0, "owner": 1})


# --- API: lookups, the confirm flow, permissions ----------------------------------------------------------------------

def test_the_lesson_list_reads_names_and_remembered_videos_without_asking_youtube(libs, fake):  # noqa: F811
    cid, _ = _make(libs)
    rows = _lessons(cid)
    assert [r["name_id"]["id"] if r["name_id"] else None for r in rows] == [ID_A, ID_B, None]
    assert [r["name_id"]["form"] for r in rows[:2]] == ["bracket", "dash"] and all(r["match"] is None for r in rows)
    assert fake.calls == []  # privacy: nothing goes to YouTube before the owner presses a button
    d = _admin().get(f"/api/videos/{cid}").json()
    assert d["youtube"] == {"available": True}
    assert "youtube" not in _reader().get(f"/api/videos/{cid}").json()


def test_a_name_id_confirmed_by_the_length_is_preselected_without_a_search(libs, fake):  # noqa: F811
    cid, _ = _make(libs)
    fake.videos[ID_A] = info(ID_A, duration=31)
    rows = _lessons(cid)
    res = _admin().post(f"/api/videos/{cid}/youtube/lookup", json={"idx": 0, "key": rows[0]["key"]}, headers=H).json()
    assert res["preselect"] == ID_A and res["name_id"] == {"id": ID_A, "form": "bracket", "confirmed": True}
    assert [r["id"] for r in res["results"]] == [ID_A] and res["results"][0]["from_name"] is True
    assert res["results"][0]["thumbnail"] == f"https://i.ytimg.com/vi/{ID_A}/mqdefault.jpg"
    assert fake.kinds() == ["info"]
    with session_scope() as db:  # a lookup stores nothing
        assert db.scalars(select(VideoYoutubeMatch).where(VideoYoutubeMatch.course_id == cid)).all() == []


def test_a_name_id_of_another_length_is_not_preselected_and_a_search_follows(libs, fake):  # noqa: F811
    cid, _ = _make(libs)
    fake.videos[ID_B] = info(ID_B, duration=212)
    fake.searches["Zyt Course Setup"] = [{"id": ID_E, "title": "Setup", "channel": "c", "duration": 31.5}]
    rows = _lessons(cid)
    res = _admin().post(f"/api/videos/{cid}/youtube/lookup", json={"idx": 1, "key": rows[1]["key"]}, headers=H).json()
    assert res["name_id"]["confirmed"] is False and res["preselect"] == ID_E
    assert [r["id"] for r in res["results"]] == [ID_B, ID_E] and res["queries"] == ["Zyt Course Setup"]
    # an unavailable video named in the file: the reason is shown, the search goes on
    fake.videos.pop(ID_B)
    res = _admin().post(f"/api/videos/{cid}/youtube/lookup", json={"idx": 1, "key": rows[1]["key"]}, headers=H).json()
    assert res["name_error"] == yt.UNAVAILABLE and res["preselect"] == ID_E


def test_search_by_course_and_lesson_title_then_the_lesson_title_alone(libs, fake):  # noqa: F811
    cid, _ = _make(libs)
    fake.searches["Zyt Course Variables and Loops"] = [{"id": ID_D, "title": "Long", "channel": "c", "duration": 300}]
    fake.searches["Variables and Loops"] = [
        {"id": ID_C, "title": "Variables", "channel": "Zchan", "duration": 30},
        {"id": "Bad id", "title": "no"}, {"id": "Ll1live0000", "duration": 0, "live_status": "is_live"}]
    rows = _lessons(cid)
    res = _admin().post(f"/api/videos/{cid}/youtube/lookup", json={"idx": 2, "key": rows[2]["key"]}, headers=H).json()
    assert res["queries"] == ["Zyt Course Variables and Loops", "Variables and Loops"]
    assert [r["id"] for r in res["results"]] == [ID_C, ID_D] and res["preselect"] == ID_C
    assert res["results"][0] | {"diff_s": 0} == {"id": ID_C, "title": "Variables", "channel": "Zchan", "duration_s": 30.0,
                                                 "thumbnail": yt.thumbnail(ID_C), "url": yt.watch_url(ID_C), "diff_s": 0}
    searches = [a[-1] for a in fake.calls]
    assert searches == ["ytsearch8:Zyt Course Variables and Loops", "ytsearch8:Variables and Loops"]
    assert all(a[-2] == "--" for a in fake.calls)
    # the owner's own words, and a pasted link
    fake.searches["zmy words"] = [{"id": ID_E, "duration": 31}]
    res = _admin().post(f"/api/videos/{cid}/youtube/lookup", json={"idx": 2, "key": rows[2]["key"], "query": "zmy words"},
                        headers=H).json()
    assert res["preselect"] == ID_E and res["queries"] == ["zmy words"]
    fake.videos[ID_D] = info(ID_D, duration=300)
    res = _admin().post(f"/api/videos/{cid}/youtube/lookup",
                        json={"idx": 2, "key": rows[2]["key"], "query": f"https://youtu.be/{ID_D}"}, headers=H).json()
    assert [r["id"] for r in res["results"]] == [ID_D] and res["preselect"] == ID_D


def test_a_rate_limited_lookup_tells_why(libs, fake):  # noqa: F811
    cid, _ = _make(libs)
    fake.errors[ID_A] = "ERROR: Unable to download webpage: HTTP Error 429: Too Many Requests"
    rows = _lessons(cid)
    r = _admin().post(f"/api/videos/{cid}/youtube/lookup", json={"idx": 0, "key": rows[0]["key"]}, headers=H)
    assert r.status_code == 502 and r.json()["detail"] == yt.RATE


def test_matches_are_remembered_changed_cleared_and_kept_across_rescans(libs, fake):  # noqa: F811
    cid, course = _make(libs)
    rows = _lessons(cid)
    a = _admin()
    r = a.put(f"/api/videos/{cid}/youtube/match", json={"idx": 2, "key": rows[2]["key"], "video_id": ID_C,
                                                        "title": "Variables", "channel": "Zchan", "duration_s": 30},
              headers=H)
    assert r.status_code == 200 and r.json()["match"]["id"] == ID_C
    a.put(f"/api/videos/{cid}/youtube/match", json={"idx": 1, "key": rows[1]["key"], "link": f"https://youtu.be/{ID_E}"},
          headers=H)
    a.put(f"/api/videos/{cid}/youtube/match", json={"idx": 0, "key": rows[0]["key"], "video_id": ""}, headers=H)  # none
    assert a.put(f"/api/videos/{cid}/youtube/match", json={"idx": 0, "key": rows[0]["key"], "link": "nope"},
                 headers=H).status_code == 400
    assert a.put(f"/api/videos/{cid}/youtube/match", json={"idx": 0, "key": rows[0]["key"], "video_id": "bad id!"},
                 headers=H).status_code == 400
    # a rescan (a new file, the lessons read again and renumbered) keeps every choice by the lesson's path
    videofiles.make_video(course / "00 Welcome.mp4")
    with session_scope() as db:
        lib = _video_lib(db, libs)
        _scan(db, lib)
    rows = _lessons(cid)
    by_name = {r["name"]: r["match"] for r in rows}
    assert by_name["00 Welcome.mp4"] is None
    assert by_name["03 Variables and Loops.mp4"]["id"] == ID_C and by_name["03 Variables and Loops.mp4"]["source"] == "search"
    assert by_name[f"02 Setup-{ID_B}.mp4"]["id"] == ID_E and by_name[f"02 Setup-{ID_B}.mp4"]["source"] == "link"
    assert by_name[f"01 Intro [{ID_A}].mp4"]["id"] is None  # "no YouTube video", the owner's choice
    lesson = next(r for r in rows if r["name"].startswith("03"))
    assert a.delete(f"/api/videos/{cid}/youtube/match?idx={lesson['idx']}&key={lesson['key']}",
                    headers=H).json()["forgotten"] is True
    assert next(r for r in _lessons(cid) if r["name"].startswith("03"))["match"] is None
    assert fake.calls == []


def test_download_confirms_the_rows_and_queues_one_job(libs, fake):  # noqa: F811
    cid, _ = _make(libs)
    rows = _lessons(cid)
    a = _admin()
    body = {"lessons": [{"idx": 0, "key": rows[0]["key"], "video_id": ID_A, "source": "name", "duration_s": 31},
                        {"idx": 2, "key": rows[2]["key"], "video_id": ID_C, "title": "Variables"}],
            "language": "all", "overwrite": False, "remember": True}
    r = a.post(f"/api/videos/{cid}/youtube/download", json=body, headers=H)
    assert r.status_code == 200, r.text
    with session_scope() as db:
        job = db.get(Job, r.json()["job_id"])
        params = json.loads(job.params_json)
        assert job.type == yt.JOB and job.status == "queued" and jobs.lane_of(job.type) == "media"
        assert params["language"] == "all" and len(params["lessons"]) == 2 and params["overwrite"] is False
        assert {m.video_id: m.source for m in db.scalars(select(VideoYoutubeMatch).where(
            VideoYoutubeMatch.course_id == cid))} == {ID_A: "name", ID_C: "search"}
        assert db.get(VideoCourse, cid).subtitle_language is None  # "all" is never remembered as the course language
    # one subtitle job of a course at a time (Whisper's included)
    assert a.post(f"/api/videos/{cid}/youtube/download", json=body, headers=H).status_code == 409
    assert a.post(f"/api/videos/{cid}/subtitles/generate", json={"mode": "extract", "language": "auto"},
                  headers=H).status_code == 409
    assert a.get(f"/api/videos/{cid}/subtitles/job").json()["active"]["id"] == r.json()["job_id"]
    with session_scope() as db:
        db.get(Job, r.json()["job_id"]).status = "done"
    # a row without a chosen video, a bad language
    assert a.post(f"/api/videos/{cid}/youtube/download", json={"lessons": [{"idx": 1, "key": rows[1]["key"]}]},
                  headers=H).json()["detail"] == yt.NO_MATCH
    assert a.post(f"/api/videos/{cid}/youtube/download", json=body | {"language": "klingon"},
                  headers=H).status_code == 400
    # a row remembered before needs no video id; "Remember for this course" with a language
    r = a.post(f"/api/videos/{cid}/youtube/download", json={"lessons": [{"idx": 2, "key": rows[2]["key"]}],
                                                             "language": "pl", "remember": True}, headers=H)
    assert r.status_code == 200
    with session_scope() as db:
        c = db.get(VideoCourse, cid)
        assert c.subtitle_language == "pl" and "subtitle_language" in json.loads(c.locked_fields_json)
    assert fake.calls == []  # queueing asks YouTube nothing


def test_admins_only(libs, fake):  # noqa: F811
    cid, _ = _make(libs)
    rd = _reader()
    assert rd.get(f"/api/videos/{cid}/youtube").status_code == 403
    assert rd.post(f"/api/videos/{cid}/youtube/lookup", json={"idx": 0}, headers=H).status_code == 403
    assert rd.put(f"/api/videos/{cid}/youtube/match", json={"idx": 0, "video_id": ID_A}, headers=H).status_code == 403
    assert rd.delete(f"/api/videos/{cid}/youtube/match?idx=0", headers=H).status_code == 403
    assert rd.post(f"/api/videos/{cid}/youtube/download", json={"lessons": [{"idx": 0, "video_id": ID_A}]},
                   headers=H).status_code == 403
    assert _admin().post(f"/api/videos/{cid}/youtube/lookup", json={"idx": 0}).status_code == 403  # no CSRF header
    assert fake.calls == []


# --- the job --------------------------------------------------------------------------------------------------------

def test_author_subtitles_are_written_with_their_source(libs, fake):  # noqa: F811
    cid, course = _make(libs)
    rel = _remember(cid, 2, ID_C)
    fake.videos[ID_C] = info(ID_C, subs=("en", "de"), auto=("en-orig",))
    msg, ctx = _run(cid, {"lessons": [rel], "language": "en"})
    assert msg.startswith("YouTube subtitles: 1 from the author, 0 automatic (YT auto)"), msg
    srt = course / "03 Variables and Loops.en.srt"
    assert srt.read_text(encoding="utf-8") == SRT.format(text="author en")
    assert not (course / "03 Variables and Loops.de.srt").exists()
    with session_scope() as db:
        rec = db.scalar(select(VideoSubtitleFile).where(VideoSubtitleFile.course_id == cid))
        assert (rec.rel_path, rec.lang, rec.source, rec.model) == ("03 Variables and Loops.en.srt", "en", "youtube", None)
    assert fake.kinds() == ["info", "download"]
    download = fake.calls[1]
    assert download[download.index("--sub-langs") + 1] == "en" and "--write-subs" in download
    assert "--write-auto-subs" not in download and "--convert-subs" in download
    subs = _detail_subs(_admin(), cid, 2)
    assert [(s["lang"], s["source"], s["yt_auto"], s["yt_translated"]) for s in subs] == [("en", "youtube", False, False)]
    assert list(yt.work_dir().glob("*")) == []  # the working folder is gone


def test_automatic_captions_are_the_fallback_and_labelled_yt_auto(libs, fake):  # noqa: F811
    cid, course = _make(libs)
    rel = _remember(cid, 2, ID_C)
    fake.videos[ID_C] = info(ID_C, subs=("de",), auto=("en-orig", "pl-en"))
    fake.vtt_only.add("en-orig")  # a VTT only: converted by the app, the word-timing tags gone
    msg, _ = _run(cid, {"lessons": [rel], "language": "en"})
    assert msg.startswith("YouTube subtitles: 0 from the author, 1 automatic (YT auto)"), msg
    text = (course / "03 Variables and Loops.en.srt").read_text(encoding="utf-8")
    assert text == "1\n00:00:01,000 --> 00:00:02,000\nen-orig auto\n"
    download = fake.calls[-1]
    assert "--write-auto-subs" in download and download[download.index("--sub-langs") + 1] == "en-orig"
    for client in (_admin(), _reader()):  # every viewer sees the "YT auto" label in the player
        subs = _detail_subs(client, cid, 2)
        assert [(s["lang"], s["yt_auto"]) for s in subs] == [("en", True)]
    # Czech was asked: nothing from the author, no Czech captions, no translation: nothing
    msg, ctx = _run(cid, {"lessons": [rel], "language": "cs"})
    assert ", 1 without subtitles in this language," in msg and ctx.failed == [{"id": rel, "error": yt.NO_SUBS}]


def test_a_translation_is_written_labelled_yt_translation_and_ranked_below_the_others(libs, fake):  # noqa: F811
    cid, course = _make(libs)
    rel = _remember(cid, 2, ID_C)
    target = course / "03 Variables and Loops.pl.srt"
    fake.videos[ID_C] = info(ID_C, subs=("de",), auto=("en-orig", "pl-en"))
    msg, _ = _run(cid, {"lessons": [rel], "language": "pl"})
    assert msg.startswith("YouTube subtitles: 0 from the author, 0 automatic (YT auto), 1 translated (YT translation)"), msg
    assert target.read_text(encoding="utf-8") == SRT.format(text="auto pl-en")
    download = fake.calls[-1]
    assert "--write-auto-subs" in download and download[download.index("--sub-langs") + 1] == "pl-en"
    assert "--write-auto-subs" in fake.calls[-2] and "-J" in fake.calls[-2]  # else yt-dlp lists no translations
    with session_scope() as db:
        rec = db.scalar(select(VideoSubtitleFile).where(VideoSubtitleFile.course_id == cid))
        assert rec.source == "youtube_translated"
    for client in (_admin(), _reader()):  # every viewer sees "YT translation"
        subs = _detail_subs(client, cid, 2)
        assert [(s["lang"], s["yt_auto"], s["yt_translated"]) for s in subs] == [("pl", False, True)]
    # without "overwrite" nothing replaces it; with it, Polish automatic captions (better) do
    fake.videos[ID_C] = info(ID_C, subs=(), auto=("pl", "pl-en"))
    assert ", 1 skipped (they have subtitles)," in _run(cid, {"lessons": [rel], "language": "pl"})[0]
    msg, _ = _run(cid, {"lessons": [rel], "language": "pl", "overwrite": True})
    assert ", 1 automatic (YT auto)," in msg and target.read_text(encoding="utf-8") == SRT.format(text="auto pl")
    # a worse source never replaces a better app-made file, even with "overwrite"
    fake.videos[ID_C] = info(ID_C, subs=(), auto=("pl-en",))
    msg, _ = _run(cid, {"lessons": [rel], "language": "pl", "overwrite": True})
    assert ", 1 skipped (they have subtitles)," in msg and target.read_text(encoding="utf-8") == SRT.format(text="auto pl")
    # the author's Polish replaces the automatic file with "overwrite"; then nothing worse replaces it
    fake.videos[ID_C] = info(ID_C, subs=("pl",), auto=("pl", "pl-en"))
    _run(cid, {"lessons": [rel], "language": "pl", "overwrite": True})
    assert target.read_text(encoding="utf-8") == SRT.format(text="author pl")
    fake.videos[ID_C] = info(ID_C, subs=(), auto=("pl-en",))
    _run(cid, {"lessons": [rel], "language": "pl", "overwrite": True})
    assert target.read_text(encoding="utf-8") == SRT.format(text="author pl")
    # the owner's own file is never replaced by any of them
    target.write_text("mine", encoding="utf-8")
    fake.videos[ID_C] = info(ID_C, subs=("pl",))
    assert "1 kept (your own files)" in _run(cid, {"lessons": [rel], "language": "pl", "overwrite": True})[0]
    assert target.read_text(encoding="utf-8") == "mine"


def test_all_available_languages_and_automatic_language(libs, fake):  # noqa: F811
    cid, course = _make(libs)
    rel = _remember(cid, 2, ID_C)
    fake.videos[ID_C] = info(ID_C, subs=("en", "de", "pt-BR"), auto=("en-orig",), language="de")
    msg, _ = _run(cid, {"lessons": [rel], "language": "all"})
    assert msg.startswith("YouTube subtitles: 1 from the author"), msg
    names = sorted(p.name for p in course.glob("03 *.srt"))
    assert names == ["03 Variables and Loops.de.srt", "03 Variables and Loops.en.srt", "03 Variables and Loops.pt.srt"]
    # automatic = the video's language (de): the lesson has it now, skipped
    msg, _ = _run(cid, {"lessons": [rel], "language": ""})
    assert ", 1 skipped (they have subtitles)," in msg


def test_overwrite_replaces_only_the_apps_own_files(libs, fake):  # noqa: F811
    cid, course = _make(libs)
    rel1 = _remember(cid, 1, ID_B)
    rel2 = _remember(cid, 2, ID_C)
    fake.videos[ID_B] = info(ID_B, subs=("en",))
    fake.videos[ID_C] = info(ID_C, subs=(), auto=("en",))
    owner = course / f"02 Setup-{ID_B}.en.srt"
    owner.write_text("my own subtitles", encoding="utf-8")
    with session_scope() as db:
        _scan(db, _video_lib(db, libs))
    msg, _ = _run(cid, {"lessons": [rel1, rel2], "language": "en"})
    assert msg.startswith("YouTube subtitles: 0 from the author, 1 automatic (YT auto), 0 translated (YT translation), 1 skipped"), msg
    msg, _ = _run(cid, {"lessons": [rel1, rel2], "language": "en", "overwrite": True})
    assert "1 kept (your own files)" in msg and owner.read_text(encoding="utf-8") == "my own subtitles"
    # now the author uploads English: "overwrite" puts the author's in place of the app's own YT auto file
    fake.videos[ID_C] = info(ID_C, subs=("en",), auto=("en",))
    msg, _ = _run(cid, {"lessons": [rel2], "language": "en", "overwrite": True})
    assert msg.startswith("YouTube subtitles: 1 from the author"), msg
    auto_target = course / "03 Variables and Loops.en.srt"
    assert auto_target.read_text(encoding="utf-8") == SRT.format(text="author en")
    with session_scope() as db:
        rec = db.scalar(select(VideoSubtitleFile).where(VideoSubtitleFile.rel_path == "03 Variables and Loops.en.srt"))
        assert rec.source == "youtube"
    # and never the reverse: the author's track gone, automatic captions do not replace the author's file
    fake.videos[ID_C] = info(ID_C, subs=(), auto=("en",))
    msg, _ = _run(cid, {"lessons": [rel2], "language": "en", "overwrite": True})
    assert ", 1 skipped (they have subtitles)," in msg
    assert auto_target.read_text(encoding="utf-8") == SRT.format(text="author en")
    # a generated file the owner edited counts as the owner's
    auto_target.write_text("edited by the owner", encoding="utf-8")
    fake.videos[ID_C] = info(ID_C, subs=("en",))
    msg, _ = _run(cid, {"lessons": [rel2], "language": "en", "overwrite": True})
    assert "1 kept (your own files)" in msg and auto_target.read_text(encoding="utf-8") == "edited by the owner"


def test_per_lesson_errors_and_lessons_without_a_video(libs, fake):  # noqa: F811
    cid, _ = _make(libs)
    rel0 = _remember(cid, 0, ID_A)
    rel1 = _remember(cid, 1, ID_B)
    with session_scope() as db:
        rel2 = next(x.rel_path for x in db.get(VideoCourse, cid).lessons if x.idx == 2)
    fake.errors[ID_A] = "ERROR: [youtube] x: Private video. Sign in if you've been granted access to this video"
    fake.errors[ID_B] = "ERROR: [youtube] x: Sign in to confirm your age. This video may be inappropriate for some users."
    msg, ctx = _run(cid, {"lessons": [rel0, rel1, rel2], "language": "en"})
    assert msg.endswith(", 1 without a chosen video, 2 failed"), msg
    assert ctx.failed == [{"id": rel0, "error": yt.PRIVATE}, {"id": rel1, "error": yt.AGE},
                          {"id": rel2, "error": yt.NO_MATCH}]


def test_repeated_network_errors_stop_the_job(libs, fake):  # noqa: F811
    cid, course = _make(libs, "Zyt Net")
    for n in range(4, 7):
        videofiles.make_video(course / f"0{n} More {n}.mp4")
    with session_scope() as db:
        _scan(db, _video_lib(db, libs))
        rels = [x.rel_path for x in db.get(VideoCourse, cid).lessons]
    ids = ["Nn1aaaaaaaa", "Nn2bbbbbbbb", "Nn3cccccccc", "Nn4dddddddd", "Nn5eeeeeeee", "Nn6ffffffff"]
    for i, vid in enumerate(ids):
        _remember(cid, i, vid)
    fake.videos[ids[0]] = info(ids[0], subs=("en",))
    fake.errors[ids[1]] = "ERROR: Unable to download webpage: <urlopen error timed out>"
    fake.videos[ids[2]] = info(ids[2], subs=("en",))  # a success in between resets the count
    for vid in ids[3:]:
        fake.errors[vid] = "ERROR: Unable to download webpage: HTTP Error 429: Too Many Requests"
    msg, ctx = _run(cid, {"lessons": rels, "language": "en"})
    assert msg.startswith(f"Stopped: {yt.RATE} (YouTube subtitles: 2 from the author"), msg
    assert [f["id"] for f in ctx.failed] == [rels[1], rels[3], rels[4], rels[5]]
    assert len([k for k in fake.kinds() if k == "info"]) == 6


def test_the_job_steps_aside_on_an_application_stop(libs, fake, monkeypatch):  # noqa: F811
    cid, _ = _make(libs)
    rels = [_remember(cid, 0, ID_A), _remember(cid, 2, ID_C)]

    def stopping_runner(args, timeout, should_stop):
        jobs._stop.set()
        assert should_stop()
        raise yt.Stopped()

    monkeypatch.setattr(yt, "_runner", stopping_runner)
    ctx = jobs.JobContext(987655, yt.JOB, jobs.TIER_OWNER)
    jobs._stop.clear()
    try:
        with session_scope() as db, pytest.raises(jobs.JobYielded) as exc:
            yt.run(db, ctx, {"course_id": cid, "lessons": rels, "language": "en", "overwrite": False})
    finally:
        jobs._stop.clear()
        jobs._live.pop(987655, None)
    assert exc.value.params[jobs.REST_IDS] == rels and exc.value.message == jobs.PAUSED_STOP


def test_job_rules_and_retry_preflight(libs, fake):  # noqa: F811
    from app.services import retry

    assert yt.JOB in jobs.MEDIA_LANE and jobs.lane_of(yt.JOB) == "media" and yt.JOB in jobs.HANDLERS
    assert yt.JOB in jobs.JOB_LABELS and yt.JOB not in jobs.AUTO_RESUME and yt.JOB not in jobs.FILE_CHANGING
    cid, _ = _make(libs)
    rel = _remember(cid, 2, ID_C)
    with session_scope() as db:
        job = Job(type=yt.JOB, status="failed", params_json=json.dumps({"course_id": cid, "lessons": [rel, "gone.mp4"],
                                                                        "language": "en", "overwrite": False}))
        db.add(job)
        db.flush()
        out = retry.preflight(db, job)
    assert out["params"]["lessons"] == [rel] and out["items"] == 1


def test_lookups_and_downloads_never_run_on_their_own(libs, fake, monkeypatch):  # noqa: F811
    """Only on request. A scan, a rescan, a page view and the course list ask YouTube nothing and queue nothing
    (the code-level guard: tests/test_video_subtitles.py, the never-automatic test)."""
    queued = []
    real = jobs.enqueue
    monkeypatch.setattr(jobs, "enqueue", lambda t, p=None, **kw: queued.append(t) or real(t, p, **kw))
    cid, _ = _make(libs)
    _remember(cid, 2, ID_C)
    with session_scope() as db:
        _scan(db, _video_lib(db, libs))
        jobs._follow_up(db, changed=True)
    _admin().get(f"/api/videos/{cid}")
    _admin().get("/api/videos")
    _lessons(cid)
    assert yt.JOB not in queued and fake.calls == []


def test_the_ytdlp_module_runs_as_a_subprocess_without_the_network():
    """The pinned yt-dlp is installed and runs as ``python -m yt_dlp`` (``--version``: no request).

    The pin is read from requirements.in, so a dependency update only has to change it there."""
    code, out, _err = yt._subprocess(["--version"], 60, None)
    assert code == 0 and out.decode().strip() == yt.version()
    requirements = (Path(__file__).resolve().parents[1] / "requirements.in").read_text(encoding="utf-8")
    pins = [line.split("#", 1)[0].split("==", 1)[1].strip() for line in requirements.splitlines()
            if line.startswith("yt-dlp") and "==" in line]
    assert len(pins) == 1, "requirements.in pins yt-dlp exactly once"
    assert yt.version() == pins[0]


def test_one_ytdlp_run_at_a_time(fake, monkeypatch):
    """A request waits for a running yt-dlp (the job's) at most BUSY_WAIT_S, then "busy"."""
    monkeypatch.setattr(yt, "BUSY_WAIT_S", 0.1)
    yt._lock.acquire()
    try:
        with pytest.raises(yt.YoutubeError) as exc:
            yt.search("anything", wait=0.1)
    finally:
        yt._lock.release()
    assert exc.value.kind == "busy" and fake.calls == []
    done = threading.Event()
    threading.Thread(target=lambda: (yt.search("zq"), done.set()), daemon=True).start()
    assert done.wait(10)
