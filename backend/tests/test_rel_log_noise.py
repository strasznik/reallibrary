"""The watchfiles "N changes detected" INFO line per raw batch stays out of the log (thousands of lines a
day next to a few useful ones); its warnings still come through."""

import logging


def test_watchfiles_info_lines_stay_out_of_the_log(monkeypatch):
    from app import logs

    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    monkeypatch.setattr(logs, "_installed", False)  # install once more in this test (it runs once per process)
    logging.getLogger("watchfiles").setLevel(logging.NOTSET)
    try:
        logs.install("info")
        main = logging.getLogger("watchfiles.main")
        assert not main.isEnabledFor(logging.INFO)
        assert main.isEnabledFor(logging.WARNING)
        assert logging.getLogger("app.watcher").isEnabledFor(logging.INFO)  # the app's own watcher lines stay
    finally:  # the handlers it added go again (the rest of the session logs as before)
        for h in root.handlers[:]:
            if h not in handlers:
                root.removeHandler(h)
                h.close()
        root.setLevel(level)
