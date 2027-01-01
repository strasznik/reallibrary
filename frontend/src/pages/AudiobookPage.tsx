import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, ExternalLink, EyeOff, HardDriveDownload, ImageOff, ImagePlus, Link2, ListMusic, LoaderCircle, Pencil, Sparkles, Trash2, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { api, ApiError, type AudiobookDetail, type AudiobookWebCover, type LinkedBook } from "../api";
import { useUser } from "../App";
import { changedTexts } from "../changedTexts";
import { wholeNumber } from "../numberField";
import * as audio from "../audioOffline";
import { useAiProvider } from "../components/AiProviderChooser";
import AudiobookPlayer, { type PlayerChapter } from "../components/AudiobookPlayer";
import { LinkedBooks, PickDialog, seriesLabel, sourceLabel } from "../components/Audiobooks";
import { parseVolume, seriesChanges, volumeText } from "../audiobookSeries";
import { Cover, LoadFailed } from "../components/Cards";
import { ListButtons } from "../components/Lists";
import Modal, { Confirm, TrashNote } from "../components/Modal";
import { useRun, useToast } from "../components/Toast";
import { t, tn } from "../i18n";
import { useCapability } from "../components/useCapability";
import { answerWithin, serverGone } from "../patience";
import { bytes, clock, cx, hms } from "../util";
import { HIDE_NOTE, isInPlace, removeLabel } from "../libraryMode";

/** The audiobook's detail: falls back to the copy stored on this device when the server does not answer. What the server
 *  refuses stays closed, with a copy or without. */
function useAudiobook(id: number) {
  const qc = useQueryClient();
  const query = useQuery({
    queryKey: ["audiobook", id],
    queryFn: async () => {
      const asked = api.get<AudiobookDetail>(`/audiobooks/${id}`).then((detail) => {
        audio.rememberPosition(id, detail.progress);
        void audio.claim(id).catch(() => undefined);
        return detail;
      });
      asked.catch(() => undefined); // looked at below
      const copy = await audio.get(id).catch(() => undefined);
      return copy ? answerWithin(asked, (late) => qc.setQueryData(["audiobook", id], late)) : asked;
    },
    staleTime: 0, // the player starts at the newest place: it waits for this answer, not for one cached earlier
    retry: (count, err) => !(err instanceof TypeError) && !(err instanceof ApiError && err.status === 404) && count < 2,
    networkMode: "always",
  });
  const [stored, setStored] = useState<audio.StoredAudiobook | null | undefined>(undefined);
  const reload = () => {
    audio.get(id).then((r) => setStored(r ?? null), () => setStored(null));
  };
  useEffect(reload, [id]);
  // the stored copy plays only while it is the server's audiobook (same stamp); an older
  // copy is marked outdated (the server's tracks are streamed meanwhile); without the server it plays its own list
  const refusal = query.error ?? query.failureReason; // the second: it is asked once more before the error is out
  const kept = refusal && !serverGone(refusal) ? null : stored;
  const copy = audio.copyState(kept, query.data);
  return { ...query, stored: kept, copy, reload, book: query.data ?? kept?.detail ?? null };
}

export default function AudiobookPage() {
  const id = Number(useParams().id);
  const { book, stored, copy, reload, isLoading, error, isFetchedAfterMount } = useAudiobook(id);
  const qc = useQueryClient();
  const saved = (progress: audio.ServerPosition) => {
    qc.setQueryData<AudiobookDetail>(["audiobook", id], (d) => d && { ...d, progress: { ...d.progress, ...progress } as AudiobookDetail["progress"] });
    void qc.invalidateQueries({ queryKey: ["audiobooks"], refetchType: "none" }); // the lists, when they are shown again
  };
  const [seekTo, setSeekTo] = useState<{ at: number } | null>(null);
  const seekDone = useCallback(() => setSeekTo(null), []); // a remount never replays the last chapter click
  const playStored = copy === "current" || copy === "offline";
  const [offlineCover, setOfflineCover] = useState<string | null>(null);
  useEffect(() => {
    if (stored) void audio.coverUrl(id).then(setOfflineCover);
    else setOfflineCover(null);
  }, [id, stored]);

  const chapters: PlayerChapter[] = useMemo(() => {
    if (!book) return [];
    if (book.chapters.length) {
      return book.chapters.map((c, i) => ({ title: c.title || t("Chapter {n}", { n: i + 1 }), start: (book.tracks[c.track]?.start ?? 0) + c.offset }));
    }
    return book.tracks.map((x) => ({ title: x.title, start: x.start }));
  }, [book]);

  if (isLoading && !book) return <div className="page-loading" />;
  if (!book) return <div className="page"><LoadFailed error={error} /></div>;
  const online = !error;
  return (
    <div className="page audiobook-page">
      <div className="crumbs">
        {online ? (
          <Link to={book.is_dump ? "/dump" : `/library/${book.library_id}`}>{book.library_name}</Link>
        ) : (
          <Link to="/offline">{t("Downloaded")}</Link>
        )}
      </div>
      <div className="detail-head">
        <div className="detail-cover-wrap">
          <Cover src={online ? book.cover_url : offlineCover ?? book.cover_url} alt={book.title} className="detail-cover cover-whole" />
        </div>
        <div className="detail-info">
          <div className="row gap-s wrap">
            <span className="fmt fmt-audiobook">{t("Audiobook")}</span>
            {book.tracks.length === 1 && <span className="fmt">{book.chapters.length ? "M4B" : t("One file")}</span>}
            {book.progress?.completed && <span className="fmt fmt-read">{t("Listened")}</span>}
          </div>
          <h1>{book.title}</h1>
          {book.series && <div className="audio-series" data-testid="audiobook-series-line">{seriesLabel(book)}</div>}
          <div className="muted">
            {[book.author, book.narrator && t("read by {name}", { name: book.narrator }), book.year].filter(Boolean).join(" · ")}
          </div>
          <div className="muted small">
            {hms(book.duration_s)} · {tn(book.track_count, "{n} track", "{n} tracks")} · {bytes(book.total_size)}
          </div>
          {online && !book.is_dump && (
            <div className="row gap-s wrap">
              <ListButtons kind="audiobook" id={book.id} small />
            </div>
          )}
          {book.error && <div className="alert alert-error">{t(book.error)}</div>}
          {book.missing && <div className="alert alert-error">{t("The files are missing from disk")}</div>}
          {!!book.skipped_tracks?.length && (
            <div className="alert" data-testid="skipped-tracks">
              {t("Empty files were left out (a copy that never finished?): {names}", { names: book.skipped_tracks.join(", ") })}
            </div>
          )}
          {!!book.missing_numbers?.length && (
            <div className="alert" data-testid="missing-numbers">
              {t("Track numbers with no file (a copy that lost some?): {numbers}", {
                numbers: book.missing_numbers.map((m) => (m.folder ? `${m.folder}: ` : "") + m.numbers.join(", ")).join("; "),
              })}
            </div>
          )}
          {!isFetchedAfterMount || stored === undefined ? <div className="audio-player is-loading" aria-busy="true" /> : (
            <AudiobookPlayer key={`${book.id}-${book.stamp}-${playStored}`} book={book} stored={playStored} chapters={chapters}
                             places={audio.audiobookPlaces(book, saved)} latest={audio.knownPosition(book.progress)}
                             seekTo={seekTo} onSeekDone={seekDone} />
          )}
          <Actions book={book} stored={stored ?? null} outdated={copy === "outdated"} onStored={reload} online={online} />
          {online && <BookLinks book={book} />}
        </div>
      </div>
      {book.description && <section className="series-about"><p className="audio-description">{book.description}</p></section>}
      <Chapters book={book} chapters={chapters} onPick={(at) => setSeekTo({ at })} />
    </div>
  );
}

function Chapters({ book, chapters, onPick }: { book: AudiobookDetail; chapters: PlayerChapter[]; onPick: (at: number) => void }) {
  if (chapters.length < 2) return null;
  const isTracks = !book.chapters.length;
  return (
    <section className="audio-chapters">
      <h2 className="row gap-s center-v">
        <ListMusic size={18} /> {isTracks ? t("Tracks") : t("Chapters")} <span className="muted">{chapters.length}</span>
      </h2>
      <ol>
        {chapters.map((c, i) => (
          <li key={i}>
            <button className="btn btn-ghost btn-block audio-chapter" onClick={() => onPick(c.start)}>
              <span className="grow ellipsis">{c.title}</span>
              <span className="muted small">{clock(c.start)}</span>
            </button>
          </li>
        ))}
      </ol>
    </section>
  );
}

function Actions({ book, stored, outdated, onStored, online }: {
  book: AudiobookDetail;
  stored: audio.StoredAudiobook | null;
  /** the stored copy is of an older state of the audiobook */
  outdated: boolean;
  onStored: () => void;
  online: boolean;
}) {
  const user = useUser();
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const navigate = useNavigate();
  const [progress, setProgress] = useState<audio.AudioDownloadProgress | null>(null);
  const [space, setSpace] = useState<Awaited<ReturnType<typeof audio.usage>> | null>(null);
  const [m3uHelp, setM3uHelp] = useState(false);
  const [editing, setEditing] = useState(false);
  const [trashing, setTrashing] = useState(false);
  const abort = useRef<AbortController | null>(null);
  useEffect(() => {
    void audio.usage().then(setSpace);
  }, [stored]);
  useEffect(() => () => abort.current?.abort(), []);

  const download = async () => {
    const controller = new AbortController();
    abort.current = controller;
    setProgress({ done: 0, total: book.total_size, track: 1, tracks: book.track_count });
    try {
      await audio.download(book, (p) => !controller.signal.aborted && setProgress(p), controller.signal);
      toast(t("Saved on this device — it plays from here, also without a connection"), "success");
      onStored();
    } catch (err) {
      await audio.remove(book.id).catch(() => undefined);
      if (!controller.signal.aborted) {
        const quota = err instanceof DOMException && err.name === "QuotaExceededError";
        toast(quota ? t("Not enough space left in this browser") : err instanceof Error ? t(err.message) : t("Error"), "error");
      }
    } finally {
      abort.current = null;
      setProgress(null);
    }
  };
  const drop = async () => {
    await audio.remove(book.id);
    toast(t("Removed from this device"), "success");
    onStored();
  };
  const playlist = `/api/audiobooks/${book.id}/playlist.m3u?origin=${encodeURIComponent(window.location.origin)}`;

  return (
    <div className="audio-actions">
      <div className="row gap-s wrap">
        {online && (
          <a className="btn btn-small" href={playlist} download onClick={() => setM3uHelp(true)} data-testid="open-in-player">
            <ExternalLink size={14} /> {t("Open in player")}
          </a>
        )}
        {audio.supported && (progress ? (
          <button className="btn btn-small" onClick={() => abort.current?.abort()} title={t("Cancel")}>
            <LoaderCircle size={14} className="spin" />{" "}
            {t("Downloading… {p}%", { p: progress.total ? Math.round((progress.done / progress.total) * 100) : 0 })}{" "}
            <X size={12} />
          </button>
        ) : stored ? (
          <>
            {outdated && online && (
              <button className="btn btn-small btn-primary" onClick={download} data-testid="refresh-offline">
                <HardDriveDownload size={14} /> {t("Update the copy on this device")}
              </button>
            )}
            <button className="btn btn-small" onClick={drop} data-testid="remove-offline">
              <Trash2 size={14} /> {t("Remove from device")}
            </button>
          </>
        ) : online ? (
          <button className="btn btn-small" onClick={download} data-testid="download-offline"
                  title={t("Store it on this device to listen without the server or a connection ({size})", { size: bytes(book.total_size) })}>
            <HardDriveDownload size={14} /> {t("Download to device")}
          </button>
        ) : null)}
        {online && user.is_admin && (
          <button className="btn btn-small" onClick={() => setEditing(true)}>
            <Pencil size={14} /> {t("Edit")}
          </button>
        )}
        {online && user.is_admin && book.is_dump && (
          <button className="btn btn-small btn-primary" onClick={async () => {
            if (await run(() => api.post(`/dump/audiobooks/${book.id}/accept`), t("Moved into the library: {name}", { name: book.title }))) {
              qc.invalidateQueries({ queryKey: ["audiobook", book.id] });
              qc.invalidateQueries({ queryKey: ["dump-audiobooks"] });
            }
          }}>
            <Check size={14} /> {t("Accept")}
          </button>
        )}
        {online && user.is_admin && book.cover_source === "placeholder" && (
          <button className="btn btn-small" data-testid="find-cover" onClick={async () => {
            if (await run(() => api.post(`/audiobooks/${book.id}/find-cover`), t("Looking for a cover online in the background…"))) {
              qc.invalidateQueries({ queryKey: ["jobs"] });
            }
          }}>
            <ImagePlus size={14} /> {t("Find a cover online")}
          </button>
        )}
        {online && user.is_admin && book.web_cover?.can_remove && (
          <button className="btn btn-small" data-testid="remove-web-cover" onClick={async () => {
            if (await run(() => api.del(`/audiobooks/${book.id}/web-cover`), t("Cover removed: it is not looked up automatically again"))) {
              qc.invalidateQueries({ queryKey: ["audiobook", book.id] });
            }
          }}>
            <ImageOff size={14} /> {t("Remove the online cover")}
          </button>
        )}
        {online && user.is_admin && (
          <button className="btn btn-small btn-danger" onClick={() => setTrashing(true)}>
            {isInPlace(book.capabilities) ? <EyeOff size={14} /> : <Trash2 size={14} />} {t(removeLabel(book.capabilities))}
          </button>
        )}
      </div>
      {book.is_dump && book.destination && <div className="small muted ellipsis" title={book.destination}>→ {book.destination}</div>}
      {online && user.is_admin && book.web_cover && <WebCoverNote cover={book.web_cover} />}
      {outdated && (
        <div className="alert" data-testid="offline-outdated">
          {t("The copy on this device is outdated: the audiobook changed on the server. It plays from the server until you update the copy.")}
        </div>
      )}
      {stored && space && (
        <div className="small muted" data-testid="offline-space">
          {t("On this device: {size}", { size: bytes(stored.size) })}
          {space.quota ? ` · ${t("all audiobooks here: {size} of {quota} available", { size: bytes(space.audiobooks), quota: bytes(space.quota) })}` : ""}
        </div>
      )}
      {m3uHelp && (
        <div className="small muted">
          {t("The playlist opens in VLC or another player on this network; its links work for {n} days without signing in.", { n: 30 })}
        </div>
      )}
      {editing && <EditDialog book={book} onClose={() => setEditing(false)} />}
      {trashing && (
        <Confirm
          title={t(removeLabel(book.capabilities))}
          confirmLabel={removeLabel(book.capabilities)}
          danger={!isInPlace(book.capabilities)}
          onClose={() => setTrashing(false)}
          text={isInPlace(book.capabilities) ? <p>{t(HIDE_NOTE)}</p> : <>
            <p>{t("“{title}” and all its tracks go to the trash.", { title: book.title })}</p>
            <TrashPreview id={book.id} />
            <TrashNote />
          </>}
          onConfirm={async () => {
            await api.post(`/audiobooks/${book.id}/trash`);
            await audio.remove(book.id).catch(() => undefined);
            qc.invalidateQueries({ queryKey: ["audiobooks"] });
            qc.invalidateQueries({ queryKey: ["libraries"] });
            qc.invalidateQueries({ queryKey: ["dump-audiobooks"] });
            toast(isInPlace(book.capabilities) ? t("Hidden") : t("Moved to the trash"), "success");
            navigate(book.is_dump ? "/dump" : `/library/${book.library_id}`);
          }}
        />
      )}
    </div>
  );
}

const COVER_SOURCES: Record<string, string> = {
  book: "a linked book",
  itunes: "iTunes",
  openlibrary: "Open Library",
  google: "Google Books",
};

/** where a cover the app found online came from, or why none is looked up. */
function WebCoverNote({ cover }: { cover: AudiobookWebCover }) {
  let text = "";
  if (cover.state === "found" && cover.can_remove && cover.source) {
    text = t("Cover found online: {source} ({file})", { source: t(COVER_SOURCES[cover.source] ?? cover.source), file: cover.file ?? "" });
  } else if (cover.state === "miss") {
    text = t("No matching cover was found online; use \"Find a cover online\" to search again");
  } else if (cover.state === "not_saved") {
    text = t("No cover could be put next to the audiobook: its folder cannot be written to, or a picture is there that cannot be shown. It is tried again after a day");
  } else if (cover.state === "no_auto") {
    text = t("The online cover was removed: it is not looked up automatically again");
  }
  return text ? <div className="small muted" data-testid="web-cover-note">{text}</div> : null;
}

interface TrashPreviewData {
  files: string[];
  whole_folder: boolean;
  kept: string[];
  missing: boolean;
}

/** exactly what goes (the audiobook's own files) and which folders of other audiobooks stay where they are. */
function TrashPreview({ id }: { id: number }) {
  const { data } = useQuery({
    queryKey: ["audiobook-trash-preview", id],
    queryFn: () => api.get<TrashPreviewData>(`/audiobooks/${id}/trash-preview`),
    staleTime: 0,
  });
  if (!data || data.missing) return null;
  const shown = data.files.slice(0, 12);
  return (
    <div className="small" data-testid="trash-preview">
      <p className="muted">
        {data.whole_folder
          ? tn(data.files.length, "The whole folder goes ({n} file):", "The whole folder goes ({n} files):")
          : tn(data.files.length, "Only its own file goes ({n}):", "Only its own files go ({n}):")}
      </p>
      <ul className="trash-preview-files">
        {shown.map((f) => <li key={f} className="ellipsis">{f}</li>)}
        {data.files.length > shown.length && <li className="muted">{t("and {n} more", { n: data.files.length - shown.length })}</li>}
      </ul>
      {data.kept.length > 0 && (
        <p>{t("These folders hold other audiobooks and stay where they are: {names}", { names: data.kept.join(", ") })}</p>
      )}
    </div>
  );
}

function EditDialog({ book: current, onClose }: { book: AudiobookDetail; onClose: () => void }) {
  const qc = useQueryClient();
  const run = useRun();
  const [book] = useState(current); // as it was when the dialog opened
  const [opened] = useState({
    title: book.title, author: book.author ?? "", narrator: book.narrator ?? "", year: book.year ? String(book.year) : "",
    description: book.description ?? "", series: book.series ?? "", volume: volumeText(book.series_index) ?? "",
  });
  const [form, setForm] = useState(opened);
  const badVolume = parseVolume(form.volume) === undefined;
  const year = wholeNumber(form.year, 1, 9999);
  const save = async () => {
    const { volume, series, year: _year, ...texts } = form;
    // only what was changed: an edit locks it (the series and volume against the Dump's folder proposal)
    const body = {
      ...changedTexts(texts, opened),
      ...(form.year.trim() !== opened.year ? { year: year ?? 0 } : {}), // 0: no year
      ...(seriesChanges(book, series, volume) ?? {}),
    };
    if (!Object.keys(body).length) return onClose();
    if (await run(() => api.patch(`/audiobooks/${book.id}`, body), t("Saved"))) {
      qc.invalidateQueries({ queryKey: ["audiobook", book.id] });
      qc.invalidateQueries({ queryKey: ["audiobooks"] });
      qc.invalidateQueries({ queryKey: ["dump-audiobooks"] });
      onClose();
    }
  };
  const field = (key: keyof typeof form, label: string) => (
    <label className="field">
      <span>{label}</span>
      <input value={form[key]} onChange={(e) => setForm({ ...form, [key]: e.target.value })} inputMode={key === "year" ? "numeric" : undefined}
             aria-invalid={(key === "year" && year === undefined) || undefined} />
      {key === "year" && year === undefined && <span className="small warn-text">{t("A whole number from {min} to {max}, or empty", { min: 1, max: 9999 })}</span>}
    </label>
  );
  return (
    <Modal title={t("Edit audiobook")} onClose={onClose} footer={
      <>
        <button className="btn" onClick={onClose}>{t("Cancel")}</button>
        <button className="btn btn-primary" onClick={save} disabled={!form.title.trim() || badVolume || year === undefined}>{t("Save")}</button>
      </>
    }>
      {field("title", t("Title"))}
      {field("author", t("Author"))}
      {field("narrator", t("Narrator"))}
      {field("series", t("Series name"))}
      <label className="field">
        <span>{t("Volume")}</span>
        <input value={form.volume} onChange={(e) => setForm({ ...form, volume: e.target.value })} inputMode="decimal"
               aria-invalid={badVolume || undefined} />
        {badVolume && <span className="small warn-text">{t("A number, e.g. 2 or 2.5")}</span>}
      </label>
      {field("year", t("Year"))}
      <label className="field">
        <span>{t("Description")}</span>
        <textarea rows={5} value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} />
      </label>
      <div className="small muted">{t("What you type here stays: a rescan of the files never overwrites it.")}</div>
    </Modal>
  );
}

/** "Read the book": linked books; for admins the suggestions, the hand link and the AI. */
function BookLinks({ book }: { book: AudiobookDetail }) {
  const aiCap = useCapability("ai");
  const user = useUser();
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const pickAi = useAiProvider();
  const [picking, setPicking] = useState(false);
  const linked = book.books ?? [];
  const suggested = book.book_suggestions ?? [];
  if (!linked.length && !user.is_admin) return null;
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["audiobook", book.id] });
    qc.invalidateQueries({ queryKey: ["book-audiobooks"] });
    qc.invalidateQueries({ queryKey: ["audiobook-suggestions"] });
  };
  const set = async (bookId: number, yes: boolean, source?: string) => {
    if (await run(() => api.post(yes ? "/audiobook-links" : "/audiobook-links/reject",
                                 { book_id: bookId, audiobook_id: book.id, ...(source ? { source } : {}) }))) refresh();
  };
  const askAi = async () => {
    const provider = await pickAi();
    if (!provider) return;
    if (await run(() => api.post(`/audiobooks/${book.id}/link-ai?provider=${encodeURIComponent(provider)}`))) {
      toast(t("Asked the AI; its suggestion appears here when it answers"), "success");
    }
  };
  return (
    <section className="audio-links" data-testid="audiobook-books">
      <LinkedBooks books={linked} />
      {user.is_admin && linked.map((b) => (
        <button key={`un-${b.id}`} className="btn btn-ghost btn-small" onClick={() => set(b.id, false)}>
          <X size={14} /> {t("Unlink “{title}”", { title: b.title })}
        </button>
      ))}
      {user.is_admin && suggested.map((s) => (
        <div key={s.book_id} className={cx("row gap-s wrap center-v audio-suggestion")}>
          <span className="grow small">
            {t("Book?")} <Link to={`/comic/${s.book.id}`}>{s.book.title}</Link>
            {s.book.author ? ` (${s.book.author})` : ""} <span className="muted">· {sourceLabel(s.source)}{s.note ? ` — ${s.note}` : ""}</span>
          </span>
          <button className="btn btn-small btn-primary" onClick={() => set(s.book_id, true, s.source)}>
            <Check size={14} /> {t("Link")}
          </button>
          <button className="btn btn-small" onClick={() => set(s.book_id, false)}>
            <X size={14} /> {t("Not this one")}
          </button>
        </div>
      ))}
      {user.is_admin && !book.is_dump && (
        <div className="row gap-s wrap">
          <button className="btn btn-small" onClick={() => setPicking(true)}>
            <Link2 size={14} /> {t("Link a book")}
          </button>
          {aiCap.show && (<button className="btn btn-small" onClick={askAi} disabled={aiCap.disabled} title={aiCap.hint || undefined}>
            <Sparkles size={14} /> {t("Find the book with AI")}
          </button>)}
        </div>
      )}
      {picking && (
        <PickDialog<LinkedBook>
          title={t("Link a book")}
          url={(q) => `/audiobooks/${book.id}/book-candidates?q=${encodeURIComponent(q)}`}
          queryKey={["book-candidates", book.id]}
          label={(b) => `${b.title}${b.author ? ` — ${b.author}` : ""} · ${b.file_ext.replace(/^\./, "").toUpperCase()}`}
          onPick={async (b) => {
            await set(b.id, true);
            setPicking(false);
          }}
          onClose={() => setPicking(false)}
        />
      )}
    </section>
  );
}
