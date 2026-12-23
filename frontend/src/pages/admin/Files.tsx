// Admin -> Files and disks: how new files are noticed and filed, what the app reads from and writes into the files, the
// owner's words for file names and tags, the cleanup, the trash and the two folders that may sit on another disk.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { NavLink, useLocation } from "react-router";
import { api, type Settings, type SystemInfo } from "../../api";
import { Confirm } from "../../components/Modal";
import { ChoiceSetting, Fold, Hint, ListSetting, NumberSetting, reg, Toggle, useSettings, type SaveSettings } from "../../components/SettingControls";
import { useRun, useToast } from "../../components/Toast";
import { t } from "../../i18n";
import { entry } from "../../settingsRegistry";
import { bytes, cx, dateTime } from "../../util";

/** New files: how they are noticed, what follows a Dump accept (and the jobs held for the night), the upload limit. */
function NewFiles({ s, save, sys }: { s: Settings; save: SaveSettings; sys?: SystemInfo }) {
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const held = s.held_follow_up;
  const runHeld = () =>
    run(async () => {
      const r = await api.post<{ queued: boolean }>("/admin/follow-up/run", {});
      toast(r.queued ? t("Follow-up jobs queued") : t("Nothing was waiting"), "success");
      qc.invalidateQueries({ queryKey: ["settings"] });
    });
  const watcherState: Record<string, string> = {
    watching: sys?.watcher.mode === "polling" ? t("active (polling)") : t("active (file system events)"),
    disabled: t("off"),
    error: `${t("error")}: ${sys?.watcher.error ?? ""}`,
    "no-folders": t("no folders to watch"),
    stopped: t("stopped"),
  };
  return (
    <section className="panel" id="new-files">
      <div className="panel-title">{t("New files")}</div>
      <ChoiceSetting setting="watch_enabled" s={s} save={save}>
        <div className="muted small">
          {t("Status")}: <b>{sys ? watcherState[sys.watcher.state] ?? sys.watcher.state : "…"}</b>. {t("Last full scan")}: {dateTime(s.last_scan_at)}.{" "}
          <NavLink to="/admin/tools#tool-scan">{t("Scan for changes now: Tools")}</NavLink>
        </div>
      </ChoiceSetting>
      <Toggle {...reg("dump_accept_follow_up")} checked={s.dump_accept_follow_up !== false} onChange={(v) => save({ dump_accept_follow_up: v })} />
      {held && (
        <div className="row gap-s wrap center-v sub-setting">
          <span className="muted small">
            {held.comics === null
              ? t("Follow-up jobs of earlier accepts are waiting for the night.")
              : t("Follow-up jobs of {n} accepted files are waiting for the night.", { n: held.comics })}
          </span>
          <button className="btn btn-small" onClick={runHeld}>
            {t("Run them now")}
          </button>
        </div>
      )}
      <NumberSetting {...reg("max_upload_gb")} value={s.max_upload_gb} suffix="GB" onSave={(v) => save({ max_upload_gb: v })} />
    </section>
  );
}

function InFiles({ s, save, sys }: { s: Settings; save: SaveSettings; sys?: SystemInfo }) {
  return (
    <section className="panel" id="in-files">
      <div className="panel-title">{t("Reading and writing files")}</div>
      <ChoiceSetting setting="write_comicinfo" s={s} save={save}>
        <div className="muted small">
          <NavLink to="/admin/tools#comicinfo">{t("Write ComicInfo.xml into every CBZ now: Tools")}</NavLink>
        </div>
      </ChoiceSetting>
      <ChoiceSetting setting="ocr_enabled" s={s} save={save}>
        {sys && !sys.ocr_available && <div className="warn-text small">{t("Note: tesseract is not installed in this environment.")}</div>}
      </ChoiceSetting>
      <Toggle {...reg("fulltext_index")} checked={s.fulltext_index} onChange={(v) => save({ fulltext_index: v })} />
    </section>
  );
}

const WORD_LISTS = [
  "extra_publisher_aliases",
  "extra_non_publishers",
  "extra_shop_suffixes",
  "extra_source_tags",
  "extra_scan_words",
  "extra_tag_markers",
  "extra_tag_stop_words",
  "extra_book_tags",
  "extra_magazine_titles",
] as const;
type WordList = (typeof WORD_LISTS)[number];

/** The nine lists of the owner's words as one editor: pick a list, edit it. An address of one of them picks it. */
function Words({ s, save }: { s: Settings; save: SaveSettings }) {
  const { hash, state } = useLocation();
  const [list, setList] = useState<WordList>("extra_publisher_aliases");
  useEffect(() => {
    const hit = WORD_LISTS.find((k) => hash === `#set-${k}`);
    if (hit) setList(hit);
  }, [hash, state]);
  const own = (k: WordList) => s[k]?.length ?? 0;
  return (
    <>
      <p className="muted small">{t("The app ships general lists for reading file names and tags. Add what your own files need; the built-in entries stay.")}</p>
      <label className="field">
        <span>{t("List")}</span>
        <select value={list} onChange={(e) => setList(e.target.value as WordList)}>
          {WORD_LISTS.map((k) => (
            <option key={k} value={k}>
              {t(entry(k).label)}
              {own(k) > 0 ? ` (${own(k)})` : ""}
            </option>
          ))}
        </select>
      </label>
      <ListSetting key={list} {...reg(list)} value={s[list] ?? []} builtIn={s.shipped_lists?.[list]} onSave={(v) => save({ [list]: v })} />
    </>
  );
}

function Trash({ s, save }: { s: Settings; save: SaveSettings }) {
  const path = reg("trash_path");
  return (
    <section className="panel" id="trash">
      <div className="panel-title">{t("Trash")}</div>
      <p className="muted small">
        {path.hint} <NavLink to="/trash">{t("Open the trash")}</NavLink>
      </p>
      <NumberSetting {...reg("trash_retention_days")} value={s.trash_retention_days} suffix={t("days")} onSave={(v) => save({ trash_retention_days: v })} />
      <label className="toggle-row" id={path.id}>
        <div className="strong">{path.label}</div>
        <input className="num-input path-input" defaultValue={s.trash_path} onBlur={(e) => e.target.value !== s.trash_path && save({ trash_path: e.target.value })} />
      </label>
    </section>
  );
}

export default function FilesSection() {
  const { settings: s, save } = useSettings();
  const { data: sys } = useQuery({ queryKey: ["system"], queryFn: () => api.get<SystemInfo>("/admin/system"), refetchInterval: 10000 });
  if (!s) return <div className="page-loading" />;
  const own = WORD_LISTS.reduce((n, k) => n + (s[k]?.length ?? 0), 0);
  return (
    <div className="settings">
      <NewFiles s={s} save={save} sys={sys} />
      <InFiles s={s} save={save} sys={sys} />
      <div id="disks">
        <section className="panel">
          <div className="panel-title">{t("Cleaning up")}</div>
          <ChoiceSetting setting="auto_disk_cleanup" s={s} save={save}>
            <div className="muted small">
              <NavLink to="/admin/tools#cleanup">{t("See what would go, or clean up now: Tools")}</NavLink>
            </div>
          </ChoiceSetting>
        </section>
        <Trash s={s} save={save} />
        <ReaderCachePanel />
        <ThumbsPanel />
      </div>
      <Fold id="words" label={t("Own words for file names and tags")} note={own > 0 ? t("own entries: {n}", { n: own }) : undefined}>
        <Words s={s} save={save} />
      </Fold>
    </div>
  );
}

interface ReaderCacheDisk {
  mount: string;
  folder: string;
  free: number;
  total: number;
  current: boolean;
  is_data: boolean;
  holds_library: boolean;
  same_disk_as_listed: boolean;
}

interface ReaderCacheState {
  path: string;
  preferred: string | null;
  fallback: boolean;
  source: "admin" | "env" | "default";
  used: number;
  limit_mb: number | null;
  disks: ReaderCacheDisk[];
  /** a move job is queued or running: the old disk stays "in use" until it finishes */
  moving: boolean;
  job_id?: number;
}

const GB = 1024 * 1024 * 1024;

/** A folder the admin can put on another disk (reader cache, thumbnails): the disk list, the move as a job. */
function DiskChoice({
  id,
  kind,
  title,
  description,
  fallbackText,
  confirmTitle,
  confirmText,
  children,
}: {
  /** the element id (the settings search jumps to it) */
  id?: string;
  kind: "reader-cache" | "thumbs";
  title: string;
  description: string;
  fallbackText: string;
  confirmTitle: (disk: string) => string;
  confirmText: (folder: string) => string;
  children?: (st: ReaderCacheState) => ReactNode;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const [moving, setMoving] = useState<ReaderCacheDisk | null>(null);
  const { data: st } = useQuery({
    queryKey: [kind],
    queryFn: () => api.get<ReaderCacheState>(`/admin/${kind}`),
    refetchInterval: (q) => (q.state.data?.moving ? 5000 : false), // until the move job finishes
  });
  const busy = !!st?.moving;
  const wasBusy = useRef(false);
  useEffect(() => {
    if (wasBusy.current && !busy) qc.invalidateQueries({ queryKey: ["auth"] }); // the fallback notice may change
    wasBusy.current = busy;
  }, [busy, qc]);
  if (!st) return null;
  // called from Confirm, which reports a failure and keeps the dialog open
  const move = async (disk: ReaderCacheDisk) => {
    qc.setQueryData([kind], await api.put<ReaderCacheState>(`/admin/${kind}`, { mount: disk.mount }));
    toast(t("Moving — progress in the jobs panel"));
  };
  // one disk leaves nothing to choose: one line says where the folder is
  const current = st.disks.find((d) => d.current);
  const choice = st.disks.length > 1 || !current;
  const diskName = (d: ReaderCacheDisk) => (d.is_data ? t("Data folder (default)") : d.mount);

  return (
    <section className="panel" id={id}>
      <div className="panel-title">{title}</div>
      <Hint text={description} />
      {st.fallback && <div className="alert alert-warn">{fallbackText.replace("{path}", st.preferred ?? "")}</div>}
      {busy && <div className="alert alert-info">{t("Moving — progress in the jobs panel")}</div>}
      {!choice && current && (
        <p className="small break">
          {current.folder} <span className="muted">· {t("{free} free of {total}", { free: bytes(current.free), total: bytes(current.total) })}</span>
        </p>
      )}
      {choice && <div className="disk-list">
        {st.disks.map((d) => (
          <label key={d.mount} className={cx("disk-option", d.current && "current")}>
            <input type="radio" name={`${kind}-disk`} checked={d.current} disabled={busy} onChange={() => !d.current && setMoving(d)} />
            <div className="grow">
              <div className="strong break">
                {diskName(d)}
                {d.current && <span className="fmt fmt-read"> {t("in use")}</span>}
              </div>
              <div className="muted small break">{d.folder}</div>
              <div className="muted small">
                {t("{free} free of {total}", { free: bytes(d.free), total: bytes(d.total) })}
                {d.holds_library && <span className="warn-text"> · {t("library disk: the HDDs would not rest")}</span>}
                {d.same_disk_as_listed && <span> · {t("same disk as one above")}</span>}
              </div>
            </div>
          </label>
        ))}
      </div>}
      <p className="muted small">
        {t("A disk shows up here once it is mounted into the container (one line in docker-compose.yml).")}
      </p>
      {children?.(st)}
      {moving && (
        <Confirm
          title={confirmTitle(diskName(moving))}
          text={confirmText(moving.folder)}
          confirmLabel="Use this disk"
          onConfirm={() => move(moving)}
          onClose={() => setMoving(null)}
        />
      )}
    </section>
  );
}

/** Where comics are extracted for reading (pick a disk) and how much space they may take (slider). */
function ReaderCachePanel() {
  const qc = useQueryClient();
  const run = useRun();
  const [limitGb, setLimitGb] = useState<number | null>(null);
  const saveLimit = (gb: number) =>
    run(async () => {
      await api.put("/admin/settings", { extract_cache_mb: gb * 1024 });
      qc.invalidateQueries({ queryKey: ["reader-cache"] });
      qc.invalidateQueries({ queryKey: ["settings"] });
    }, t("Saved"));

  return (
    <DiskChoice
      id="set-reader_cache_path"
      kind="reader-cache"
      title={t("Reader cache")}
      description={t("A comic is extracted here once when you open it (with the reader's page thumbnails), so pages load fast and the library disks can sleep while you read. Put it on an SSD if you have one. Everything here is a working copy: it can be deleted at any time.")}
      fallbackText={t("The chosen disk ({path}) is not available. Comics are extracted into the data folder meanwhile; reading can be slower unless that is an SSD. It switches back by itself when the disk returns.")}
      confirmTitle={(disk) => t("Use {disk} for the reader cache?", { disk })}
      confirmText={(folder) => t("A folder {folder} is created there. Copies extracted so far are removed from the old place; comics are extracted again on their next read.", { folder })}
    >
      {(st) => {
        const current = st.disks.find((d) => d.current);
        // the slider goes up to what the chosen disk can hold (what is free + what the cache already uses)
        const maxGb = Math.max(1, Math.floor(((current?.free ?? 0) + st.used) / GB));
        const value = limitGb ?? Math.min(maxGb, Math.max(1, Math.round((st.limit_mb ?? 4096) / 1024)));
        return (
          <label className="field" id={entry("extract_cache_mb").anchor}>
            <span>
              {t("Size limit")}: <strong>{value} GB</strong> <span className="muted small">· {t("now used: {used}", { used: bytes(st.used) })}</span>
            </span>
            <input
              type="range"
              min={1}
              max={maxGb}
              step={1}
              value={Math.min(value, maxGb)}
              onChange={(e) => setLimitGb(Number(e.target.value))}
              onMouseUp={() => limitGb !== null && saveLimit(limitGb)}
              onTouchEnd={() => limitGb !== null && saveLimit(limitGb)}
              onKeyUp={() => limitGb !== null && saveLimit(limitGb)}
            />
            <span className="muted small">{t("When the limit is reached, the comics read longest ago are removed from the cache first.")}</span>
          </label>
        );
      }}
    </DiskChoice>
  );
}

/** Where covers and page previews are kept: a separate disk choice; moving carries them over. */
function ThumbsPanel() {
  return (
    <DiskChoice
      id="set-thumbs_path"
      kind="thumbs"
      title={t("Thumbnails (covers and page previews)")}
      description={t("Covers and page previews, built once from your files. Default: the data folder. Pick an SSD if the data folder is not on one.")}
      fallbackText={t("The chosen disk ({path}) is not available. Covers and page previews show again when it returns; they are not rebuilt from your files meanwhile.")}
      confirmTitle={(disk) => t("Use {disk} for thumbnails?", { disk })}
      confirmText={(folder) => t("A folder {folder} is created there and the covers and page previews are moved into it as a job. They keep showing from the old place until the move is done.", { folder })}
    >
      {(st) => <p className="muted small">{t("now used: {used}", { used: bytes(st.used) })}</p>}
    </DiskChoice>
  );
}
