"""Library scope belongs to the authenticated request session, never to the connection pool."""
from functools import lru_cache

from sqlalchemy import Integer, column, event, false, or_, select, table
from sqlalchemy.orm import Session, with_loader_criteria

from . import models as m

_RULES = ("library_scope", "library_ids")  # Session.info of a user limited to some libraries: the rules, the libraries


def bind_user(db: Session, user: m.User) -> m.User:
    for key in _RULES:
        db.info.pop(key, None)
    if user.is_admin or not user.limited_libraries:
        return user
    ids = tuple(sorted(db.scalars(select(m.LibraryGrant.library_id).join(m.Library).where(
        m.LibraryGrant.user_id == user.id, m.Library.enabled.is_(True), m.Library.is_dump.is_(False)))))
    db.info["library_scope"], db.info["library_ids"] = _criteria(ids), ids
    return user


def open_libraries(db: Session) -> tuple[int, ...] | None:
    """The libraries this session's rules leave open; None: no rules."""
    return db.info.get("library_ids")


def with_rules_of(db: Session, other: Session) -> Session:
    """``other`` with the rules of ``db``: a second session for the same user."""
    other.info.update({key: db.info[key] for key in _RULES if key in db.info})
    return other


@lru_cache(maxsize=16)  # made of the ids alone; what a user may see is asked for every request (``bind_user``)
def _criteria(ids: tuple[int, ...]):
    """The rows a user of the libraries ``ids`` may read, per model. A row that belongs to an item is looked up by its own
    key: a list of everything the user may see was made again for every statement, seconds in a large library. "Its key is
    IN the visible ones with that key", not "EXISTS": were the key ever taken from another row than the one asked about,
    the answer would be less, never more."""
    # Core subqueries with their own aliases avoid correlation with the caller's joins. Two columns, not the whole table:
    # the rules are made for every request, and an alias copies each column.
    def of(model):
        return table(model.__tablename__, column("id", Integer), column("library_id", Integer)).alias()

    def shown(model, key):
        rows = of(model)
        return key.in_(select(rows.c.id).where(rows.c.id == key, rows.c.library_id.in_(ids)))

    def on_a_book(links, column, key):
        links, rows = links.alias(), of(m.Comic)
        return key.in_(select(links.c[column]).join(rows, rows.c.id == links.c.comic_id).where(
            links.c[column] == key, rows.c.library_id.in_(ids)).limit(1))

    series = m.Series.__table__.alias()
    rules = {
        m.Library: m.Library.id.in_(ids),
        m.ReadingPlan: false(),  # stored prose spans libraries and cannot be filtered by SQL
        # no index leads from a publisher to its series: one list, not a look-up of each
        m.Publisher: m.Publisher.id.in_(select(series.c.publisher_id).where(series.c.library_id.in_(ids))),
        m.Tag: on_a_book(m.comic_tags, "tag_id", m.Tag.id),
        m.Author: on_a_book(m.BookAuthor.__table__, "author_id", m.Author.id),
        m.VariantCover: shown(m.Series, m.VariantCover.series_id),
        m.ArticleState: shown(m.Article, m.ArticleState.article_id),
        m.WatchState: shown(m.WatchVideo, m.WatchState.watch_id),
        m.AudioLink: shown(m.Comic, m.AudioLink.book_id) & shown(m.Audiobook, m.AudioLink.audiobook_id),
        m.VideoLink: shown(m.Comic, m.VideoLink.book_id) & shown(m.VideoCourse, m.VideoLink.course_id),
        m.Highlight: m.Highlight.comic_id.is_(None) | shown(m.Comic, m.Highlight.comic_id),
    }
    for model in (m.Comic, m.Series, m.Audiobook, m.VideoCourse, m.Podcast, m.Article, m.WatchVideo, m.SavedView):
        rules[model] = model.library_id.in_(ids)
    for model in (m.ReadProgress, m.ReadingStatus, m.ShelfItem, m.BookAuthor, m.StoryDate):
        rules[model] = shown(m.Comic, model.comic_id)
    for model in (m.AudioTrack, m.AudioProgress):
        rules[model] = shown(m.Audiobook, model.audiobook_id)
    for model in (m.VideoLesson, m.VideoSubtitleFile, m.VideoProgress, m.VideoYoutubeMatch):
        rules[model] = shown(m.VideoCourse, model.course_id)
    for model in (m.PodcastEpisode, m.PodcastProgress, m.PodcastView, m.PodcastExtract):
        rules[model] = shown(m.Podcast, model.podcast_id)
    for model in (m.QueueItem, m.Favorite):
        rules[model] = or_(shown(m.Comic, model.comic_id), shown(m.Series, model.series_id),
                           shown(m.Audiobook, model.audiobook_id), shown(m.VideoCourse, model.course_id))
    return tuple(with_loader_criteria(model, clause, include_aliases=True, propagate_to_loaders=False)
                 for model, clause in rules.items())


@event.listens_for(Session, "do_orm_execute")
def _limit_reads(state):
    options = state.session.info.get("library_scope")
    if options and state.is_orm_statement and (state.is_select or state.is_update or state.is_delete):
        state.statement = state.statement.options(*options)
