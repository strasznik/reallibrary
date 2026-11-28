"""0.74, security hardening: the M3U playlist's ``origin`` query parameter counts only for the request's own host,
so a crafted link cannot hand its signed (30-day) stream addresses to another host."""

import pytest

from tests.test_audiobooks import _library_book, _reader
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


def _first_url(client, aid, origin, host=None):
    from urllib.parse import quote

    headers = {"host": host} if host else {}
    res = client.get(f"/api/audiobooks/{aid}/playlist.m3u?origin={quote(origin, safe='')}", headers=headers)
    assert res.status_code == 200
    return res.text.splitlines()[3]


@pytest.mark.parametrize("origin", [
    "https://evil.example",
    "https://a@evil.example",
    "https://testserver@evil.example",
    "https://testserver:x@evil.example",
    "https://evil.example#@testserver",
    "https://testserver.evil.example",
    "https://evil.example/?testserver",
    "https://evil.example\\@testserver",
    "javascript://testserver/%0aalert(1)",
    "ftp://testserver",
    "//evil.example",
    "https:evil.example",
    "http://testserver/listen",
    "http://evil.example:80",
])
def test_an_origin_for_another_host_never_gets_the_tokens(libs, origin):  # noqa: F811
    aid = _library_book(libs, "Zsec4 Book")
    url = _first_url(_reader(), aid, origin)
    assert url.startswith("http://testserver/api/listen/"), url
    assert "evil" not in url


def test_the_page_address_of_this_host_is_kept(libs):  # noqa: F811
    aid = _library_book(libs, "Zsec4 Book")
    reader = _reader()
    # opened through the https proxy name (the reverse proxy passes the Host on): https links on that name
    url = _first_url(reader, aid, "https://library.example.org", host="library.example.org")
    assert url.startswith("https://library.example.org/api/listen/")
    assert _first_url(reader, aid, "HTTPS://Library.Example.org/", host="library.example.org"
                      ).startswith("https://library.example.org/api/listen/")
    # opened directly on the LAN
    assert _first_url(reader, aid, "http://192.168.1.23:8080", host="192.168.1.23:8080"
                      ).startswith("http://192.168.1.23:8080/api/listen/")
    assert _first_url(reader, aid, "https://lib.example:443", host="lib.example").startswith("https://lib.example:443/")
