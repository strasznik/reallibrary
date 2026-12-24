// Saved articles: one article to read (the text as safe HTML from the server, its pictures stored locally) with its
// actions: read / unread, EPUB, Send to Kindle, the saved original, store the pictures, rename, delete, notes.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  BookOpenCheck, BookX, Download, ExternalLink, FileDown, Globe, ImageDown, Loader2, Pencil, Send, Trash2,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { api, ApiError, articleApi, serverText, type ArticleDetail } from "../api";
import { useUser } from "../App";
import { siteOf } from "../articleBookmarklet";
import { LoadFailed } from "../components/Cards";
import Modal, { Confirm, TrashNote } from "../components/Modal";
import { OwnPanel } from "../components/OwnNotes";
import { useRun, useToast } from "../components/Toast";
import { t, tn } from "../i18n";
import { kindleState, type ReaderJob } from "../sendToReader";
import { fileDate } from "../util";

/** progress is sent at most this often, and only when it moved on by STEP */
const SAVE_MS = 2500;
const STEP = 0.05;
const FINISHED = 0.98;

export default function ArticlePage() {
  const { id } = useParams();
  const articleId = Number(id);
  const user = useUser();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const toast = useToast();
  const run = useRun();
  const { data: a, isLoading, error } = useQuery({
    queryKey: ["article", articleId],
    queryFn: () => articleApi.get(articleId),
    enabled: articleId > 0,
  });
  const content = useQuery({
    queryKey: ["article", articleId, "content", a?.stamp],
    queryFn: () => articleApi.content(articleId),
    enabled: !!a && !a.missing,
    staleTime: Infinity,
  });
  const [renaming, setRenaming] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: ["article", articleId] });
    void qc.invalidateQueries({ queryKey: ["articles"] });
  };

  useReadingProgress(a, !!content.data, refresh);

  if (isLoading) return <div className="page-loading" />;
  if (!a) return <div className="page"><LoadFailed error={error} /></div>;
  const site = a.site || siteOf(a.url);
  const remote = a.remote_images ?? 0;

  const setRead = (read: boolean) =>
    run(async () => {
      await articleApi.setState(a.id, { read });
      refresh();
    }, read ? t("Marked as read") : t("Marked as unread"));

  const openOriginal = () =>
    run(async () => {
      const { url } = await articleApi.originalLink(a.id);
      window.open(url, "_blank", "noopener");
    });

  const storePictures = () =>
    run(async () => {
      await articleApi.storePictures(a.id);
    }, t("Storing the pictures… (progress in the jobs panel)"));

  return (
    <div className="page article-page">
      <div className="article-crumbs small muted">
        <Link to={`/library/${a.library_id}`}>{t("Articles")}</Link>
      </div>
      <header className="article-head">
        <h1 className="article-title">{a.title || t("Untitled")}</h1>
        <div className="article-meta small muted">
          {site && a.url && (
            <a href={a.url} target="_blank" rel="noopener noreferrer nofollow" className="article-site">
              <Globe size={13} /> {site}
            </a>
          )}
          {site && !a.url && <span>{site}</span>}
          {a.byline && <span>{a.byline}</span>}
          <span>{t("Saved {date}", { date: fileDate(a.saved_at) })}</span>
          {a.published_at && <span>{t("Published {date}", { date: fileDate(a.published_at) })}</span>}
          {a.words > 0 && <span>{tn(a.words, "{n} word", "{n} words")}</span>}
          {a.read && <span className="ok-text">{t("Read")}</span>}
        </div>
        <div className="article-actions row gap-s wrap">
          {a.read ? (
            <button className="btn btn-small" onClick={() => void setRead(false)} data-testid="article-unread">
              <BookX size={14} /> {t("Mark as unread")}
            </button>
          ) : (
            <button className="btn btn-small" onClick={() => void setRead(true)} data-testid="article-read">
              <BookOpenCheck size={14} /> {t("Mark as read")}
            </button>
          )}
          <a className="btn btn-small" href={articleApi.epubUrl(a.id)} download data-testid="article-epub">
            <Download size={14} /> {t("Download EPUB")}
          </a>
          <ArticleKindle id={a.id} />
          {a.has_mhtml && (
            <button className="btn btn-small" onClick={() => void openOriginal()} data-testid="article-original">
              <ExternalLink size={14} /> {t("Open the saved page")}
            </button>
          )}
          {a.original_name && (
            <a className="btn btn-small" href={articleApi.originalDownloadUrl(a.id)} download title={a.original_name}>
              <FileDown size={14} /> {t("Download the original")}
            </a>
          )}
          {remote > 0 && (
            <button className="btn btn-small" onClick={() => void storePictures()} title={t("The server fetches the pictures this article links and keeps them with it")}>
              <ImageDown size={14} /> {t("Store the pictures")}
            </button>
          )}
          {a.can_change && (
            <>
              <button className="btn btn-small" onClick={() => setRenaming(true)}>
                <Pencil size={14} /> {t("Rename")}
              </button>
              <button className="btn btn-small" onClick={() => setDeleting(true)} data-testid="article-delete">
                <Trash2 size={14} /> {t("Delete")}
              </button>
            </>
          )}
        </div>
      </header>

      {a.missing ? (
        <div className="alert alert-error">{t("The article is not on disk now (missing or in the trash)")}</div>
      ) : content.isLoading ? (
        <div className="page-loading" />
      ) : content.error ? (
        <LoadFailed error={content.error} />
      ) : (
        <article
          className="article-body"
          lang={a.language || undefined}
          data-testid="article-body"
          // the server's HTML is sanitized (an allow-list, no scripts, styles or event attributes; pictures only from
          // this app); the page's own Content-Security-Policy is the second fence
          dangerouslySetInnerHTML={{ __html: content.data?.html ?? "" }}
        />
      )}
      {(a.images_skipped > 0 || remote > 0) && (
        <div className="small muted article-notes">
          {a.images_skipped > 0 && <p>{tn(a.images_skipped, "{n} picture was left out (too big, too many, not found or not a picture).", "{n} pictures were left out (too big, too many, not found or not pictures).")}</p>}
          {remote > 0 && <p>{tn(remote, "{n} picture is shown as a link to its web address: it was not stored with the article.", "{n} pictures are shown as links to their web addresses: they were not stored with the article.")}</p>}
        </div>
      )}

      {user.is_admin && (
        <OwnPanel key={`own-${a.id}`} target={{ kind: "article", id: a.id }} remember="article" testid="own-article"
                  title={t("My notes and files: this article")} />
      )}

      {renaming && <RenameDialog article={a} onClose={() => setRenaming(false)} onDone={refresh} />}
      {deleting && (
        <Confirm
          title={t("Delete the article")}
          confirmLabel={a.missing ? "Remove" : "Move to trash"}
          danger
          onClose={() => setDeleting(false)}
          text={a.missing
            ? <p>{t("“{title}” is no longer on disk: it is removed from the list.", { title: a.title })}</p>
            : <><p>{t("“{title}” goes to the trash with its pictures, the saved page and its notes.", { title: a.title })}</p><TrashNote /></>}
          onConfirm={async () => {
            const { trash_id } = await articleApi.remove(a.id);
            toast(trash_id ? t("Moved to the trash") : t("Removed"), "success");
            void qc.invalidateQueries({ queryKey: ["articles"] });
            void qc.invalidateQueries({ queryKey: ["libraries"] });
            navigate(`/library/${a.library_id}`, { replace: true });
          }}
        />
      )}
    </div>
  );
}

/** How far the reader scrolled through the text, sent now and then (never backwards); the end marks it read. The
 *  first time an unfinished article opens, it scrolls back to where the reader stopped. */
function useReadingProgress(a: ArticleDetail | undefined, ready: boolean, onRead: () => void) {
  const sent = useRef<number>(0);
  const restored = useRef<number | null>(null);
  const id = a?.id ?? 0;
  const startAt = a && !a.read ? a.percentage ?? 0 : 0;
  const wasRead = !!a?.read;
  useEffect(() => {
    if (!id || !ready) return;
    sent.current = Math.max(sent.current, startAt);
    if (restored.current !== id) {
      restored.current = id;
      const body = document.querySelector<HTMLElement>(".article-body");
      if (body && startAt > 0.02 && startAt < FINISHED) {
        const top = body.getBoundingClientRect().top + window.scrollY;
        window.scrollTo({ top: top + body.offsetHeight * startAt - window.innerHeight * 0.8 });
      }
    }
    let timer: number | null = null;
    let finished = wasRead;
    const measure = () => {
      const body = document.querySelector<HTMLElement>(".article-body");
      if (!body || body.offsetHeight <= 0) return 0;
      const r = body.getBoundingClientRect();
      return Math.max(0, Math.min(1, (window.innerHeight - r.top) / r.height));
    };
    const send = () => {
      timer = null;
      const share = measure();
      if (share < sent.current + STEP && !(share >= FINISHED && !finished)) return;
      sent.current = share;
      void articleApi.setState(id, { percentage: Math.round(share * 1000) / 1000 }).then(() => {
        if (share >= FINISHED && !finished) {
          finished = true;
          onRead();
        }
      }).catch(() => undefined); // offline or gone: the next scroll tries again
    };
    const onScroll = () => {
      if (timer === null) timer = window.setTimeout(send, SAVE_MS);
    };
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      window.removeEventListener("scroll", onScroll);
      if (timer !== null) window.clearTimeout(timer);
    };
    // onRead only refreshes queries; the effect follows the article and its text
  }, [id, ready]);
}

function RenameDialog({ article, onClose, onDone }: { article: ArticleDetail; onClose: () => void; onDone: () => void }) {
  const run = useRun();
  const [title, setTitle] = useState(article.title);
  const [busy, setBusy] = useState(false);
  const save = async () => {
    setBusy(true);
    const ok = await run(() => articleApi.rename(article.id, title.trim()), t("Saved"));
    setBusy(false);
    if (ok) {
      onDone();
      onClose();
    }
  };
  return (
    <Modal
      title={t("Rename")}
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose}>{t("Cancel")}</button>
          <button className="btn btn-primary" disabled={busy || !title.trim()} onClick={() => void save()}>{t("Save")}</button>
        </>
      }
    >
      <label className="field">
        <span>{t("Title")}</span>
        <input value={title} maxLength={512} onChange={(e) => setTitle(e.target.value)}
               onKeyDown={(e) => e.key === "Enter" && title.trim() && void save()} autoFocus />
      </label>
    </Modal>
  );
}

const POLL_MS = 1500;
const GIVE_UP_MS = 15 * 60 * 1000;

/** "Send to Kindle" for an article: its EPUB by e-mail (a job; the user's own result from /reader/jobs). */
function ArticleKindle({ id }: { id: number }) {
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const { data: info, refetch } = useQuery({
    queryKey: ["article", id, "kindle"],
    queryFn: () => articleApi.kindleCheck(id),
    retry: false,
  });
  const kindle = kindleState(info ? { ok: info.ok, reason: info.reason, setup: info.setup, size: info.size, max_mb: info.max_mb, ext: ".epub" } : undefined, t);
  const send = async () => {
    setBusy(true);
    try {
      const { job_id } = await articleApi.sendKindle(id);
      if (job_id) {
        const started = Date.now();
        for (;;) {
          await new Promise((r) => window.setTimeout(r, POLL_MS));
          const job = await api.get<ReaderJob>(`/reader/jobs/${job_id}`);
          if (["done", "failed", "interrupted", "stopped"].includes(job.status)) {
            if (job.status === "done") toast(t("Sent to your Kindle. It shows up in the library in a few minutes."), "success");
            else toast(job.message ? serverText(job.message) : t("Sending failed"), "error");
            break;
          }
          if (Date.now() - started > GIVE_UP_MS) break;
        }
      }
    } catch (err) {
      toast(err instanceof ApiError ? err.message : t("Error"), "error");
    } finally {
      setBusy(false);
      void refetch();
    }
  };
  if (!info) return null;
  return (
    <span className="article-kindle">
      <button className="btn btn-small" disabled={!kindle.enabled || busy} onClick={() => void send()} title={kindle.hint}>
        {busy ? <Loader2 size={14} className="spin" /> : <Send size={14} />} {t("Send to Kindle")}
      </button>
      {!kindle.enabled && info.setup === "address" && (
        <Link className="small" to="/account#reader">{t("Add your Kindle address")}</Link>
      )}
    </span>
  );
}
