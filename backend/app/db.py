import functools
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from starlette.requests import HTTPConnection

from .config import get_config


class Base(DeclarativeBase):
    pass


_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def _set_sqlite_pragmas(dbapi_conn, _record) -> None:
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA busy_timeout=30000")
    cur.close()
    from .services.sort_names import sql_sort_key

    # names in the reader's alphabet (ORDER BY), services/sort_names.py
    dbapi_conn.create_function("rl_sort", 2, sql_sort_key, deterministic=True)


def _adopt_legacy_db(cfg) -> None:
    """An install made as RealComics keeps its database: realcomics.db (with its -wal/-shm journals) is renamed
    to reallibrary.db once, before the engine opens it. Nothing happens when the new file exists already."""
    old, new = cfg.legacy_db_path, cfg.db_path
    if new.exists() or not old.exists():
        return
    for suffix in ("", "-wal", "-shm"):
        src = old.with_name(old.name + suffix)
        if src.exists():
            src.rename(new.with_name(new.name + suffix))
    logging.getLogger("reallibrary").info("Database renamed: %s -> %s", old.name, new.name)


def init_engine() -> Engine:
    global _engine, _SessionLocal
    cfg = get_config()
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    _adopt_legacy_db(cfg)
    _engine = create_engine(
        f"sqlite:///{cfg.db_path}",
        connect_args={"check_same_thread": False, "timeout": 30},
        pool_pre_ping=True,
        # a request holds one while its route runs (at most 40 at once, the server's worker threads), a job lane one or
        # two: nobody waits for a connection. The ones above ``pool_size`` are closed after use
        pool_size=10, max_overflow=50,
    )
    event.listen(_engine, "connect", _set_sqlite_pragmas)
    _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def get_engine() -> Engine:
    if _engine is None:
        return init_engine()
    return _engine


def create_schema() -> None:
    from . import migrations, models  # noqa: F401  (register mappers)

    Base.metadata.create_all(get_engine())
    migrations.run(get_engine())


def SessionLocal() -> Session:  # noqa: N802 - factory used like a class
    if _SessionLocal is None:
        init_engine()
    assert _SessionLocal is not None
    return _SessionLocal()


@contextmanager
def session_scope() -> Iterator[Session]:
    """Session for background code: commits on success, rolls back on error."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def get_db(request: HTTPConnection) -> Iterator[Session]:
    """FastAPI dependency. Its connection goes back before the first byte of the answer (``ReleaseDb``)."""
    db = SessionLocal()
    request.scope.setdefault(_SESSIONS, []).append(db)
    try:
        yield db
    finally:
        db.close()


def saved_at_once[**P, R](route: Callable[P, R]) -> Callable[P, R]:
    """For a route that adds a row when there is none yet (a user's place in an item). Two of them at the same moment
    both find none, and the second INSERT is refused: that one starts over and finds the row of the first."""
    @functools.wraps(route)
    def again(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return route(*args, **kwargs)
        except IntegrityError:
            db = next(x for x in (*args, *kwargs.values()) if isinstance(x, Session))
            db.rollback()
            return route(*args, **kwargs)
    return again


_SESSIONS = "reallibrary.sessions"  # key in the request's ASGI scope: the sessions ``get_db`` opened for it


class ReleaseDb:
    """ASGI layer: the sessions of a request are closed when its answer begins. FastAPI ends the dependency only after
    the last byte is sent, so a download over a slow line kept its database connection for as long as it took, and a
    few of them left none for anybody else. The route is over by then: the answer holds what it read. (A closed session
    that is used all the same, by a background task, opens a connection again; ``get_db`` closes it at the end.)"""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        sessions: list[Session] = []
        scope[_SESSIONS] = sessions

        async def releasing(message):
            if message["type"] == "http.response.start":
                for db in sessions:
                    db.close()
            await send(message)

        await self.app(scope, receive, releasing)
