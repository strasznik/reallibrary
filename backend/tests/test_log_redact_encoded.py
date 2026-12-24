"""Secrets in request addresses stay masked in the log when the client percent-encodes the address: uvicorn's access
log shows the raw request target (since 0.55), while the router matches the decoded path."""

import logging

from app.logs import RedactFilter, redact


def test_an_encoded_slash_does_not_hide_an_opds_key():
    out = redact('GET /opds%2Fkey/abcdefsecret123/catalog HTTP/1.1" 401')
    assert "abcdefsecret123" not in out and "/opds/key/***/catalog" in out


def test_the_other_spelling_of_the_opds_address_is_masked_too():
    for target in ("/odps/key/abcdefsecret123/", "/odps%2Fkey/abcdefsecret123/recent", "/od%70s/key/abcdefsecret123"):
        assert "abcdefsecret123" not in redact(f'GET {target} HTTP/1.1" 301'), target


def test_encoded_letters_do_not_hide_signed_addresses():
    for target, secret in (("/api/listen%2Ftok3nsecret/1/0/a.mp3", "tok3nsecret"),
                           ("/op%64s/key/k3ysecret/", "k3ysecret"),
                           ("/api/wlater/w%61tchsecret/video.mp4", "tchsecret"),
                           ("/api%2Fpcast%2Fp0dsecret%2F1", "p0dsecret")):
        assert secret not in redact(f'GET {target} HTTP/1.1" 200'), target


def test_plain_encoded_addresses_are_logged_as_sent():
    line = 'GET /api/listen/abc.def/34/0/01%20Track.mp3 HTTP/1.1" 206'
    assert redact(line) == 'GET /api/listen/***/34/0/01%20Track.mp3 HTTP/1.1" 206'
    assert redact('GET /library/1?q=caf%C3%A9 HTTP/1.1" 200') == 'GET /library/1?q=caf%C3%A9 HTTP/1.1" 200'


def test_the_access_log_record_is_masked():
    record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                               ("1.2.3.4:5", "GET", "/opds%2Fkey/abcdefsecret123/", "1.1", 401), None)
    RedactFilter().filter(record)
    assert "abcdefsecret123" not in record.getMessage()


def _failed(text):
    try:
        raise RuntimeError(text)
    except RuntimeError:
        import sys

        return sys.exc_info()


def test_a_traceback_is_masked_in_every_handler():
    from app import logs

    line = "Cannot reach https://catalogue.example/api/issues/?api_key=k3ysecret&format=json"
    for cached in (False, True):  # another handler may have formatted (and kept) the traceback already
        record = logging.LogRecord("app", logging.ERROR, __file__, 1, "Failed: %s", (RuntimeError(line),), _failed(line))
        if cached:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        RedactFilter().filter(record)
        text = logging.Formatter("%(message)s").format(record)
        assert "k3ysecret" not in text and text.count("api_key=***&format=json") >= 2
        assert "Traceback" in text and "RuntimeError" in text
        logs._BUFFER.clear()
        logs._BufferHandler().emit(record)
        assert "k3ysecret" not in logs._BUFFER[-1]["message"] and "Traceback" in logs._BUFFER[-1]["message"]


def test_other_arguments_stay_the_objects_they_are():
    error = ValueError("no address in here")
    record = logging.LogRecord("app", logging.INFO, __file__, 1, "%d of %s: %s", (3, None, error), None)
    RedactFilter().filter(record)
    assert record.args == (3, None, error) and record.exc_text is None
