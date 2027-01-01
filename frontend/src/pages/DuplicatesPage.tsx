import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Award, CalendarClock, Check, CheckCheck, EyeOff, Layers, Library, RefreshCw, ShieldCheck, Sparkles, Trash2, Undo2, X } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { api, serverText, type DuplicateGroup } from "../api";
import { Cover, Empty, FormatBadge } from "../components/Cards";
import { LoadError } from "../components/LoadError";
import Modal, { Confirm, TrashNote } from "../components/Modal";
import { useRun, useToast } from "../components/Toast";
import { bytes, comicTitle, cx, fileDate, newestIndex, pagesHint, pagesLabel, qualityParts, seriesLabel } from "../util";
import { t } from "../i18n";
import { bulkTrashToast, type BulkTrashResult } from "../trashToast";
import BestVersion from "../components/BestVersion";
import KeepBestDialog from "../components/KeepBestDialog";
import SizeLabel from "../components/SizeLabel";
import { bestTicked, smallerPicks } from "../duplicatePicks";

const REASON: Record<DuplicateGroup["reason"], { title: string; hint: string }> = {
  identical: { title: "Identical files", hint: "Same content byte for byte — keeping one is safe." },
  same_pages: {
    title: "Same pages",
    hint: "The same page images, only the metadata inside differs (ComicInfo.xml written, retagged or converted).",
  },
  same_issue: { title: "Same issue", hint: "Same series, format and number — e.g. CBR and CBZ, or different scans." },
  similar_cover: { title: "Very similar covers", hint: "Nearly identical cover and page count — check before removing." },
  other_series: {
    title: "One comic in two series?",
    hint: "Nearly identical cover and page count, but filed under two series. Nothing is ticked: compare them first. When the two series are one, merge them on the series page instead.",
  },
  // 0.56: books (a book's other formats and other file types are never listed here)
  book_isbn: { title: "Same ISBN", hint: "Two book entries with the same ISBN, in the same file type." },
  book_title: { title: "Same title and author", hint: "Same title and author, similar size, nothing says they are other editions." },
  book_edition: {
    title: "Other editions",
    hint: "Same title and author, but another ISBN, year or size: probably other editions. Nothing is ticked; keep them unless you are sure.",
  },
};

export default function DuplicatesPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const run = useRun();
  const [status, setStatus] = useState<"pending" | "ignored" | "resolved">("pending");
  const { data, isLoading, error, refetch, isFetching } = useQuery({
    queryKey: ["duplicates", status],
    queryFn: () => api.get<DuplicateGroup[]>(`/duplicates?status=${status}`),
  });
  const [choice, setChoice] = useState<Record<number, Set<number>>>({});
  const [busy, setBusy] = useState(false);

  // groups whose every copy the user chose to delete ("Delete all"): only these may lose their last copy
  const [removeAll, setRemoveAll] = useState<Set<number>>(new Set());
  const [askAll, setAskAll] = useState<DuplicateGroup | null>(null);
  const allTicked = (g: DuplicateGroup, picked = choice[g.id]) => !!picked && g.members.every((m) => picked.has(m.id));
  const forget = (group: number) => {
    if (!removeAll.has(group)) return;
    const next = new Set(removeAll);
    next.delete(group);
    setRemoveAll(next);
  };

  const toggle = (g: DuplicateGroup, comic: number) => {
    const s = new Set(choice[g.id] ?? []);
    if (s.has(comic)) s.delete(comic);
    else s.add(comic);
    setChoice({ ...choice, [g.id]: s });
    if (allTicked(g, s)) setAskAll(g); // the last copy just got ticked: ask before going on
    else forget(g.id);
  };
  // "Keep one (recommended)": the best copy stays (else the first one)
  const keepOne = (g: DuplicateGroup) => {
    const keep = g.best_id ?? g.members[0]?.id;
    const s = new Set(choice[g.id] ?? []);
    s.delete(keep);
    setChoice({ ...choice, [g.id]: s });
    forget(g.id);
    setAskAll(null);
  };
  const deleteAll = (g: DuplicateGroup) => {
    setRemoveAll(new Set(removeAll).add(g.id));
    setAskAll(null);
  };
  const clearChoice = () => {
    setChoice({});
    setRemoveAll(new Set());
  };

  const resolve = async (g: DuplicateGroup, body: { trash?: number[]; ignore?: boolean; allow_remove_all?: boolean }) => {
    setBusy(true);
    let res: BulkTrashResult = {};
    const ok = await run(async () => {
      res = await api.post<BulkTrashResult>(`/duplicates/${g.id}/resolve`, body);
    });
    setBusy(false);
    if (!ok) return;
    const refused = res.skipped ?? [];
    showSkipped(refused);
    if (body.ignore) toast(t("Marked as “not duplicates”"), "success");
    else if (!refused.length) toast(t("Selected files moved to trash"), "success");
    else {
      // some files were refused: the group stays with what is left, or closes with its last file
      const said = bulkTrashToast(res, body.trash?.length ?? 0, (text, params) => (params ? t(text, params) : serverText(text)));
      toast(said.text, said.kind);
    }
    setChoice(({ [g.id]: _done, ...others }) => others);
    forget(g.id);
    qc.invalidateQueries();
  };

  /** 0.59: "Keep as quality versions": the copies join one book as versions of its format (nothing is trashed) */
  const keepVersions = async (g: DuplicateGroup) => {
    setBusy(true);
    // a copy still in the Dump is filed into the book by the Dump's accept (a job): the group closes when it is in
    const ok = await run(
      () => api.post(`/duplicates/${g.id}/versions`),
      g.versions?.accept?.length ? t("The copy from the Dump is being filed into the book as a quality version") : t("Kept as quality versions of one book"),
    );
    setBusy(false);
    if (ok) qc.invalidateQueries();
  };

  /** a group marked "Not duplicates" comes back to "To decide" */
  const reopen = async (g: DuplicateGroup) => {
    setBusy(true);
    const ok = await run(() => api.post(`/duplicates/${g.id}/reopen`), t("The group is back under “To decide”"));
    setBusy(false);
    if (ok) qc.invalidateQueries();
  };

  // "Delete selected" over every group: the ticks above are the decisions; "Select all" decides the groups
  // nobody touched yet (everything but the best copy, never a protected file) and leaves the others as they are
  const groups = status === "pending" ? data ?? [] : [];
  const picks = groups
    .map((g) => ({ group: g, ids: g.members.filter((m) => choice[g.id]?.has(m.id)).map((m) => m.id) }))
    .filter((p) => p.ids.length);
  const pickedCount = picks.reduce((n, p) => n + p.ids.length, 0);
  const pickedSize = picks.reduce(
    (n, p) => n + p.group.members.filter((m) => p.ids.includes(m.id)).reduce((k, m) => k + (m.file_size || 0), 0),
    0,
  );
  const keepsNothing = picks.filter((p) => p.ids.length >= p.group.members.length);
  // copies in in-place libraries are hidden in the app, never moved to the trash
  const pickedInPlace = picks.reduce((n, p) => n + p.group.members.filter((m) => p.ids.includes(m.id) && m.in_place).length, 0)
  const allHidden = pickedCount > 0 && pickedInPlace === pickedCount;
  const notConfirmed = keepsNothing.filter((p) => !removeAll.has(p.group.id)); // never left so: the dialog asks first
  const selectAll = () => {
    const next = { ...choice };
    for (const g of groups) {
      if (next[g.id]?.size) continue; // already decided by hand
      const keep = g.best_id ?? g.members[0]?.id;
      next[g.id] = new Set(g.members.filter((m) => m.id !== keep && !m.protected).map((m) => m.id));
    }
    setChoice(next);
  };
  const selectable = groups.reduce((n, g) => {
    if (choice[g.id]?.size) return n + choice[g.id].size;
    const keep = g.best_id ?? g.members[0]?.id;
    return n + g.members.filter((m) => m.id !== keep && !m.protected).length;
  }, 0);
  // "Select smaller files": the largest copy of each group stays, also where "Select all" ticks nothing (two series)
  const smaller = smallerPicks(groups, choice);
  const bestGoes = bestTicked(groups, choice);
  const [confirmBulk, setConfirmBulk] = useState(false);
  const [keepBest, setKeepBest] = useState(false); // 0.51: "Keep the best, trash the rest" over the shown groups
  const [skipped, setSkipped] = useState<{ comic_id: number; reason: string; name: string }[]>([]);
  const showSkipped = (list: { comic_id: number; reason: string }[]) => {
    const names = new Map(groups.flatMap((g) => g.members.map((m) => [m.id, m.file_name] as const)));
    setSkipped(list.map((x) => ({ ...x, name: names.get(x.comic_id) ?? `#${x.comic_id}` })));
  };
  const bulkDelete = async () => {
    const res = await api.post<
      { trashed: number; groups: number; skipped: { comic_id: number; reason: string }[] } | { job_id: number; queued: number }
    >("/duplicates/trash-selected", {
      groups: picks.map((p) => ({
        group_id: p.group.id,
        comic_ids: p.ids,
        // only for a group whose every copy is ticked and the user chose "Delete all" for
        ...(p.ids.length >= p.group.members.length && removeAll.has(p.group.id) ? { allow_remove_all: true } : {}),
      })),
    });
    clearChoice();
    if ("job_id" in res) {
      setSkipped([]);
      toast(t("Moving {n} file(s) to the trash — progress in the jobs panel", { n: res.queued }));
    } else {
      showSkipped(res.skipped);
      toast(t("Moved {n} file(s) to the trash", { n: res.trashed }), "success");
    }
    qc.invalidateQueries();
  };

  const scan = async () => {
    if (await run(() => api.post("/duplicates/scan"))) toast(t("Looking for duplicates…"));
  };

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>{t("Duplicates")}</h1>
          <div className="muted">
            {t("Tick the files to remove (they go to the trash folder) or mark the group as “not duplicates”.")} <TrashNote />
          </div>
        </div>
        <button className="btn" onClick={scan}>
          <RefreshCw size={16} /> {t("Find duplicates")}
        </button>
      </div>
      <div className="segmented mb">
        {(
          [
            ["pending", "To decide"],
            ["ignored", "Ignored"],
            ["resolved", "Resolved"],
          ] as const
        ).map(([v, l]) => (
          <button key={v} className={cx(status === v && "active")} onClick={() => setStatus(v)}>
            {t(l)}
          </button>
        ))}
      </div>

      {status === "pending" && !!groups.length && (
        <div className="toolbar">
          <button className="btn btn-small" onClick={selectAll} disabled={busy}>
            <CheckCheck size={14} /> {t("Select all ({n})", { n: selectable })}
          </button>
          <button
            className="btn btn-small"
            onClick={() => setChoice({ ...choice, ...smaller.picks })}
            disabled={busy || !smaller.files}
            title={t("Ticks every copy but the largest file of each group, also in groups of two series. Protected files, the copy marked “Best quality” and files of a clearly different length are left out.")}
          >
            <CheckCheck size={14} /> {t("Select smaller files ({n})", { n: smaller.files })}
          </button>
          <button className="btn btn-small" onClick={clearChoice} disabled={busy || !pickedCount}>
            <X size={14} /> {t("Clear selection")}
          </button>
          <span className="muted small">
            {t("Select all keeps the best copy of each group; groups you already ticked stay as they are.")}
            {smaller.left > 0 && <> {t("Groups to compare yourself (the smaller file has the better quality, or the lengths differ much): {n}.", { n: smaller.left })}</>}
          </span>
          <div className="grow" />
          <button className="btn btn-small" onClick={() => setKeepBest(true)} disabled={busy}>
            <Sparkles size={14} /> {t("Keep the best, trash the rest")}
          </button>
        </div>
      )}
      {!!skipped.length && (
        <div className="panel">
          <div className="panel-title">
            <ShieldCheck size={16} /> {t("Skipped ({n})", { n: skipped.length })}
            <div className="grow" />
            <button className="icon-btn small" onClick={() => setSkipped([])} aria-label={t("Close")} title={t("Close")}>
              <X size={14} />
            </button>
          </div>
          <ul className="small">
            {skipped.map((x) => (
              <li key={x.comic_id}>
                <span className="strong">{x.name}</span> — {serverText(x.reason)}
              </li>
            ))}
          </ul>
        </div>
      )}

      {isLoading ? (
        <div className="page-loading" />
      ) : error && !data ? (
        <LoadError error={error} onRetry={refetch} busy={isFetching} />
      ) : !data?.length ? (
        <Empty>{status === "pending" ? t("No duplicates to review.") : t("Nothing here.")}</Empty>
      ) : (
        data.map((g) => {
          const picked = choice[g.id] ?? new Set<number>();
          const noneLeft = status === "pending" && allTicked(g, picked);
          return (
            <section key={g.id} className={cx("panel dup-group", noneLeft && "dup-none-left")}>
              <div className="panel-title">
                {t(REASON[g.reason].title)}
                {!!g.size && <span className="fmt dup-size">{t("Largest file: {size}", { size: bytes(g.size) })}</span>}
                <span className="muted small"> — {t(REASON[g.reason].hint)}</span>
              </div>
              {noneLeft && (
                <div className="dup-warning small">
                  <AlertTriangle size={14} /> {t("No copy of this file will be left")}
                </div>
              )}
              <div className="dup-members">
                {g.members.map((m, i) => (
                  <div key={m.id} className={cx("dup-member", !m.is_dump && "in-library", picked.has(m.id) && "to-trash")}>
                    <Link to={`/comic/${m.id}`}>
                      <Cover src={m.cover_url} alt={m.file_name} />
                    </Link>
                    <div className="dup-info">
                      {!m.is_dump && (
                        <div>
                          <span className="fmt fmt-library" title={t("This copy is already in a library (not in the Dump)")}>
                            <Library size={12} /> {t("In library")}: {m.library_name}
                          </span>
                        </div>
                      )}
                      <div className="strong">
                        {comicTitle(m)} <FormatBadge format={m.format} kind={m.library_kind} />
                        {g.best_id === m.id ? (
                          <span
                            className="fmt fmt-best"
                            title={m.quality_reason?.length ? t("Best version: {why}", { why: m.quality_reason.map((p) => (p.endsWith(" (F)") ? `${t(p.slice(0, -4))} (F)` : t(p))).join(" · ") }) : t("Most pages, then sharper pages, a better source, a larger file")}
                          >
                            <Award size={12} /> {t("Best quality")}
                          </span>
                        ) : (
                          m.lower_quality && <BestVersion marks={{ lower_quality: true }} />
                        )}
                        {newestIndex(g.members.map((x) => x.original_date)) === i && (
                          <span className="fmt fmt-newer" title={t("The newest file date (as the file came in, before any change by the app)")}>
                            <CalendarClock size={12} /> {t("Newer file")}
                          </span>
                        )}
                      </div>
                      {g.reason === "other_series" && m.series_id != null && (
                        <div className="small">
                          {t("Series")}: <Link to={`/series/${m.series_id}`}>{seriesLabel(m)}</Link>
                        </div>
                      )}
                      <div className="small break">{m.path}</div>
                      <div className="muted small">
                        {m.library_name} · {bytes(m.file_size)}
                        {pagesLabel(m) && <> · <span title={pagesHint(m)}>{pagesLabel(m)}</span></>} · {m.file_ext.replace(".", "").toUpperCase()}
                        {m.year ? ` · ${m.year}` : ""}
                      </div>
                      {m.size_label && (
                        <div>
                          <SizeLabel label={m.size_label} size={m.file_size} />
                        </div>
                      )}
                      <div className="muted small">
                        {t("File date")}: {fileDate(m.original_date)}
                      </div>
                      {qualityParts(m.quality).length > 0 && <div className="muted small">{qualityParts(m.quality).join(" · ")}</div>}
                      {status === "pending" && m.protected && (
                        <div className="small ok-text">
                          <ShieldCheck size={12} /> {t("Protected")}: {serverText(m.refused ?? m.protected)}
                        </div>
                      )}
                      {status === "pending" && (
                        <label className="check">
                          <input type="checkbox" checked={picked.has(m.id)} onChange={() => toggle(g, m.id)} />
                          {m.in_place ? t("Hide this copy (the file stays in place)") : t("Remove this file (to trash)")}
                        </label>
                      )}
                    </div>
                  </div>
                ))}
              </div>
              {status === "pending" && (
                <div className="row gap-s wrap">
                  <button
                    className="btn btn-danger"
                    disabled={busy || !picked.size || (picked.size >= g.members.length && !removeAll.has(g.id))}
                    onClick={() =>
                      resolve(g, { trash: [...picked], ...(noneLeft && removeAll.has(g.id) ? { allow_remove_all: true } : {}) })
                    }
                  >
                    <Check size={16} /> {t("Remove selected ({n})", { n: picked.size })}
                  </button>
                  <button className="btn" disabled={busy} onClick={() => resolve(g, { ignore: true })}>
                    <EyeOff size={16} /> {t("Not duplicates")}
                  </button>
                  {g.versions && (
                    <button
                      className="btn"
                      disabled={busy || !g.versions.ok}
                      title={
                        !g.versions.ok
                          ? serverText(g.versions.reason ?? "")
                          : g.versions.accept?.length
                            ? t("Keep every copy as a quality version of one book (at most 3 per format); the copy in the Dump is moved into the library")
                            : t("Keep every copy as a quality version of one book (at most 3 per format)")
                      }
                      onClick={() => keepVersions(g)}
                    >
                      <Layers size={16} /> {t("Keep as quality versions")}
                    </button>
                  )}
                </div>
              )}
              {status === "ignored" && (
                <div className="row gap-s wrap">
                  <button className="btn" disabled={busy} onClick={() => reopen(g)}>
                    <Undo2 size={16} /> {t("Decide again")}
                  </button>
                </div>
              )}
              {status === "pending" && g.versions && !g.versions.ok && g.versions.reason && (
                <div className="muted small">{serverText(g.versions.reason)}</div>
              )}
            </section>
          );
        })
      )}
      {status === "pending" && pickedCount > 0 && (
        <div className="bulk-bar">
          <span className="strong">{t("{n} file(s) selected", { n: pickedCount })}</span>
          <span className="muted small">
            {bytes(pickedSize)} · {t("{n} group(s)", { n: picks.length })}
          </span>
          <div className="grow" />
          {bestGoes > 0 && (
            <span className="warn-text small">
              <AlertTriangle size={14} /> {t("Groups in which the ticked copy is the one marked “Best quality”: {n}", { n: bestGoes })}
            </span>
          )}
          {keepsNothing.length > 0 && (
            <span className="dup-warning small">
              <AlertTriangle size={14} /> {t("Groups with no copy left: {n}", { n: keepsNothing.length })}
            </span>
          )}
          <button className="btn btn-small" onClick={clearChoice}>
            <X size={14} /> {t("Clear selection")}
          </button>
          <button className="btn btn-small btn-danger" onClick={() => setConfirmBulk(true)} disabled={busy || notConfirmed.length > 0}>
            {allHidden ? <EyeOff size={14} /> : <Trash2 size={14} />} {allHidden ? t("Hide selected ({n})", { n: pickedCount }) : t("Delete selected ({n})", { n: pickedCount })}
          </button>
          {notConfirmed.length > 0 && <span className="warn-text small">{t("Keep at least one copy")}</span>}
        </div>
      )}
      {confirmBulk && (
        <Confirm
          title={allHidden ? t("Hide {n} items?", { n: pickedCount }) : t("Move {n} file(s) to the trash?", { n: pickedCount })}
          text={
            <>
              <p>{t("{n} file(s), {size} in total, from {g} group(s) go to the trash. You can restore them from the trash.", { n: pickedCount, size: bytes(pickedSize), g: picks.length })}</p>
              {pickedInPlace > 0 && (
                <p className="strong">{t("{n} of them are in libraries that keep their files in place: they are only hidden in the app (restore them from the trash page), their files stay where they are.", { n: pickedInPlace })}</p>
              )}
              {bestGoes > 0 && (
                <p className="warn-text">
                  <AlertTriangle size={14} /> {t("Groups in which the ticked copy is the one marked “Best quality”: {n}", { n: bestGoes })}
                </p>
              )}
              {keepsNothing.length > 0 && (
                <div className="dup-warning">
                  <p className="strong">
                    <AlertTriangle size={14} /> {t("These groups lose every copy (you chose “Delete all”):")}
                  </p>
                  <ul className="small">
                    {keepsNothing.map((p) => (
                      <li key={p.group.id}>
                        {comicTitle(p.group.members[0])} — {t("{n} file(s)", { n: p.ids.length })}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              <p className="muted small">
                {keepsNothing.length > 0
                  ? t("Every file is checked again: another format of a book, an attachment and another language are skipped.")
                  : t("Every file is checked again: another format of a book, an attachment, another language and a group's last copy are skipped.")}
              </p>
              <p className="muted small">
                <TrashNote />
              </p>
            </>
          }
          confirmLabel={allHidden ? "Hide" : "Move to trash"}
          danger={!allHidden}
          onConfirm={bulkDelete}
          onClose={() => setConfirmBulk(false)}
        />
      )}
      {keepBest && (
        <KeepBestDialog groups={groups} onClose={() => setKeepBest(false)} onDone={clearChoice} />
      )}
      {askAll && (
        <Modal
          title={t("Every copy selected")}
          onClose={() => keepOne(askAll)}
          footer={
            <>
              <button className="btn btn-primary" onClick={() => keepOne(askAll)}>
                <ShieldCheck size={16} /> {t("Keep one (recommended)")}
              </button>
              <button className="btn btn-danger" onClick={() => deleteAll(askAll)}>
                <Trash2 size={16} /> {t("Delete all")}
              </button>
            </>
          }
        >
          <div className="prose">
            <p className="strong">
              {t("You are selecting every copy of this file: after removing, none will be left. Delete all occurrences?")}
            </p>
            <p className="muted small">
              {t("“Keep one” leaves the best copy ({name}).", {
                name: (askAll.members.find((m) => m.id === askAll.best_id) ?? askAll.members[0])?.file_name ?? "",
              })}{" "}
              <TrashNote />
            </p>
          </div>
        </Modal>
      )}
    </div>
  );
}
