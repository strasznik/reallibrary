import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AudioLines, Check, Circle, CircleCheck, Clapperboard, ExternalLink, EyeOff, Headphones, Pencil, Play, Podcast, Trash2, Upload,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { api, uploadFile, type PodcastDetail, type PodcastEpisode } from "../api";
import { useUser } from "../App";
import type { AudioPlaces } from "../audioOffline";
import { changedTexts } from "../changedTexts";
import AudiobookPlayer from "../components/AudiobookPlayer";
import { Cover, LoadFailed } from "../components/Cards";
import Modal, { Confirm, TrashNote } from "../components/Modal";
import { HIDE_NOTE, isInPlace, removeLabel } from "../libraryMode";
import { useRun, useToast } from "../components/Toast";
import VideoPlayer, { type PlayerCourse } from "../components/VideoPlayer";
import { t, tn } from "../i18n";
import {
  canDeleteVideo, canExtract, extractCount, pickMedia, resumeAt, shownOrder, startEpisode, withProgress, type Media,
} from "../podcast";
import { bytes, clock, cx, fileDate, hms } from "../util";
import { knownPlayed, placeOf, type ProgressAnswer, type SaveReason, type SentProgress } from "../videoCourse";

const MEDIA_KEY = "rl-podcast-media"; // "audio" | "video": the file picked last for an episode that has both

function storedMedia(): Media | null {
  try {
    const v = localStorage.getItem(MEDIA_KEY);
    return v === "audio" || v === "video" ? v : null;
  } catch {
    return null;
  }
}

/** an episode as the video player's lesson (the file that plays: ``media``) */
function asLesson(e: PodcastEpisode, media: Media) {
  const f = (media === "video" ? e.video : e.audio) ?? e.video ?? e.audio!;
  return {
    idx: e.idx, chapter: 0, title: e.title, duration_s: f.duration_s || e.duration_s, size: f.size, ext: f.ext,
    mime: f.mime, key: e.key, name: f.name, rel_path: f.name, url: f.url, subtitles: [], progress: e.progress,
    audio_only: f === e.audio,
  };
}

export default function PodcastPage() {
  const id = Number(useParams().id);
  const qc = useQueryClient();
  const { data: pod, isLoading, error, isFetchedAfterMount } = useQuery({
    queryKey: ["podcast", id],
    staleTime: 0, // the player starts at the newest place: it waits for this answer, not for one cached earlier
    queryFn: () => api.get<PodcastDetail>(`/podcasts/${id}`),
    // while its audio is being extracted the page follows the job (the jobs dock shows the progress)
    refetchInterval: (q) => (q.state.data?.extract_job ? 5000 : false),
  });
  const [currentKey, setCurrentKey] = useState<string | null>(null);
  const [wanted, setWanted] = useState<Media | null>(storedMedia);
  const [autoplay, setAutoplay] = useState(false);
  const shown = useMemo(() => (pod ? shownOrder(pod.episodes, pod.oldest_first) : []), [pod]);
  const current = useMemo(() => {
    if (!pod) return null;
    return pod.episodes.find((e) => e.key === currentKey) ?? startEpisode(shown);
  }, [pod, currentKey, shown]);
  // the episode the page opened on stays, also when another one is listened to on another device meanwhile
  const opened = isFetchedAfterMount ? current?.key : undefined;
  useEffect(() => {
    if (opened) setCurrentKey((key) => key ?? opened);
  }, [opened]);
  const media: Media | null = current ? pickMedia(current, wanted) : null;

  const play = useCallback((e: PodcastEpisode, start = true) => {
    setCurrentKey(e.key);
    setAutoplay(start);
  }, []);
  const choose = (m: Media) => {
    setWanted(m);
    setAutoplay(false);
    try {
      localStorage.setItem(MEDIA_KEY, m);
    } catch {
      /* not remembered */
    }
  };
  // a saved position goes into the cached podcast; a finished episode fetches it again (Home, the list ticks)
  const saved = useCallback((idx: number, answer: ProgressAnswer, refetch: boolean) => {
    const cached = qc.getQueryData<PodcastDetail>(["podcast", id]);
    if (cached) qc.setQueryData(["podcast", id], withProgress(cached, idx, (old) => placeOf(answer, old)));
    if (refetch) qc.invalidateQueries({ queryKey: ["podcast", id] });
    qc.invalidateQueries({ queryKey: ["podcasts", "home"] });
  }, [qc, id]);

  if (isLoading) return <div className="page-loading" />;
  if (!pod) return <div className="page"><LoadFailed error={error} /></div>;
  const videos = pod.episodes.filter((e) => e.video).length;
  return (
    <div className="page podcast-page">
      <div className="crumbs">
        <Link to={pod.is_dump ? "/dump" : `/library/${pod.library_id}`}>{pod.library_name}</Link>
      </div>
      <div className="detail-head">
        <div className="detail-cover-wrap">
          <Cover src={pod.cover_url} alt={pod.title} className="detail-cover" />
        </div>
        <div className="detail-info">
          <div className="row gap-s wrap">
            <span className="fmt fmt-podcast"><Podcast size={12} /> {t("Podcast")}</span>
          </div>
          <h1>{pod.title}</h1>
          {pod.author && <div className="muted">{pod.author}</div>}
          <div className="muted small">
            {tn(pod.episode_count, "{n} episode", "{n} episodes")}
            {videos ? ` · ${tn(videos, "{n} video", "{n} videos")}` : ""}
            {pod.duration_s ? ` · ${hms(pod.duration_s)}` : ""} · {bytes(pod.total_size)}
          </div>
          {pod.error && <div className="alert alert-error">{t(pod.error)}</div>}
          {pod.missing && <div className="alert alert-error">{t("The files are missing from disk")}</div>}
          {current && media && !isFetchedAfterMount && <div className="audio-player is-loading" aria-busy="true" />}
          {current && media && isFetchedAfterMount && (
            <Player key={`${current.key}-${media}`} pod={pod} episode={current} media={media} shown={shown} autoplay={autoplay}
                    onChoose={choose} onPick={play} onSaved={saved} />
          )}
          <Actions pod={pod} />
        </div>
      </div>
      {pod.description && <section className="series-about"><p className="audio-description">{pod.description}</p></section>}
      <Episodes pod={pod} shown={shown} current={current} onPlay={play} />
    </div>
  );
}

function Player({ pod, episode, media, shown, autoplay, onChoose, onPick, onSaved }: {
  pod: PodcastDetail;
  episode: PodcastEpisode;
  media: Media;
  shown: PodcastEpisode[];
  autoplay: boolean;
  onChoose: (m: Media) => void;
  onPick: (e: PodcastEpisode, start?: boolean) => void;
  onSaved: (idx: number, answer: ProgressAnswer, refetch: boolean) => void;
}) {
  const both = !!episode.audio && !!episode.video;
  const course: PlayerCourse = useMemo(() => ({
    id: pod.id, title: pod.title, author: pod.author, cover_url: pod.cover_url,
    chapters: [{ idx: 0, title: "", folder: "" }], lessons: shown.map((e) => asLesson(e, pickMedia(e, media))),
  }), [pod, shown, media]);
  const audioBook = useMemo(() => {
    const f = episode.audio;
    if (!f) return null;
    const length = f.duration_s || episode.duration_s;
    return {
      id: pod.id, title: episode.title, author: pod.title, cover_url: pod.cover_url, duration_s: length,
      tracks: [{ idx: 0, title: episode.title, duration_s: length, size: f.size, mime: f.mime, start: 0, url: f.url }],
    };
  }, [pod, episode]);
  const start = useMemo(() => ({ track: 0, position: resumeAt(episode) }), [episode.key]); // eslint-disable-line react-hooks/exhaustive-deps
  // the episode's place, as the audio player's only track
  const known = (p: Parameters<typeof knownPlayed>[0]) => {
    const { place, stamp } = knownPlayed(p);
    return { place: place && { track: 0, position: place.position }, stamp };
  };
  const audioPlaces: AudioPlaces = {
    item: `podcast:${pod.id}:${episode.key}`,
    ...known(episode.progress),
    start,
    keep: ({ position, completed }, from) => onSaved(episode.idx, { position, completed, from }, false),
    send: async ({ position, completed }, from) => {
      const body = { lesson: episode.idx, key: episode.key, position, ...(completed !== undefined ? { completed } : {}), based_on: from };
      const answer = await api.save<ProgressAnswer>(`/podcasts/${pod.id}/progress`, body);
      onSaved(episode.idx, answer, !!completed);
      return { ...known(answer), elsewhere: answer.elsewhere };
    },
  };
  const seekTo = useMemo(() => (autoplay ? { at: start.position } : null), [autoplay, start]);
  const [seeked, setSeeked] = useState(false);
  const savedVideo = useCallback((sent: SentProgress, answer: ProgressAnswer, reason: SaveReason | null) => {
    onSaved(sent.lesson, answer, reason !== null && sent.completed === true);
  }, [onSaved]);
  return (
    <div className="podcast-player" data-testid="podcast-player">
      <div className="row gap-s wrap center-v podcast-now">
        {/* the audio player names the episode itself */}
        <b className="grow ellipsis" title={episode.title}>{media === "video" ? episode.title : ""}</b>
        {both && (
          <div className="seg" role="group" aria-label={t("Play the audio or the video")}>
            <button className={cx("btn btn-small", media === "audio" && "btn-primary")} onClick={() => onChoose("audio")}
                    aria-pressed={media === "audio"} data-testid="pick-audio">
              <Headphones size={14} /> {t("Audio")}
            </button>
            <button className={cx("btn btn-small", media === "video" && "btn-primary")} onClick={() => onChoose("video")}
                    aria-pressed={media === "video"} data-testid="pick-video">
              <Clapperboard size={14} /> {t("Video")}
            </button>
          </div>
        )}
      </div>
      {media === "audio" && audioBook ? (
        <AudiobookPlayer book={audioBook} stored={false} chapters={[]} places={audioPlaces} latest={known(episode.progress)}
                         seekTo={seeked ? null : seekTo} onSeekDone={() => setSeeked(true)} />
      ) : (
        <VideoPlayer base="podcasts" course={course} lesson={asLesson(episode, media)} autoplay={autoplay} startPosition={null}
                     onLesson={(idx, go) => { const e = pod.episodes.find((x) => x.idx === idx); if (e) onPick(e, go); }}
                     onSaved={savedVideo} />
      )}
    </div>
  );
}

function Episodes({ pod, shown, current, onPlay }: {
  pod: PodcastDetail;
  shown: PodcastEpisode[];
  current: PodcastEpisode | null;
  onPlay: (e: PodcastEpisode) => void;
}) {
  const user = useUser();
  const qc = useQueryClient();
  const run = useRun();
  const [deleting, setDeleting] = useState<PodcastEpisode | null>(null);
  const refresh = () => qc.invalidateQueries({ queryKey: ["podcast", pod.id] });
  const setOrder = async (oldest: boolean) => {
    if (await run(() => api.put(`/podcasts/${pod.id}/view`, { oldest_first: oldest }))) refresh();
  };
  const tick = async (e: PodcastEpisode) => {
    const done = !!e.progress?.completed;
    if (await run(() => api.post(`/podcasts/${pod.id}/episodes/${e.idx}/listened`, { listened: !done, key: e.key }))) {
      refresh();
      qc.invalidateQueries({ queryKey: ["podcasts", "home"] });
    }
  };
  const extract = async (e: PodcastEpisode) => {
    if (await run(() => api.post(`/podcasts/${pod.id}/extract`, { keys: [e.key] }), t("Extracting the audio in the background…"))) {
      refresh();
      qc.invalidateQueries({ queryKey: ["jobs"] });
    }
  };
  const busy = !!pod.extract_job;
  const admin = user.is_admin && !pod.is_dump;
  // an in-place podcast: one episode can be hidden in the app (its files stay; restored from the trash page)
  const hide = async (e: PodcastEpisode) => {
    if (await run(() => api.post(`/podcasts/${pod.id}/episodes/${e.idx}/hide`, { key: e.key }), t("Hidden"))) refresh();
  };
  return (
    <section className="podcast-episodes" data-testid="podcast-episodes">
      <div className="row gap-s wrap center-v">
        <h2 className="grow row gap-s center-v">
          {t("Episodes")} <span className="muted">{pod.episodes.length}</span>
        </h2>
        <select value={pod.oldest_first ? "oldest" : "newest"} onChange={(e) => void setOrder(e.target.value === "oldest")}
                aria-label={t("Order of the episodes")} data-testid="podcast-order">
          <option value="newest">{t("Newest first")}</option>
          <option value="oldest">{t("Oldest first")}</option>
        </select>
      </div>
      <ol className="podcast-list">
        {shown.map((e) => {
          const done = !!e.progress?.completed;
          const share = e.progress && !done && e.duration_s ? Math.min(1, e.progress.position / e.duration_s) : 0;
          return (
            <li key={e.key} className={cx("podcast-ep", current?.key === e.key && "is-current", done && "is-done")}
                data-testid="podcast-episode">
              <button className="icon-btn podcast-tick" onClick={() => void tick(e)} data-testid="episode-tick"
                      aria-label={done ? t("Mark as not heard") : t("Mark as heard")} title={done ? t("Mark as not heard") : t("Mark as heard")}>
                {done ? <CircleCheck size={20} /> : <Circle size={20} />}
              </button>
              <button className="podcast-ep-main" onClick={() => onPlay(e)} title={t("Play")}>
                <span className="podcast-ep-title">{e.title}</span>
                <span className="small muted podcast-ep-meta">
                  {[e.date ? fileDate(e.date) : null, e.duration_s ? clock(e.duration_s) : null].filter(Boolean).join(" · ")}
                  {share > 0 && <span className="podcast-ep-share"> · {t("{p}% heard", { p: Math.round(share * 100) })}</span>}
                </span>
                {share > 0 && <span className="progress-line podcast-ep-line"><span style={{ width: `${share * 100}%` }} /></span>}
              </button>
              <span className="podcast-ep-files" data-testid="episode-files">
                {e.audio && (
                  <span className="podcast-file" title={e.extracted ? t("Audio extracted from the video") : t("Audio file")}
                        data-testid="has-audio">
                    {e.extracted ? <AudioLines size={16} /> : <Headphones size={16} />}
                  </span>
                )}
                {e.video && <span className="podcast-file" title={t("Video file")} data-testid="has-video"><Clapperboard size={16} /></span>}
              </span>
              {admin && canExtract(e) && pod.ffmpeg && (
                <button className="btn btn-small" disabled={busy} onClick={() => void extract(e)} data-testid="extract-audio"
                        title={t("Make an audio file next to the video that holds only its sound")}>
                  <AudioLines size={14} /> {t("Extract the audio")}
                </button>
              )}
              {admin && isInPlace(pod.capabilities) && (
                <button className="btn btn-small" disabled={busy} onClick={() => void hide(e)} data-testid="hide-episode"
                        title={t("Hide this episode in the app (its files stay in place)")}>
                  <EyeOff size={14} /> {t("Hide")}
                </button>
              )}
              {admin && canDeleteVideo(e) && !isInPlace(pod.capabilities) && (
                <button className="btn btn-small" disabled={busy} onClick={() => setDeleting(e)} data-testid="delete-video">
                  <Trash2 size={14} /> {t("Delete the video, keep the audio")}
                </button>
              )}
            </li>
          );
        })}
      </ol>
      {deleting && deleting.video && (
        <Confirm
          title={t("Delete the video, keep the audio")}
          confirmLabel="Move to trash"
          danger
          onClose={() => setDeleting(null)}
          text={<>
            <p>{t("The video “{name}” ({size}) goes to the trash.", { name: deleting.video.name, size: bytes(deleting.video.size) })}</p>
            <p>{t("The audio file “{name}” stays and plays as this episode.", { name: deleting.audio?.name ?? "" })}</p>
            <TrashNote />
          </>}
          onConfirm={async () => {
            await api.post(`/podcasts/${pod.id}/episodes/${deleting.idx}/delete-video`, { key: deleting.key });
            refresh();
            qc.invalidateQueries({ queryKey: ["trash"] });
          }}
        />
      )}
    </section>
  );
}

function Actions({ pod }: { pod: PodcastDetail }) {
  const user = useUser();
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const navigate = useNavigate();
  const [editing, setEditing] = useState(false);
  const [trashing, setTrashing] = useState(false);
  const [extracting, setExtracting] = useState(false);
  const [m3uHelp, setM3uHelp] = useState(false);
  const [uploading, setUploading] = useState<string | null>(null);
  const picker = useRef<HTMLInputElement>(null);
  const playlist = `/api/podcasts/${pod.id}/playlist.m3u?origin=${encodeURIComponent(window.location.origin)}`;
  const toExtract = extractCount(pod.episodes);
  const refresh = () => qc.invalidateQueries({ queryKey: ["podcast", pod.id] });
  const upload = async (files: File[]) => {
    for (const file of files) {
      setUploading(file.name);
      const ok = await run(() => uploadFile(`/api/podcasts/${pod.id}/upload?name=${encodeURIComponent(file.name)}&mtime=${file.lastModified / 1000}`,
                                            file, () => undefined));
      if (!ok) break;
    }
    setUploading(null);
    refresh();
  };
  useEffect(() => {
    if (!pod.extract_job) refresh();
  }, [pod.extract_job?.id]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className="audio-actions">
      <div className="row gap-s wrap">
        <a className="btn btn-small" href={playlist} download onClick={() => setM3uHelp(true)} data-testid="open-in-player">
          <ExternalLink size={14} /> {t("Open in player")}
        </a>
        {user.is_admin && (
          <button className="btn btn-small" onClick={() => setEditing(true)} data-testid="podcast-edit">
            <Pencil size={14} /> {t("Edit")}
          </button>
        )}
        {user.is_admin && !pod.is_dump && !isInPlace(pod.capabilities) && (
          <>
            <button className="btn btn-small" disabled={!!uploading} onClick={() => picker.current?.click()} data-testid="podcast-upload">
              <Upload size={14} /> {uploading ? t("Uploading {name}…", { name: uploading }) : t("Add episodes")}
            </button>
            <input ref={picker} type="file" multiple accept="audio/*,video/*,.m4b,.mkv,.opus" hidden
                   onChange={(e) => { const files = [...(e.target.files ?? [])]; e.target.value = ""; void upload(files); }} />
          </>
        )}
        {user.is_admin && !pod.is_dump && toExtract > 0 && pod.ffmpeg && (
          <button className="btn btn-small" disabled={!!pod.extract_job} onClick={() => setExtracting(true)} data-testid="extract-all">
            <AudioLines size={14} /> {t("Extract the audio of all videos ({n})", { n: toExtract })}
          </button>
        )}
        {user.is_admin && pod.is_dump && (
          <button className="btn btn-small btn-primary" onClick={async () => {
            if (await run(() => api.post(`/dump/podcasts/${pod.id}/accept`), t("Moved into the library: {name}", { name: pod.title }))) {
              refresh();
              qc.invalidateQueries({ queryKey: ["dump-podcasts"] });
            }
          }}>
            <Check size={14} /> {t("Accept")}
          </button>
        )}
        {user.is_admin && (
          <button className="btn btn-small btn-danger" onClick={() => setTrashing(true)} data-testid="podcast-trash">
            {isInPlace(pod.capabilities) ? <EyeOff size={14} /> : <Trash2 size={14} />} {t(removeLabel(pod.capabilities))}
          </button>
        )}
      </div>
      {pod.is_dump && pod.destination && <div className="small muted ellipsis" title={pod.destination}>→ {pod.destination}</div>}
      {pod.extract_job && (
        <div className="alert small" data-testid="extract-running">
          <Play size={14} /> {t("The audio is being extracted: the jobs list shows how far it is and can stop it.")}
        </div>
      )}
      {user.is_admin && !pod.is_dump && toExtract > 0 && pod.ffmpeg === false && (
        <div className="small muted">{t("ffmpeg is not installed: the audio cannot be extracted")}</div>
      )}
      {m3uHelp && (
        <div className="small muted">
          {t("The playlist opens in VLC or another player on this network; its links work for {n} days without signing in.", { n: 30 })}
        </div>
      )}
      {editing && <EditDialog pod={pod} onClose={() => setEditing(false)} />}
      {extracting && (
        <Confirm
          title={t("Extract the audio")}
          confirmLabel="Extract"
          onClose={() => setExtracting(false)}
          text={<>
            <p>{tn(toExtract, "An audio file is made next to {n} video, holding only its sound.", "An audio file is made next to each of {n} videos, holding only its sound.")}</p>
            {isInPlace(pod.capabilities) && <p className="small muted">{t("This library keeps its files in place: the audio files are kept in the app's data folder, not next to the videos.")}</p>}
            <p className="small muted">{t("Sound in AAC, MP3, Opus, Vorbis or FLAC is kept as it is (no quality lost); other sound is converted to AAC. Every file is checked before it gets its name, and no file is ever replaced. The videos stay.")}</p>
          </>}
          onConfirm={async () => {
            await api.post(`/podcasts/${pod.id}/extract`, {});
            toast(t("Extracting the audio in the background…"), "success");
            refresh();
            qc.invalidateQueries({ queryKey: ["jobs"] });
          }}
        />
      )}
      {trashing && (
        <Confirm
          title={t(removeLabel(pod.capabilities))}
          confirmLabel={removeLabel(pod.capabilities)}
          danger={!isInPlace(pod.capabilities)}
          onClose={() => setTrashing(false)}
          text={isInPlace(pod.capabilities) ? <p>{t(HIDE_NOTE)}</p> : <><p>{t("“{title}” and all its episodes go to the trash.", { title: pod.title })}</p><TrashNote /></>}
          onConfirm={async () => {
            await api.post(`/podcasts/${pod.id}/trash`);
            qc.invalidateQueries({ queryKey: ["podcasts"] });
            qc.invalidateQueries({ queryKey: ["libraries"] });
            qc.invalidateQueries({ queryKey: ["dump-podcasts"] });
            toast(isInPlace(pod.capabilities) ? t("Hidden") : t("Moved to the trash"), "success");
            navigate(pod.is_dump ? "/dump" : `/library/${pod.library_id}`);
          }}
        />
      )}
    </div>
  );
}

function EditDialog({ pod, onClose }: { pod: PodcastDetail; onClose: () => void }) {
  const qc = useQueryClient();
  const run = useRun();
  const [opened] = useState({ title: pod.title, author: pod.author ?? "", description: pod.description ?? "" });
  const [form, setForm] = useState(opened);
  const save = async () => {
    const body = changedTexts(form, opened);
    if (!Object.keys(body).length) return onClose();
    if (await run(() => api.patch(`/podcasts/${pod.id}`, body), t("Saved"))) {
      qc.invalidateQueries({ queryKey: ["podcast", pod.id] });
      qc.invalidateQueries({ queryKey: ["podcasts"] });
      qc.invalidateQueries({ queryKey: ["dump-podcasts"] });
      onClose();
    }
  };
  return (
    <Modal title={t("Edit podcast")} onClose={onClose} footer={
      <>
        <button className="btn" onClick={onClose}>{t("Cancel")}</button>
        <button className="btn btn-primary" onClick={save} disabled={!form.title.trim()}>{t("Save")}</button>
      </>
    }>
      <label className="field">
        <span>{t("Title")}</span>
        <input value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} />
      </label>
      <label className="field">
        <span>{t("Host")}</span>
        <input value={form.author} onChange={(e) => setForm({ ...form, author: e.target.value })} />
      </label>
      <label className="field">
        <span>{t("Description")}</span>
        <textarea rows={5} value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} />
      </label>
      <div className="small muted">{t("What you type here stays: a rescan of the files never overwrites it.")}</div>
    </Modal>
  );
}
