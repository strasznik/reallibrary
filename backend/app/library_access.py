"""Library scope belongs to the authenticated request session, never to the connection pool."""
from sqlalchemy import event, false, or_, select
from sqlalchemy.orm import Session, with_loader_criteria

from . import models as m


def bind_user(db: Session, user: m.User) -> m.User:
    db.info.pop("library_scope", None)
    if user.is_admin or not user.limited_libraries:
        return user
    ids = tuple(db.scalars(select(m.LibraryGrant.library_id).join(m.Library).where(
        m.LibraryGrant.user_id == user.id, m.Library.enabled.is_(True), m.Library.is_dump.is_(False))))
    db.info["library_scope"] = _criteria(ids)
    return user


def _criteria(ids):
    # Core subqueries with their own aliases avoid correlation with the caller's joins.
    def visible(model, column="id"):
        rows = model.__table__.alias()
        return select(rows.c[column]).where(rows.c.library_id.in_(ids))

    books, series = visible(m.Comic), visible(m.Series)
    audio, courses, podcasts = visible(m.Audiobook), visible(m.VideoCourse), visible(m.Podcast)
    links = m.comic_tags.alias()
    authors = m.BookAuthor.__table__.alias()
    rules = {
        m.Library: m.Library.id.in_(ids),
        m.ReadingPlan: false(),  # stored prose spans libraries and cannot be filtered by SQL
        m.Publisher: m.Publisher.id.in_(visible(m.Series, "publisher_id")),
        m.Tag: m.Tag.id.in_(select(links.c.tag_id).where(links.c.comic_id.in_(books))),
        m.Author: m.Author.id.in_(select(authors.c.author_id).where(authors.c.comic_id.in_(books))),
        m.VariantCover: m.VariantCover.series_id.in_(series),
        m.ArticleState: m.ArticleState.article_id.in_(visible(m.Article)),
        m.WatchState: m.WatchState.watch_id.in_(visible(m.WatchVideo)),
        m.AudioLink: m.AudioLink.book_id.in_(books) & m.AudioLink.audiobook_id.in_(audio),
        m.VideoLink: m.VideoLink.book_id.in_(books) & m.VideoLink.course_id.in_(courses),
        m.Highlight: m.Highlight.comic_id.is_(None) | m.Highlight.comic_id.in_(books),
    }
    for model in (m.Comic, m.Series, m.Audiobook, m.VideoCourse, m.Podcast, m.Article, m.WatchVideo, m.SavedView):
        rules[model] = model.library_id.in_(ids)
    for model in (m.ReadProgress, m.ReadingStatus, m.ShelfItem, m.BookAuthor):
        rules[model] = model.comic_id.in_(books)
    for model in (m.AudioTrack, m.AudioProgress):
        rules[model] = model.audiobook_id.in_(audio)
    for model in (m.VideoLesson, m.VideoSubtitleFile, m.VideoProgress, m.VideoYoutubeMatch):
        rules[model] = model.course_id.in_(courses)
    for model in (m.PodcastEpisode, m.PodcastProgress, m.PodcastView, m.PodcastExtract):
        rules[model] = model.podcast_id.in_(podcasts)
    for model in (m.QueueItem, m.Favorite):
        rules[model] = or_(model.comic_id.in_(books), model.series_id.in_(series),
                           model.audiobook_id.in_(audio), model.course_id.in_(courses))
    return tuple(with_loader_criteria(model, clause, include_aliases=True, propagate_to_loaders=False)
                 for model, clause in rules.items())


@event.listens_for(Session, "do_orm_execute")
def _limit_reads(state):
    options = state.session.info.get("library_scope")
    if options and state.is_orm_statement and (state.is_select or state.is_update or state.is_delete):
        state.statement = state.statement.options(*options)
