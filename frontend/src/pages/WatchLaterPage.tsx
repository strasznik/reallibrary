// EXPERIMENTAL Watch later: one saved video. The app's video player (components/VideoPlayer.tsx, base "watch-later":
// one lesson, the position saved per user, the subtitles selectable), the description, watched / not yet, the
// video and subtitle files to download, notes, delete (the trash), and "Summarise with AI": a dialog shows the prompt
// first (editable, can become the install's default) and the output language; the summary is a job, stored with the
// video and shown here, re-runnable, downloadable as Markdown. A video not downloaded (yet) shows its state.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle, CheckCircle2, Download, ExternalLink, FileText, Loader2, RotateCcw, Sparkles, Subtitles, Trash2, Undo2,
} from "lucide-react";
import { useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { serverText, watchApi, type WatchDetail } from "../api";
import { useUser } from "../App";
import { LoadFailed } from "../components/Cards";
import Modal, { Confirm, TrashNote } from "../components/Modal";
import { OwnPanel } from "../components/OwnNotes";
import { useRun, useToast } from "../components/Toast";
import { useCapability } from "../components/useCapability";
import VideoPlayer, { subtitleLabel, type PlayerCourse } from "../components/VideoPlayer";
import { getLang, t } from "../i18n";
import { bytes, fileDate } from "../util";
import type { ProgressAnswer, SaveReason, SentProgress } from "../videoCourse";
import { duration } from "../watchStyles";

const BUSY_MS = 2500;

export default function WatchLaterPage() {
  const { id } = useParams();
  const watchId = Number(id);
  const user = useUser();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const toast = useToast();
  const run = useRun();
  const [deleting, setDeleting] = useState(false);
  const [summarising, setSummarising] = useState(false);
  const [showDescription, setShowDescription] = useState(false);
  const { data: v, isLoading, error, isFetchedAfterMount } = useQuery({
    queryKey: ["watch-later-video", watchId],
    staleTime: 0, // the player starts at the newest place: it waits for this answer, not for one cached earlier
    queryFn: () => watchApi.get(watchId),
    enabled: watchId > 0,
    // a download or a summary running: the page follows it
    refetchInterval: (q) => {
      const d = q.state.data;
      return d && (d.status === "queued" || d.status === "downloading" || d.summary_job) ? BUSY_MS : false;
    },
  });
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: ["watch-later-video", watchId] });
    void qc.invalidateQueries({ queryKey: ["watch-later"] });
  };
  const course: PlayerCourse | null = useMemo(() => {
    if (!v || !v.video_url) return null;
    return {
      id: v.id, title: v.title, author: v.channel, cover_url: v.thumb_url ?? "", chapters: [{ idx: 0, title: "", folder: "" }],
      lessons: [{
        idx: 0, chapter: 0, title: v.title, duration_s: v.duration_s, size: v.file_size, ext: v.ext, mime: v.mime,
        key: v.video_id, name: v.title, rel_path: "", url: v.video_url,
        subtitles: v.subtitles.map((s) => ({ n: s.n, lang: s.lang, url: s.url, source: s.source, yt_auto: s.yt_auto })),
        progress: { position: v.position, completed: v.watched, updated_at: v.updated_at ?? "", from: v.from },
      }],
    };
    // nothing else the player shows changes while the page polls a running job
  }, [v?.id, v?.video_url, v?.subtitles.length, v?.position, v?.watched, v?.updated_at, v?.from]); // eslint-disable-line react-hooks/exhaustive-deps

  if (isLoading) return <div className="page-loading" />;
  if (!v) return <div className="page"><LoadFailed error={error} /></div>;

  // every place goes into the cached video, so the page opened again starts there
  const onSaved = (_sent: SentProgress, answer: ProgressAnswer, reason: SaveReason | null) => {
    qc.setQueryData<WatchDetail>(["watch-later-video", watchId], (d) => d && {
      ...d, position: answer.position, watched: answer.completed ?? d.watched,
      ...(answer.from !== undefined ? { from: answer.from } : { updated_at: answer.updated_at ?? d.updated_at, from: undefined }),
    });
    if (reason !== null && answer.completed !== v.watched) refresh();
  };
  const setWatched = (watched: boolean) =>
    run(async () => {
      await watchApi.setWatched(v.id, watched);
      refresh();
    }, watched ? t("Marked as watched") : t("Marked as not watched"));

  return (
    <div className="page watch-page">
      <div className="article-crumbs small muted">
        <Link to={`/library/${v.library_id}`}>{t("YouTube")}</Link>
      </div>

      {course && !isFetchedAfterMount ? (
        <div className="page-loading" />
      ) : course ? (
        <VideoPlayer base="watch-later" course={course} lesson={course.lessons[0]} autoplay={false} startPosition={null}
                     onLesson={() => undefined} onSaved={onSaved} />
      ) : (
        <NotDownloaded v={v} onChange={refresh} />
      )}

      <header className="article-head watch-head">
        <h1 className="article-title">{v.title}</h1>
        <div className="article-meta small muted">
          {v.channel && <span>{v.channel}</span>}
          <a href={v.url} target="_blank" rel="noopener noreferrer nofollow" className="article-site">
            <ExternalLink size={13} /> {t("Open on YouTube")}
          </a>
          {v.duration_s > 0 && <span>{duration(v.duration_s)}</span>}
          {v.upload_date && <span>{t("Published {date}", { date: fileDate(v.upload_date) })}</span>}
          {v.saved_at && <span>{t("Saved {date}", { date: fileDate(v.saved_at) })}</span>}
          {v.height > 0 && <span>{`${v.height}p`}{v.vcodec ? ` · ${v.vcodec}` : ""}</span>}
          {v.file_size > 0 && <span>{bytes(v.file_size)}</span>}
          {v.watched && <span className="ok-text">{t("Watched")}</span>}
        </div>
        <div className="article-actions row gap-s wrap">
          {v.status === "ready" && (v.watched ? (
            <button className="btn btn-small" onClick={() => void setWatched(false)} data-testid="watch-unwatched">
              <Undo2 size={14} /> {t("Mark as not watched")}
            </button>
          ) : (
            <button className="btn btn-small" onClick={() => void setWatched(true)} data-testid="watch-watched">
              <CheckCircle2 size={14} /> {t("Mark as watched")}
            </button>
          ))}
          {v.download_url && (
            <a className="btn btn-small" href={v.download_url} download data-testid="watch-download">
              <Download size={14} /> {t("Download the video")}
            </a>
          )}
          {v.subtitles.map((s) => (
            <a key={s.n} className="btn btn-small" href={s.srt_url} download data-testid="watch-subtitles">
              <Subtitles size={14} /> {t("Subtitles: {lang}", { lang: subtitleLabel(s.lang, s.n) })}{s.yt_auto ? ` (${t("YT auto")})` : ""}
            </a>
          ))}
          {v.can_change && v.status === "ready" && (
            <SummariseButton v={v} onOpen={() => setSummarising(true)} />
          )}
          {v.can_change && (
            <button className="btn btn-small" onClick={() => setDeleting(true)} data-testid="watch-delete">
              <Trash2 size={14} /> {t("Delete")}
            </button>
          )}
        </div>
      </header>

      {v.missing && <div className="alert alert-error">{t("The video is not on disk now (missing or in the trash)")}</div>}

      {v.description && (
        <section className="watch-description">
          <p className={showDescription ? "watch-description-text" : "watch-description-text is-short"}>{v.description}</p>
          <button className="btn btn-small" onClick={() => setShowDescription(!showDescription)}>
            {showDescription ? t("Show less") : t("Show the whole description")}
          </button>
        </section>
      )}

      <SummaryPanel v={v} onRerun={() => setSummarising(true)} />

      {user.is_admin && v.status === "ready" && (
        <OwnPanel key={`own-${v.id}`} target={{ kind: "watch_later", id: v.id }} remember="watch-later" testid="own-watch-later"
                  title={t("My notes and files: this video")} />
      )}

      {summarising && (
        <SummaryDialog v={v} onClose={() => setSummarising(false)} onStarted={() => { setSummarising(false); refresh(); }} />
      )}
      {deleting && (
        <Confirm
          title={t("Delete the video")}
          confirmLabel={!v.missing && (v.path || v.status === "ready") ? "Move to trash" : "Remove"}
          danger
          onClose={() => setDeleting(false)}
          text={v.missing
            ? <p>{t("“{title}” is no longer on disk: it is removed from the list.", { title: v.title })}</p>
            : v.status === "ready"
            ? <><p>{t("“{title}” goes to the trash with its subtitles, its summary and its notes.", { title: v.title })}</p><TrashNote /></>
            : <p>{t("“{title}” was not downloaded: it is removed from the list.", { title: v.title })}</p>}
          onConfirm={async () => {
            const { trash_id } = await watchApi.remove(v.id);
            toast(trash_id ? t("Moved to the trash") : t("Removed"), "success");
            void qc.invalidateQueries({ queryKey: ["watch-later"] });
            void qc.invalidateQueries({ queryKey: ["libraries"] });
            navigate(`/library/${v.library_id}`, { replace: true });
          }}
        />
      )}
    </div>
  );
}

/** A video not downloaded (yet): waiting, the percent of the download, or why it failed with Retry. */
function NotDownloaded({ v, onChange }: { v: WatchDetail; onChange: () => void }) {
  const run = useRun();
  if (v.status === "queued" || v.status === "downloading") {
    const pct = v.progress?.percent ?? 0;
    return (
      <div className="watch-pending" data-testid="watch-pending">
        <Loader2 size={28} className="spin" />
        <p>{v.status === "queued" ? t("Waiting to download") : t("Downloading… {n}%", { n: pct })}</p>
        {v.status === "downloading" && <span className="watch-bar"><span style={{ width: `${pct}%` }} /></span>}
        {v.progress?.message && <p className="small muted">{v.progress.message}</p>}
      </div>
    );
  }
  return (
    <div className="watch-pending is-failed" data-testid="watch-pending">
      <AlertTriangle size={28} />
      <p>{v.status === "stopped" ? t("Stopped") : t("Download failed")}{v.error && v.error !== "Stopped by you" ? `: ${serverText(v.error)}` : ""}</p>
      {v.can_change && (v.status === "failed" || v.status === "stopped") && (
        <button className="btn btn-primary" onClick={() => void run(async () => { await watchApi.retry(v.id); onChange(); }, t("Downloading again… (progress in the jobs panel)"))}>
          <RotateCcw size={16} /> {t("Retry")}
        </button>
      )}
    </div>
  );
}

function SummariseButton({ v, onOpen }: { v: WatchDetail; onOpen: () => void }) {
  const ai = useCapability("ai");
  if (!ai.show) return null;
  const noSubs = !v.subtitles.length;
  return (
    <button className="btn btn-small" onClick={onOpen} disabled={ai.disabled || noSubs || !!v.summary_job}
            title={noSubs ? t("This video has no subtitles to summarise") : ai.hint || undefined} data-testid="watch-summarise">
      {v.summary_job ? <Loader2 size={14} className="spin" /> : <Sparkles size={14} />}
      {" "}{v.summary_job ? t("Summarising…") : v.summary ? t("Summarise again") : t("Summarise with AI")}
    </button>
  );
}

function SummaryPanel({ v, onRerun }: { v: WatchDetail; onRerun: () => void }) {
  const [showPrompt, setShowPrompt] = useState(false);
  if (!v.summary) return null;
  const s = v.summary;
  return (
    <section className="watch-summary" data-testid="watch-summary">
      <div className="row gap-s wrap center-v">
        <h2 className="grow"><Sparkles size={18} /> {t("AI summary")}</h2>
        <a className="btn btn-small" href={watchApi.summaryUrl(v.id)} download><FileText size={14} /> {t("Download as Markdown")}</a>
        {v.can_change && !v.summary_job && <button className="btn btn-small" onClick={onRerun}><RotateCcw size={14} /> {t("Summarise again")}</button>}
      </div>
      <div className="small muted">
        {s.at && t("Made {date}", { date: fileDate(s.at) })}
        {s.prompt && (
          <>
            {" · "}
            <button className="btn btn-small" onClick={() => setShowPrompt(!showPrompt)}>
              {showPrompt ? t("Hide the prompt") : t("Show the prompt used")}
            </button>
          </>
        )}
      </div>
      {showPrompt && s.prompt && <pre className="watch-prompt-used small">{s.prompt}</pre>}
      <article
        className="article-body watch-summary-body"
        lang={s.language || undefined}
        // the server renders the AI's Markdown through the articles' sanitizer (an allow-list, no scripts, styles or
        // event attributes); the page's own Content-Security-Policy is the second fence
        dangerouslySetInnerHTML={{ __html: s.html }}
      />
    </section>
  );
}

/** The prompt before the AI is asked: editable, the output language, "save as the default" (this install). */
function SummaryDialog({ v, onClose, onStarted }: { v: WatchDetail; onClose: () => void; onStarted: () => void }) {
  const run = useRun();
  const { data } = useQuery({ queryKey: ["watch-later-prompt"], queryFn: () => watchApi.prompt() });
  const [prompt, setPrompt] = useState<string | null>(null);
  const [language, setLanguage] = useState<string>(getLang());
  const [saveDefault, setSaveDefault] = useState(false);
  const [busy, setBusy] = useState(false);
  const text = prompt ?? data?.prompt ?? "";
  const start = async () => {
    setBusy(true);
    const ok = await run(() => watchApi.summarise(v.id, { prompt: text.trim(), language, save_default: saveDefault }),
                         t("Summarising… (progress in the jobs panel)"));
    setBusy(false);
    if (ok) onStarted();
  };
  return (
    <Modal
      title={t("Summarise with AI")}
      onClose={onClose}
      wide
      footer={
        <>
          <button className="btn" onClick={onClose}>{t("Cancel")}</button>
          <button className="btn btn-primary" disabled={busy || !text.trim()} onClick={() => void start()} data-testid="watch-summary-start">
            {busy ? <Loader2 size={16} className="spin" /> : <Sparkles size={16} />} {t("Summarise")}
          </button>
        </>
      }
    >
      <p className="small muted">
        {t("The AI reads the video's whole transcript (from its subtitles); a long one is read in parts and joined. Edit the prompt if you like.")}
      </p>
      <label className="field">
        <span>{t("Prompt")}</span>
        <textarea rows={10} value={text} onChange={(e) => setPrompt(e.target.value)} maxLength={4000} data-testid="watch-prompt" />
      </label>
      <div className="row gap-s wrap center-v">
        {data && text !== data.default && (
          <button className="btn btn-small" onClick={() => setPrompt(data.default)}>{t("Back to the built-in prompt")}</button>
        )}
        <label className="row gap-s center-v small">
          <input type="checkbox" checked={saveDefault} onChange={(e) => setSaveDefault(e.target.checked)} />
          {t("Save as the default prompt (for everyone on this server)")}
        </label>
      </div>
      <label className="field">
        <span>{t("Language of the summary")}</span>
        <select value={language} onChange={(e) => setLanguage(e.target.value)} data-testid="watch-summary-language">
          {Object.entries(data?.languages ?? { en: "English", pl: "Polish" }).map(([code, name]) => (
            <option key={code} value={code}>{t(name)}</option>
          ))}
        </select>
      </label>
    </Modal>
  );
}
