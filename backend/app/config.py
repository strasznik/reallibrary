"""Static, environment-driven configuration.

Runtime-editable options (ComicVine key, templates, paths...) live in the
database — see ``app.settings_store``. Values here only provide defaults. An empty value counts as not set and an
invalid one is ignored (the rule of ``app.env_values``, which also reads the ports).
"""

import json
import logging
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from . import env_values

APP_NAME = "RealLibrary"
# the project's public repository (sent in the User-Agent of online lookups)
REPO_URL = "https://github.com/strasznik/reallibrary"
APP_AUTHOR = "real"


def _read_version() -> str:
    """Single source of truth: the VERSION file (repo root, or /app in the image)."""
    here = Path(__file__).resolve()
    for candidate in (here.parents[1] / "VERSION", here.parents[2] / "VERSION"):
        if candidate.is_file():
            return candidate.read_text().strip()
    return "0.01"


APP_VERSION = _read_version()


# The reader cache folder chosen in the admin panel (setting "reader_cache_path"); set at start-up and on save,
# so page requests never read the setting from the database.
_reader_override: Path | None = None


def set_reader_override(path: str | Path | None) -> None:
    global _reader_override
    _reader_override = Path(path) if path else None
    _reader_check.update(at=0.0)


# A reader cache folder carries this marker. If the disk behind it disappears, the folder is gone or an
# empty directory is left in its place: no marker -> fall back to <data>/cache (checked at most every 30 s).
READER_MARKER = ".reallibrary-cache"
# markers written under the app's old name keep counting (a cache disk marked before the rename)
LEGACY_MARKERS = {".reallibrary-cache": ".realcomics-cache", ".reallibrary-thumbs": ".realcomics-thumbs"}
_reader_check: dict = {"at": 0.0, "path": None, "ok": True}


def _usable(path: Path, marker: str, check: dict) -> bool:
    import os
    import time

    if check["path"] == path and time.monotonic() - check["at"] < 30:
        return check["ok"]
    try:
        marked = (path / marker).is_file() or (path / LEGACY_MARKERS.get(marker, marker)).is_file()
        ok = path.is_dir() and marked and os.access(path, os.W_OK)
    except OSError:
        ok = False
    if not ok and (check["ok"] or check["path"] != path or not check.get("since")):
        check["since"] = time.time()  # this outage began now: a notice an admin hid for an earlier one shows again
    check.update(at=time.monotonic(), path=path, ok=ok)
    return ok


def _reader_usable(path: Path) -> bool:
    return _usable(path, READER_MARKER, _reader_check)


# Covers and page previews ("covers/", "previews/") have their own disk, chosen apart from the reader cache
# (setting "thumbs_path" or RC_THUMBS_DIR, default <data>/cache). Same marker / fallback scheme as above.
_thumbs_override: Path | None = None
THUMBS_MARKER = ".reallibrary-thumbs"
_thumbs_check: dict = {"at": 0.0, "path": None, "ok": True}


def set_thumbs_override(path: str | Path | None) -> None:
    global _thumbs_override
    _thumbs_override = Path(path) if path else None
    _thumbs_check.update(at=0.0)


def _thumbs_usable(path: Path) -> bool:
    return _usable(path, THUMBS_MARKER, _thumbs_check)


class Config(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RC_", extra="ignore")

    data_dir: Path = Path("/data")
    library_dir: Path = Path("/library")
    # Optional: the Dump inbox and the trash outside the library root (e.g. their own mounts next to it, as in
    # /library with /dump and /trash). Empty = <library_dir>/Dump and <library_dir>/_Trash.
    # Used only on the first start (Dump) or until the trash path is changed in the admin panel.
    dump_dir: Path | None = None
    trash_dir: Path | None = None
    # Optional: where comics are extracted for reading (and page thumbnails), e.g. a separate SSD. Empty =
    # <data_dir>/cache. Covers have their own folder (thumbs_dir). The folder can be emptied at any time.
    reader_cache_dir: Path | None = None
    # Optional: where covers and page previews are kept (built once from the files, so they are moved, never
    # dropped), e.g. an SSD when the data folder is not on one. Empty = <data_dir>/cache.
    thumbs_dir: Path | None = None
    static_dir: Path = Path(__file__).resolve().parent.parent / "static"

    # 0.74: off unless RC_ALLOW_REGISTRATION=true or the switch is saved on in Admin -> Users; the first
    # account (the admin) can always be made
    allow_registration: bool = False
    comicvine_api_key: str = ""
    watch_enabled: bool = True
    # tesseract languages of the indicia OCR; empty = English plus the install language ("eng" or "eng+pol",
    # settings_store.default_ocr_langs)
    ocr_langs: str = ""
    # default of the "Largest upload" setting (Admin -> Settings, in GB); omnibuses can be well over 4 GB
    max_upload_mb: int = Field(default=20480, ge=1)
    # JSON list of {"name", "url" (with {query}), "kind": comic|manga|all}; used until
    # the list is edited in the admin panel. Empty -> built-in defaults.
    search_links: str = ""
    series_plugins: str = ""
    log_level: str = "info"
    # Set to true when the app is served over HTTPS (reverse proxy).
    cookie_secure: bool = False
    session_days: int = Field(default=30, ge=1, le=1_000_000)

    @field_validator("log_level")
    @classmethod
    def _known_level(cls, value: str) -> str:
        if value.strip().upper() not in logging.getLevelNamesMapping():
            raise ValueError("not a log level")
        return value.strip()

    @field_validator("series_plugins")
    @classmethod
    def _plugins(cls, value: str) -> str:
        from .services.series_plugins import parse_plugins

        try:
            parse_plugins(value)
        except ValueError:
            env_values.ignored("RC_SERIES_PLUGINS", "(redacted)", "")
            return ""
        return value

    @field_validator("search_links")
    @classmethod
    def _json_list(cls, value: str) -> str:
        if not isinstance(json.loads(value), list):
            raise ValueError("not a JSON list")
        return value

    @field_validator("*", mode="wrap")  # the last one: it wraps the checks above too
    @classmethod
    def _empty_or_invalid_is_default(cls, value, handler, info):
        default = cls.model_fields[info.field_name].default
        if env_values.is_empty(value):
            return default
        try:
            return handler(value)
        except ValueError:
            env_values.ignored(f"RC_{info.field_name.upper()}", value, default)
            return default

    @property
    def db_path(self) -> Path:
        return self.data_dir / "reallibrary.db"

    @property
    def legacy_db_path(self) -> Path:
        """The database of installs made under the app's old name (RealComics), renamed on start."""
        return self.data_dir / "realcomics.db"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def reader_root(self) -> Path:
        """Extracted comics and the reader's page thumbnails ("extract/", "thumbs/"): the folder chosen in Admin ->
        Settings, else RC_READER_CACHE_DIR, else <data>/cache."""
        preferred = self.reader_cache_preferred
        if preferred is None or preferred == self.cache_dir:
            return self.cache_dir
        return preferred if _reader_usable(preferred) else self.cache_dir

    @property
    def reader_cache_preferred(self) -> Path | None:
        """The chosen reader cache folder, whether or not its disk is there right now."""
        return _reader_override or self.reader_cache_dir

    @property
    def reader_fallback(self) -> bool:
        """The chosen reader cache disk is missing: comics are extracted into <data>/cache meanwhile."""
        preferred = self.reader_cache_preferred
        return preferred is not None and preferred != self.cache_dir and self.reader_root == self.cache_dir

    @property
    def reader_fallback_since(self) -> float | None:
        """When the running app first saw the reader cache disk missing (Unix seconds); None while it is there."""
        return _reader_check.get("since") if self.reader_fallback else None

    @property
    def thumbs_root(self) -> Path:
        """Covers and page previews ("covers/", "previews/"): the folder chosen in Admin -> Settings, else
        RC_THUMBS_DIR, else <data>/cache."""
        preferred = self.thumbs_preferred
        if preferred is None or preferred == self.cache_dir:
            return self.cache_dir
        return preferred if _thumbs_usable(preferred) else self.cache_dir

    @property
    def thumbs_preferred(self) -> Path | None:
        """The chosen thumbnails folder, whether or not its disk is there right now."""
        return _thumbs_override or self.thumbs_dir

    @property
    def thumbs_fallback(self) -> bool:
        """The chosen thumbnails disk is missing: existing covers and previews are not shown (and not rebuilt
        from the library files) until it returns; covers of newly scanned comics go to <data>/cache."""
        preferred = self.thumbs_preferred
        return preferred is not None and preferred != self.cache_dir and self.thumbs_root == self.cache_dir

    @property
    def thumbs_fallback_since(self) -> float | None:
        """When the running app first saw the thumbnails disk missing (Unix seconds); None while it is there."""
        return _thumbs_check.get("since") if self.thumbs_fallback else None

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"


@lru_cache
def get_config() -> Config:
    return Config()
