"""What the names of course files and folders say (services/video_names.py): the author and title of a Dump course,
chapters, the order of lessons, lesson titles, YouTube ids. Tables of invented names, with the names that must stay."""

import json
import unicodedata

import pytest

from app.services import data_lists, video_names as vn

ID_A, ID_B = "a1B2c3D4e5F", "Zz9_Yy-8Xx7"


# --- author and title -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name, expected", [
    # a platform is an author, wherever it stands, never the title
    ("Udemy - Container Deep Dive", ("Udemy", "Container Deep Dive")),
    ("Container Deep Dive - Udemy", ("Udemy", "Container Deep Dive")),
    ("[Pluralsight] Cloud Networking", ("Pluralsight", "Cloud Networking")),
    ("TTC Video - The Clever Brain", ("The Great Courses", "The Clever Brain")),
    ("Udemy.The.Complete.Container.Course", ("Udemy", "The Complete Container Course")),
    ("Udemy.Cloud.Basics.2024.TUTORiAL-GRP", ("Udemy", "Cloud Basics 2024")),
    ("strefa_kursow_Fotografia_od_podstaw", ("Strefa Kursów", "Fotografia od podstaw")),
    ("[site-of-free-courses.com] LinkedIn Learning - Git Essentials", ("LinkedIn Learning", "Git Essentials")),
    # a person there is evidence for
    ("Adam Zorn - Kontenery od podstaw", ("Adam Zorn", "Kontenery od podstaw")),
    ("Kontenery od podstaw - Adam Zorn", ("Adam Zorn", "Kontenery od podstaw")),
    ("Oil Painting - J. K. Zornfield", ("J. K. Zornfield", "Oil Painting")),
    ("Container Mastery - Ola Zornicka", ("Ola Zornicka", "Container Mastery")),  # the left side is a course title
    ("[Zed Channel] Riffs for Everyone", ("Zed Channel", "Riffs for Everyone")),
    # no evidence: no author, the whole name is the title
    ("Quiet Power - Lessons From Silence", ("", "Quiet Power - Lessons From Silence")),
    ("The Clever Brain - How Thoughts Arise", ("", "The Clever Brain - How Thoughts Arise")),
    ("Terraform - Complete Guide", ("", "Terraform - Complete Guide")),
    ("Kontenery od podstaw", ("", "Kontenery od podstaw")),
    ("[FreeCourseSite.com] Python Bootcamp", ("", "Python Bootcamp")),
    ("[ENG] Python Bootcamp", ("", "Python Bootcamp")),
    ("Learning Udemy Tricks", ("", "Learning Udemy Tricks")),
    # the end a download adds
    (f"How Browsers Work-{ID_A}", ("", "How Browsers Work")),
    ("Cloud Basics (1080p H.264-AAC)", ("", "Cloud Basics")),
    ("Why is the sky blue？ ｜ Zed Talks", ("", "Why is the sky blue? | Zed Talks")),
])
def test_author_and_title_of_a_dump_course(name, expected):
    assert vn.dump_name_hints(name) == expected


def test_authors_of_the_library_are_evidence():
    assert vn.dump_name_hints("Ink Drawing - Zurab Qilong") == ("", "Ink Drawing - Zurab Qilong")
    known = vn.known_authors(["Zurab Qilong", "Zed Channel", None], {"mira zornfield"})
    assert vn.dump_name_hints("Ink Drawing - Zurab Qilong", known) == ("Zurab Qilong", "Ink Drawing")
    assert vn.dump_name_hints("Mira Zornfield - Quiet Power", known) == ("Mira Zornfield", "Quiet Power")
    assert vn.dump_name_hints("Zed Channel - Quiet Power", known) == ("Zed Channel", "Quiet Power")


# --- YouTube ids and other ends of a name -----------------------------------------------------------------------------

@pytest.mark.parametrize("text, is_id", [
    (ID_A, True), (ID_B, True), ("xYzAbCdEfGh", True), ("-_a1B2c3D4e", True),
    ("Programming", False), ("INTRODUCTIO", False), ("o-the-cours", False), ("MasterClass", False),
    ("Kubernetes1", False), ("PowerShell7", False), ("hello-world", False), ("CVE-2024-10", False),
    ("2024-Update", False), ("Lesson-10-A", False), ("DevOps-Days", False), ("12345678901", False), ("short", False),
])
def test_ids_are_told_from_words(text, is_id):
    assert vn.id_like(text) is is_id


@pytest.mark.parametrize("name, expected", [
    (f"Topic-{ID_A}", "Topic"), (f"Topic [{ID_B}]", "Topic"), (f"Topic ({ID_A})", "Topic"),
    (f"Topic [{ID_A}] (1)", "Topic"), (f"Topic [{ID_A}].en", "Topic"), (f"Topic-{ID_A} - 1280x720 240K", "Topic"),
    ("Topic - 1920x1080 745K", "Topic"), ("Topic (1080p H.264-AAC)", "Topic"), ("Topic.720p.WEB-DL.x264", "Topic"),
    ("Topic - to be continued... - 720p", "Topic - to be continued..."),
    # what belongs to the title stays
    ("Topic [Programming]", "Topic [Programming]"), ("Topic (Kubernetes1)", "Topic (Kubernetes1)"),
    ("Intro-to-Programming", "Intro-to-Programming"), ("The year 1984", "The year 1984"), ("Learn 4K", "Learn 4K"),
    ("1080p", "1080p"), (ID_A, ID_A), ("Render at 30fps", "Render at 30fps"), ("HD 189733", "HD 189733"),
])
def test_the_end_a_download_adds_is_taken_off(name, expected):
    assert vn.strip_tail(name) == expected


@pytest.mark.parametrize("title, expected", [
    ("01 - Intro", "Intro"), ("01 Intro", "Intro"), ("3. Setup", "Setup"), ("1.2 Tools", "Tools"), ("12) End", "End"),
    ("03 - 2. Loops", "Loops"), ("07", ""), ("1.2", ""),
    ("100 days of code", "100 days of code"), ("3D modelling", "3D modelling"), ("10x faster", "10x faster"),
    ("3-D printing", "3-D printing"), ("7 Habits", "7 Habits"), ("2001 A Space Odyssey", "2001 A Space Odyssey"),
    ("01.05A Deploying", "Deploying"), ("04b. More", "More"), ("0x Exploit", "0x Exploit"), ("0day attacks", "0day attacks"),
])
def test_only_a_number_that_orders_a_title_is_taken_off(title, expected):
    assert vn.without_order_number(title) == expected


# --- chapters ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("names, expected", [
    (["01 - Basics", "02 - Tools"], True), (["1. Setup", "2. Run", "10. End"], True), (["01 - Start"], True),
    (["Section 1", "Section 2"], True), (["Moduł 1", "Moduł 2"], True), (["CZĘŚĆ 1", "Część 2"], True),
    (["Kapitel 1", "Kapitel 2"], True), (["Leçon 1", "Leçon 2"], True), (["Módulo 1", "Módulo 2"], True),
    (["Глава 1", "Глава 2"], True), (["Disc 1", "Disc 2"], True), (["Season 1"], True), (["Part IV", "Part V"], True),
    (["1 Start", "2 Middle", "3 End"], True), (["Week 1", "Week 2", "Bonus"], True), (["[1] A", "[2] B"], True),
    (["10 Things to Know"], False), (["7 Habits", "100 Days of Code"], False), (["3D Modelling"], False),
    (["5G Networks", "Wi-Fi"], False), (["2022", "2023"], False), (["Docker", "Kubernetes"], False),
    (["30 Days of Yoga", "Pilates"], False), (["Tagebuch 1"], False), (["Dayton 500"], False), ([], False),
])
def test_chapters_are_told_from_course_titles(names, expected):
    assert vn.are_chapters(names) is expected


def test_chapter_order_by_value_and_roman_numerals():
    def order(*names):
        places = vn.chapter_order(names)
        return sorted(names, key=places.get)

    assert order("10. End", "2. Run", "1. Setup") == ["1. Setup", "2. Run", "10. End"]
    assert order("IX. Nine", "V. Five", "X. Ten", "I. One") == ["I. One", "V. Five", "IX. Nine", "X. Ten"]
    assert order("I Robot", "Apple", "Zed") == ["Apple", "I Robot", "Zed"]  # one Roman-looking name proves nothing


# --- lesson order -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("names", [
    ["Riffs.mp4", "Riffs 2.mp4", "Riffs 3.mp4", "Riffs 10.mp4"],
    ["Licks.m4v", "Licks-2.m4v", "Licks-3.m4v"],
    ["1.mp4", "1.1.mp4", "1.2.mp4", "2.mp4"],
    ["1.9 i.mp4", "1.10 j.mp4", "2.1 k.mp4"],
    ["01 a/2.mp4", "01 a/10.mp4", "02 b/1.mp4"],
    ["01 Intro.mp4", "01 Intro (2).mp4", "02 Go.mp4"],
])
def test_names_are_ordered_by_their_numbers_and_the_file_type_last(names):
    assert sorted(reversed(names), key=vn.order_key) == names


@pytest.mark.parametrize("name, numbered", [
    ("01 Intro", True), ("Lesson 3 - Pods", True), ("s01e02", True), ("Part 2 - 1280x720", True),
    ("Intro 720p x264 60fps 2023", False), ("Setup", False), ("Setup (1)", False), ("Setup [2]", False),
    ("Setup - Copy", False), (f"Setup [{ID_A}]", False), (f"Setup-{ID_A}", False), ("qzxw - 1280x720 240K[2]", False),
])
def test_which_numbers_order_lessons(name, numbered):
    assert vn.has_lesson_number(name) is numbered


def test_a_number_in_a_folder_inside_the_chapter_counts():
    assert not vn.by_date(["Lesson 1/video", "Lesson 2/video"])
    assert vn.by_date(["alpha/video", "beta/video"]) and not vn.by_date(["alone"])


# --- lesson titles ----------------------------------------------------------------------------------------------------

def _titles(*names, chapter=0, seconds=0.0):
    return vn.lesson_titles([(chapter, f"{n}.mp4", seconds) for n in names])


def test_lesson_titles_without_what_a_download_adds():
    assert _titles("01 - Intro - Zed Academy - 1920x1080 745K", "02 - Pods – Zed Academy - 1920x1080 1213K",
                   "03 - Services - Zed Academy - 1280x720 240K") == ["01 - Intro", "02 - Pods", "03 - Services"]
    assert _titles("Zed Conf 2030： Ann Zorn - Talk？", "Zed Conf 2030： Ola Zorn - Other",
                   "Zed Conf 2030： Jan Zorn - Third") == ["Ann Zorn - Talk?", "Ola Zorn - Other", "Jan Zorn - Third"]
    assert _titles("01.Example.Course.Basics", "Plain_name") == ["01. Example Course Basics", "Plain name"]
    assert _titles(f"Topic-{ID_A}") == ["Topic"]
    # an id may hold an underscore
    assert _titles(f"01 Topic-{ID_B}", f"02_Other_thing [{ID_B}]", "03_Third_720p") == ["01 Topic", "02 Other thing", "03 Third"]


def test_the_length_a_site_writes_into_a_name():
    assert _titles("Topic (12 34)", seconds=754.0) == ["Topic"]
    assert _titles("Topic (12 34)", seconds=100.0) == ["Topic (12 34)"]  # not this file's length
    assert _titles("Topic (12 34)") == ["Topic (12 34)"]


def test_lesson_titles_never_lose_what_tells_lessons_apart():
    # a counter behind the part taken off stays; two sources of one lesson keep their whole names
    assert _titles("Topic - 1920x1080 700K", "Topic - 1920x1080 700K 2") == ["Topic", "Topic (2)"]
    assert _titles("Topic - 1920x1080 700K", "Topic - 1920x1080 700K_2") == ["Topic", "Topic (2)"]
    assert _titles("Talk - 1280x720 240K", "Talk - 1920x1080 900K") == ["Talk - 1280x720 240K", "Talk - 1920x1080 900K"]
    # a shared part that numbers the lessons, or that only two lessons share, stays
    assert _titles("Orbit - Part 1", "Rover - Part 1", "Probe - Part 1") == ["Orbit - Part 1", "Rover - Part 1",
                                                                          "Probe - Part 1"]
    assert _titles("Orbit - Zed", "Rover - Zed") == ["Orbit - Zed", "Rover - Zed"]
    # never empty: a name that is only the shared part or only technical
    assert _titles("1080p", "720p") == ["1080p", "720p"]
    assert _titles("01 - Zed Academy", "02 - Zed Academy", "03 - Zed Academy") == ["01 - Zed Academy", "02 - Zed Academy",
                                                                                   "03 - Zed Academy"]


def test_lessons_called_the_same_take_their_folders_name():
    assert vn.lesson_titles([(0, "01 Intro/video.mp4", 0), (0, "02 Pods/video.mp4", 0)]) == ["01 Intro", "02 Pods"]


def test_other_scripts_and_decomposed_names():
    assert _titles("第1回：はじめに") == ["第1回：はじめに"]  # the full-width sign is the text's own
    assert _titles(unicodedata.normalize("NFD", "Cześć")) == ["Cześć"]  # a name copied from a Mac
    assert vn.fold("Część Łódź") == "czesc lodz" and vn.fold("Модуль й") == "модуль й"


def test_long_names_take_no_time():
    import time

    started = time.process_time()
    name = "01 - " + "a.b-c " * 5000 + "[" * 5000
    vn.lesson_titles([(0, f"{i} {name}", 0) for i in range(20)])
    vn.dump_name_hints(name)
    vn.are_chapters([name] * 200)
    assert time.process_time() - started < 5


# --- the word list ----------------------------------------------------------------------------------------------------

def test_the_shipped_words_are_checked():
    good = json.loads((data_lists.DATA_DIR / "video_words.json").read_text(encoding="utf-8"))
    words = vn.parse_words(good)
    assert words.platforms["udemy"] == "Udemy" and words.languages["polski"] == "pl" and "subs" in words.subtitle_folders
    for change in ({"platforms": []}, {"platforms": [{"name": "Udemy"}, {"name": "udemy"}]}, {"platforms": ["Udemy"]},
                   {"chapter_words": ["Rozdział"]}, {"chapter_words": ["day", "day"]}, {"extras_folders": []},
                   {"languages": {"polski": "polish"}}):
        with pytest.raises(ValueError):
            vn.parse_words(good | change)
