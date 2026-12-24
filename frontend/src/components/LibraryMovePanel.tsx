// Admin -> Libraries -> "Move to another folder / disk" (backend services/library_move.py, api/library_moves.py):
// the dialog that starts a move (two modes) and the panel of a move under way, unfinished or with its old copy left.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, Download, Play, RefreshCw, TriangleAlert, X } from "lucide-react";
import { useState } from "react";
import { api, serverText, type AdminLibrary, type LibraryMove, type MoveFile } from "../api";
import { t } from "../i18n";
import { contentWarning, etaLabel, guardAsk, moveHeadline, moveProgress, offersGuardList, problemCount, stateFiles, startBlocked, vanishedLines } from "../libraryMove";
import { bytes } from "../util";
import Modal, { Confirm } from "./Modal";
import { ProgressBar } from "./Progress";
import { useRun } from "./Toast";

export function useLibraryMoves() {
  return useQuery({
    queryKey: ["library-moves"],
    queryFn: () => api.get<LibraryMove[]>("/admin/library-moves"),
    // a running move is followed every 2 s; otherwise the jobs dock's refresh is enough
    refetchInterval: (q) => (q.state.data?.some((m) => m.busy) ? 2000 : 30000),
  });
}

/** "Move to another folder / disk": the new folder and how the files get there. */
export function MoveDialog({ lib, onClose }: { lib: AdminLibrary; onClose: () => void }) {
  const qc = useQueryClient();
  const run = useRun();
  const [target, setTarget] = useState("");
  const [mode, setMode] = useState<"copy" | "manual">("copy");
  const [contentCheck, setContentCheck] = useState(false);
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    const ok = await run(
      () => api.post(`/admin/libraries/${lib.id}/move`, { target: target.trim(), mode, content_check: contentCheck }),
      mode === "copy" ? t("Measuring the library…") : t("Checking the new folder…"),
    );
    setBusy(false);
    if (ok) {
      qc.invalidateQueries({ queryKey: ["library-moves"] });
      qc.invalidateQueries({ queryKey: ["admin-libraries"] });
      onClose();
    }
  };
  return (
    <Modal title={t("Move “{name}” to another folder or disk", { name: lib.name })} onClose={onClose}>
      <p className="muted small">
        {t("Now in")}: <code>{lib.path}</code>
      </p>
      <label className="field">
        <span>{t("New folder")}</span>
        <input className="wide" value={target} onChange={(e) => setTarget(e.target.value)} placeholder="/library/Comics" />
      </label>
      <fieldset className="move-modes">
        <label className="row">
          <input type="radio" name="move-mode" checked={mode === "copy"} onChange={() => setMode("copy")} />
          <span>
            <strong>{t("The app moves the files")}</strong>
            <br />
            <span className="muted small">
              {t("The app measures the library and the free space first, then copies every file (also your notes, sidecars and covers), checks each copy and switches the library over. The old folder stays until you remove it.")}
            </span>
          </span>
        </label>
        <label className="row">
          <input type="radio" name="move-mode" checked={mode === "manual"} onChange={() => setMode("manual")} />
          <span>
            <strong>{t("I moved the files myself")}</strong>
            <br />
            <span className="muted small">
              {t("The app checks that every file it knows is in the new folder with the same path and size, lists what is missing and switches the library only on your click. The old folder is never touched.")}
            </span>
          </span>
        </label>
      </fieldset>
      {mode === "manual" && (
        <label className="row small">
          <input type="checkbox" checked={contentCheck} onChange={(e) => setContentCheck(e.target.checked)} />
          {t("Also compare the contents with the old folder (slower: reads every file twice)")}
        </label>
      )}
      {lib.is_dump && <p className="muted small">{t("The Dump moves like a library; files waiting there keep their proposals.")}</p>}
      <div className="row mt">
        <button className="btn" onClick={onClose}>
          {t("Cancel")}
        </button>
        <button className="btn btn-primary" disabled={!target.trim() || busy} onClick={submit}>
          {mode === "copy" ? t("Measure") : t("Check the new folder")}
        </button>
      </div>
    </Modal>
  );
}

function Problems({ move, open }: { move: LibraryMove; open?: boolean }) {
  const n = problemCount(move);
  const { data } = useQuery({
    queryKey: ["library-moves", move.id, "files", n],
    queryFn: () => api.get<{ files: MoveFile[]; limit: number }>(`/admin/library-moves/${move.id}/files?state=problems`),
    enabled: n > 0,
  });
  if (n === 0) return null;
  return (
    <details className="move-problems" open={open}>
      <summary className="warn-text small">
        {move.mode === "manual" ? t("Missing or different files: {n}", { n }) : t("Files that cannot be moved: {n}", { n })}
      </summary>
      <ul className="small">
        {data?.files.map((f) => (
          <li key={f.rel}>
            <code>{f.rel}</code> — {f.error ? serverText(f.error) : f.state}
          </li>
        ))}
      </ul>
      {data && n > data.files.length && <p className="muted small">{t("The first {n} are shown; the download has them all.", { n: data.files.length })}</p>}
      <a className="btn btn-small" href={`/api/admin/library-moves/${move.id}/files?state=problems&download=1`}>
        <Download size={14} /> {t("Download the list")}
      </a>
    </details>
  );
}

function Plan({ move }: { move: LibraryMove }) {
  const plan = move.plan;
  if (!plan) return null;
  if (plan.error) return <p className="warn-text small">{serverText(plan.error)}</p>;
  return (
    <div className="small">
      <p>
        {t("Library size")}: <strong>{bytes(plan.bytes ?? 0)}</strong> ({t("{n} files", { n: plan.files ?? 0 })}, {t("{n} folders", { n: plan.folders ?? 0 })})
        <br />
        {t("Free in the new folder")}: <strong>{bytes(plan.free ?? 0)}</strong> · {t("needed with a safety margin")}: <strong>{bytes(plan.required ?? 0)}</strong>
      </p>
      {plan.fits === false && <p className="warn-text">{t("There is not enough free space in the new folder.")}</p>}
      {(plan.excluded_count ?? 0) > 0 && (
        <p className="muted">
          {t("Not moved (system folders, snapshots, recycle bins)")}: {(plan.excluded ?? []).join(", ")}
        </p>
      )}
      {(plan.unstorable ?? []).length > 0 && (
        <ul className="warn-text">
          {plan.unstorable!.map((u) => (
            <li key={u.rel}>
              <code>{u.rel}</code> — {serverText(u.error)}
            </li>
          ))}
        </ul>
      )}
      {(plan.warnings ?? []).map((w) => (
        <p key={w} className="warn-text">
          <TriangleAlert size={14} /> {serverText(w)}
        </p>
      ))}
    </div>
  );
}

function Report({ move }: { move: LibraryMove }) {
  const r = move.result as Record<string, number | unknown[] | string | boolean> | null;
  if (!r) return null;
  const left = typeof r.left_files === "number" ? r.left_files : null;
  const vanished = vanishedLines(r, t);
  const firsts = (r.vanished as { kept_first?: string[]; unsure_first?: string[]; damaged_first?: string[]; gone_first?: string[] } | undefined) ?? {};
  return (
    <div className="small muted">
      {vanished
        .filter((line) => line.loud)
        .map((line) => (
          <p key={line.text} className="warn-text">
            <TriangleAlert size={14} /> {line.text}
          </p>
        ))}
      {vanished.length > 0 && (
        <details className="warn-text">
          <summary>{vanished.map((line) => line.text).join(" · ")}</summary>
          <ul>
            {[...(firsts.damaged_first ?? []), ...(firsts.unsure_first ?? []), ...(firsts.kept_first ?? []), ...(firsts.gone_first ?? [])].map((x) => (
              <li key={x}>
                <code>{x}</code>
              </li>
            ))}
          </ul>
          <a className="btn btn-small" href={`/api/admin/library-moves/${move.id}/files?state=vanished&download=1`}>
            <Download size={14} /> {t("Download the list")}
          </a>
        </details>
      )}
      {typeof r.checked === "number" && move.mode === "copy" && move.status === "copying" && (
        <p>
          {t("Last check: {a} fine, {b} to copy again", { a: Number(r.fine ?? 0), b: Number(r.again ?? 0) })}
          {Number(r.damaged ?? 0) > 0 && ` · ${t("kept copies that changed in the new folder: {n}", { n: Number(r.damaged) })}`}
        </p>
      )}
      {typeof r.checked === "number" && move.mode === "manual" && (
        <p>
          {r.checked === 1
            ? t("Checked 1 file: {b} missing, {c} different", { b: Number(r.missing ?? 0), c: Number(r.different ?? 0) })
            : t("Checked {a} files: {b} missing, {c} different", { a: r.checked, b: Number(r.missing ?? 0), c: Number(r.different ?? 0) })}
          {r.content_check ? ` · ${t("contents compared: {n}", { n: Number(r.compared ?? 0) })}` : ` · ${t("names and sizes only, contents not compared")}`}
          {r.content_check && Number(r.not_compared ?? 0) > 0 ? ` · ${t("not compared (names and sizes only): {n}", { n: Number(r.not_compared) })}` : ""}
        </p>
      )}
      {typeof r.removed === "number" && move.status === "cancelled" && <p>{t("Removed from the new folder: {n} files", { n: r.removed })}</p>}
      {typeof r.removed === "number" && (move.status === "done" || move.status === "switched") && move.mode === "copy" && (
        <p>
          {t("Old copy removed: {n} files, {size}", { n: r.removed, size: bytes(Number(r.freed ?? 0)) })}
          {left ? ` · ${t("left in the old folder: {n} files, {size}", { n: left, size: bytes(Number(r.left_bytes ?? 0)) })}` : ""}
        </p>
      )}
      {Array.isArray(r.kept) && r.kept.length > 0 && (
        <details>
          <summary>{t("Kept, not removed: {n}", { n: Number(r.kept_count ?? r.kept.length) })}</summary>
          <ul>
            {(r.kept as { rel: string; error: string }[]).map((k) => (
              <li key={k.rel}>
                <code>{k.rel || "/"}</code> — {serverText(k.error)}
              </li>
            ))}
          </ul>
        </details>
      )}
      {Array.isArray(r.left) && r.left.length > 0 && (
        <details>
          <summary>{t("What is left in the old folder")}</summary>
          <ul>
            {(r.left as string[]).map((x) => (
              <li key={x}>
                <code>{x}</code>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

type Ask = "start" | "cancel" | "remove_old" | "switch" | "confirm_gone" | null;

/** One move: what it does, its numbers and the actions it offers. */
export function MovePanel({ move }: { move: LibraryMove }) {
  const qc = useQueryClient();
  const runRequest = useRun();
  const [ask, setAsk] = useState<Ask>(null);
  const [removePartial, setRemovePartial] = useState(false);
  const [acceptMissing, setAcceptMissing] = useState(false);
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["library-moves"] });
    qc.invalidateQueries({ queryKey: ["admin-libraries"] });
    qc.invalidateQueries({ queryKey: ["jobs"] });
  };
  const post = async (path: string, ok: string, body: unknown = {}) => {
    const done = await runRequest(() => api.post(`/admin/library-moves/${move.id}/${path}`, body), ok);
    if (done) refresh();
    return done;
  };
  const p = moveProgress(move);
  const copying = move.mode === "copy" && (move.status === "copying" || move.status === "switched" || move.status === "done");
  const missing = problemCount(move);
  const blocked = startBlocked(move);
  const has = (a: LibraryMove["actions"][number]) => move.actions.includes(a);
  const guard = has("confirm_gone") && move.guard ? guardAsk(move.guard, t) : null;
  // manual mode checked (some files) by name and size only: the switch dialog says so; it offers the full compare
  // when none was asked for
  const contents = move.mode === "manual" ? contentWarning(move.result as Record<string, unknown> | null) : { kind: "none" as const, n: 0 };
  const sizesOnly = contents.kind === "sizes";
  return (
    <div className="move-panel panel-inset">
      <div className="row wrap">
        <strong>{move.library}</strong>
        <code className="small">{move.source}</code>
        <ArrowRight size={14} aria-hidden="true" />
        <code className="small">{move.target}</code>
        <span className="muted small">{move.mode === "copy" ? t("the app moves the files") : t("files moved by hand")}</span>
      </div>
      <p className={move.status === "copying" && !move.busy ? "warn-text" : undefined}>{moveHeadline(move, t, serverText)}</p>
      {move.status === "planned" && <Plan move={move} />}
      {blocked && (
        <p className="warn-text small">
          <TriangleAlert size={14} /> {t("The copy cannot start until these problems are fixed: fix the files listed below on the disk, then measure again.")}
        </p>
      )}
      {copying && move.status !== "done" && (
        <div className="small">
          <ProgressBar value={p.fraction} />
          <p>
            {t("{a} of {b} files", { a: p.filesDone, b: p.filesTotal })} · {bytes(p.bytesDone)} / {bytes(p.bytesTotal)}
            {p.speed > 0 && ` · ${bytes(p.speed)}/s`}
            {p.etaS !== null && ` · ${t("about {time} left", { time: etaLabel(p.etaS, t) })}`}
          </p>
          {p.current && (
            <p className="muted ellipsis">
              {t("Now")}: <code>{p.current}</code>
            </p>
          )}
          {!move.busy && move.status === "copying" && (
            <p className="muted">
              {t("Copied and verified")}: {move.counts.done?.files ?? 0} · {t("still to copy")}: {move.counts.pending?.files ?? 0} ·{" "}
              {t("failed")}: {move.counts.failed?.files ?? 0}
              {stateFiles(move.counts, "kept", "gone", "damaged") > 0 && (
                <>
                  {" · "}
                  <a href={`/api/admin/library-moves/${move.id}/files?state=vanished&download=1`}>
                    {t("no longer in the library's folder: {n}", { n: stateFiles(move.counts, "kept", "gone", "damaged") })}
                  </a>
                </>
              )}
              {stateFiles(move.counts, "damaged") > 0 && (
                <span className="warn-text">
                  {" · "}
                  {t("their kept copies changed in the new folder: {n}", { n: stateFiles(move.counts, "damaged") })}
                </span>
              )}
            </p>
          )}
        </div>
      )}
      {move.status === "switched" && !move.busy && (
        <p className="small">
          {t("Old copy at {path}, {size}", { path: move.source, size: bytes(move.old_bytes ?? 0) })}
        </p>
      )}
      {move.status === "switched" && !move.busy && move.old_copy_problem && (
        <p className="warn-text small">
          <TriangleAlert size={14} /> {t("“Remove the old copy” would delete nothing now")}: {serverText(move.old_copy_problem)}
        </p>
      )}
      {move.status === "switched" && !move.busy && move.message && !move.old_copy_problem && (
        <p className="warn-text small">{serverText(move.message)}</p>
      )}
      <Problems move={move} open={blocked} />
      <Report move={move} />
      <div className="row wrap">
        {has("start") && (
          <button className="btn btn-primary btn-small" onClick={() => setAsk("start")} disabled={move.plan?.fits === false}>
            <Play size={14} /> {t("Start the copy")}
          </button>
        )}
        {has("continue") && (
          <button className="btn btn-primary btn-small" onClick={() => post("continue", t("The copy continues"))}>
            <Play size={14} /> {t("Continue the copy")}
          </button>
        )}
        {(has("measure") || has("check") || has("verify")) && (
          <button
            className="btn btn-small"
            onClick={() =>
              has("measure") ? post("measure", t("Measuring the library…")) : post("verify", t("Checking again…"), has("check") ? {} : undefined)
            }
          >
            <RefreshCw size={14} /> {has("measure") ? t("Measure again") : t("Check again")}
          </button>
        )}
        {has("switch") && (
          <button className="btn btn-primary btn-small" onClick={() => setAsk("switch")}>
            {t("Switch the library to the new folder")}
          </button>
        )}
        {has("remove_old") && (
          <button className="btn btn-danger btn-small" onClick={() => setAsk("remove_old")} disabled={!!move.old_copy_problem}>
            {t("Remove the old copy")}
          </button>
        )}
        {has("keep_old") && (
          <button className="btn btn-small" onClick={() => post("keep-old", t("The old copy stays where it is"))}>
            {t("Keep the old copy")}
          </button>
        )}
        {guard && (
          <button className="btn btn-small btn-danger-ghost" onClick={() => setAsk("confirm_gone")}>
            <TriangleAlert size={14} /> {guard.label}
          </button>
        )}
        {has("cancel") && (
          <button className="btn btn-small btn-danger-ghost" onClick={() => setAsk("cancel")}>
            <X size={14} /> {t("Cancel the move")}
          </button>
        )}
      </div>
      {ask === "start" && (
        <Confirm
          title={t("Start copying “{name}”?", { name: move.library ?? "" })}
          confirmLabel="Start the copy"
          text={
            <>
              <p>
                {t("{size} will be copied to {path}.", { size: bytes(move.plan?.bytes ?? 0), path: move.target })}{" "}
                {t("Free there: {free}; needed with a safety margin: {need}.", { free: bytes(move.plan?.free ?? 0), need: bytes(move.plan?.required ?? 0) })}
              </p>
              <p className="warn-text">
                <TriangleAlert size={14} />{" "}
                {t("This can take a long time (hours for a large library on hard disks). Meanwhile the library is read-only: no uploads, no Dump accepts into it, no trash moves, and other jobs that change files wait. Reading keeps working.")}
              </p>
              <p className="warn-text">
                {t("Do not switch the app or the machine off and do not stop the job unless you must. If it happens anyway, nothing is lost: the copy continues where it stopped, and the library stays in its old folder until the copy is complete and verified.")}
              </p>
            </>
          }
          onConfirm={() => post("start", t("The copy has started"))}
          onClose={() => setAsk(null)}
        />
      )}
      {ask === "remove_old" && (
        <Confirm
          title={t("Remove the old copy?")}
          danger
          confirmLabel="Remove the old copy"
          text={
            <>
              <p>{t("Removes {size} from {path}: only files that were verified in the new folder and have not changed since. Anything else stays there and is listed.", { size: bytes(move.old_bytes ?? 0), path: move.source })}</p>
              <p className="muted small">{t("Before each file is deleted, its copy in the new folder and the old file itself are read back and compared with the checksum taken during the copy, so this reads both copies once. Nothing is deleted when the old folder leads to the new one (a link or the same disk mounted twice) or when a library or one of the app's folders uses it.")}</p>
              <p className="muted small">{t("A backup made before the move points at the old folder: after restoring it, use “I moved the files myself” with the new folder.")}</p>
            </>
          }
          onConfirm={() => post("remove-old", t("Removing the old copy…"))}
          onClose={() => setAsk(null)}
        />
      )}
      {ask === "cancel" && (
        <Confirm
          title={t("Cancel the move?")}
          danger
          confirmLabel="Cancel the move"
          text={
            <>
              <p>{t("The library stays in its folder; nothing there is touched.")}</p>
              {move.mode === "copy" && (
                <label className="row small">
                  <input type="checkbox" checked={removePartial} onChange={(e) => setRemovePartial(e.target.checked)} />
                  {t("Also remove the partial copy from the new folder (only files this move wrote)")}
                </label>
              )}
              {move.mode === "copy" && !removePartial && (
                <p className="muted small">{t("Kept, the partial copy is taken up again by a later move of this library into the same folder.")}</p>
              )}
              {move.mode === "copy" && removePartial && (
                <p className="muted small">
                  {t("Nothing is removed while the library's folder is not the folder the move measured (a disk that is not mounted). Before each copy is removed, its original is read again in full and compared with the checksum taken during the copy, so this takes about as long as the copy did. A copy whose original is gone, changed, cannot be read or reads back different stays and is listed: it may be the only copy left.")}
                </p>
              )}
            </>
          }
          onConfirm={() => post("cancel", t("Move cancelled"), { remove_partial: removePartial })}
          onClose={() => setAsk(null)}
        />
      )}
      {ask === "confirm_gone" && guard && move.guard && (
        <Confirm
          title={guard.title}
          danger
          confirmLabel={move.guard.kind === "identity" ? "The folder is right" : move.guard.kind === "damaged" ? "Switch with these copies as they are" : "These files were removed on purpose"}
          text={
            <>
              <p>{guard.text}</p>
              {(move.guard.sample ?? []).length > 0 && (
                <ul className="small">
                  {move.guard.sample!.map((x) => (
                    <li key={x}>
                      <code>{x}</code>
                    </li>
                  ))}
                  {(move.guard.count ?? 0) > move.guard.sample!.length && <li className="muted">{t("… and {n} more (all of them are in the app log)", { n: (move.guard.count ?? 0) - move.guard.sample!.length })}</li>}
                </ul>
              )}
              {offersGuardList(move.guard) && (
                <a className="btn btn-small" href={`/api/admin/library-moves/${move.id}/guard-list`}>
                  <Download size={14} /> {t("Download the full list ({n} files)", { n: move.guard.count ?? 0 })}
                </a>
              )}
              <p className="muted small">{t("The confirmation covers exactly these files (or this folder): if other files go, or the folder changes again, the move stops and asks again.")}</p>
            </>
          }
          onConfirm={() =>
            post("confirm-gone", t("Confirmed: the move goes on"), { kind: move.guard!.kind, count: move.guard!.count ?? 0, token: move.guard!.token ?? "" })
          }
          onClose={() => setAsk(null)}
        />
      )}
      {ask === "switch" && (
        <Confirm
          title={t("Switch the library to the new folder?")}
          confirmLabel="Switch"
          disabled={missing > 0 && !acceptMissing}
          text={
            <>
              <p>{t("The library will use {path}. Reading progress, covers and metadata stay.", { path: move.target })}</p>
              {contents.kind === "partial" && (
                <p className="warn-text small">
                  <TriangleAlert size={14} />{" "}
                  {t("The contents of {n} files could not be compared (the old folder no longer has them, or they could not be read): only their names and sizes were checked, so a damaged or empty copy of the right size would pass.", { n: contents.n })}
                </p>
              )}
              {sizesOnly && (
                <div className="warn-text small">
                  <p>
                    <TriangleAlert size={14} /> {t("Only names and sizes were compared, not the contents: a file of the right size whose contents are damaged or empty (an interrupted copy) would pass. If you have the time, compare the contents first (every file is read in both folders).")}
                  </p>
                  <button
                    className="btn btn-primary btn-small"
                    onClick={async () => {
                      if (await post("verify", t("Checking again…"), { content_check: true })) setAsk(null);
                    }}
                  >
                    <RefreshCw size={14} /> {t("Compare the contents first")}
                  </button>
                </div>
              )}
              {missing > 0 && (
                <label className="row small warn-text">
                  <input type="checkbox" checked={acceptMissing} onChange={(e) => setAcceptMissing(e.target.checked)} />
                  {t("Switch anyway: {n} missing or different files become missing files", { n: missing })}
                </label>
              )}
              {missing > 0 && !acceptMissing && (
                <p className="muted small">{t("Switch stays off until you tick “Switch anyway”, or put the missing files in the new folder and check again.")}</p>
              )}
            </>
          }
          onConfirm={() => (missing > 0 && !acceptMissing ? false : post("switch", t("The library uses the new folder"), { accept_missing: acceptMissing }))}
          onClose={() => setAsk(null)}
        />
      )}
    </div>
  );
}
