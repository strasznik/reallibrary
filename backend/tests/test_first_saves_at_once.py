"""The first place in an item saved twice at the same moment (two tabs, two devices, a tap sent twice): both saves
find no row yet. The second one is taken like any later save, it does not end in an error."""

from contextlib import contextmanager

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from app import models
from tests.test_file_safety_0_26 import H
from tests.test_progress_sync import reader  # noqa: F401 (fixture)
from tests.test_reading_places import _article, _audiobook, _podcast, _saved_video, _video
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

PLACES = (models.ReadProgress, models.AudioProgress, models.VideoProgress, models.PodcastProgress, models.ArticleState,
          models.WatchState, models.SyncDeviceProgress)


@contextmanager
def other_first(other):
    """``other`` saves between the moment a save found no row and the moment it writes its own."""
    answers = []

    def before(session, _context, _instances):
        if not answers and any(isinstance(x, PLACES) for x in session.new):
            answers.append(None)  # once; the save inside comes here too
            answers.append(other())

    event.listen(Session, "before_flush", before)
    try:
        yield answers
    finally:
        event.remove(Session, "before_flush", before)
    assert len(answers) == 2 and answers[1].status_code == 200, answers


@pytest.mark.parametrize("item", [_audiobook, _video, _podcast, _saved_video, _article])
def test_players_and_articles(libs, item):  # noqa: F811
    with item(libs) as (client, address, body, place):
        method, path = ("PUT", f"{address}/state") if "/articles/" in address else ("POST", f"{address}/progress")
        client.delete(f"{address}/progress", headers=H)
        with other_first(lambda: client.request(method, path, json=body(300), headers=H)):
            r = client.request(method, path, json=body(400), headers=H)
        assert r.status_code == 200, r.text
        assert place(client.get(address).json())[0] == pytest.approx(400)
        client.delete(f"{address}/progress", headers=H)  # the item is shared with test_reading_places.py


def test_comics(reader):  # noqa: F811
    path = f"/api/comics/{reader.ids['comic']}/progress"
    with other_first(lambda: reader.client.post(path, json={"page": 30}, headers=H)):
        assert reader.save("comic", 31)["page"] == 31
    assert reader.stored("comic")[0] == 31


def test_two_devices_that_both_start_the_comic(reader):  # noqa: F811
    path = f"/api/comics/{reader.ids['comic']}/progress"
    with other_first(lambda: reader.client.post(path, json={"page": 30, "based_on": ""}, headers=H)):
        late = reader.save("comic", 1, based_on="")
    assert late["elsewhere"] and late["page"] == 30  # the reader asks, as for every other save


def test_mark_as_read(reader):  # noqa: F811
    path = f"/api/comics/{reader.ids['comic']}"
    with other_first(lambda: reader.client.post(f"{path}/progress", json={"page": 30}, headers=H)):
        assert reader.client.post(f"{path}/read", json={"completed": True}, headers=H).status_code == 200
    assert reader.stored("comic")[3] is True


def test_e_readers(reader):  # noqa: F811
    def put(share, device):
        return reader.client.put("/kosync/syncs/progress", headers=reader.device, json={
            "document": reader.docs["epub"], "progress": "/body/p[1]", "percentage": share, "device": device,
            "device_id": device})

    with other_first(lambda: put(0.3, "one")):
        r = put(0.5, "two")
    assert r.status_code == 200, r.text
    assert reader.stored("epub")[1] == 0.5
