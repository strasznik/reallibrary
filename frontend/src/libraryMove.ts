// Admin -> Libraries -> "Move to another folder / disk": the numbers and words the move panel shows, from the
// backend's description (services/library_move.py describe). Pure (t is passed in): scripts/test-library-move.mjs.
import type { LibraryMove } from "./api";

export type Translate = (text: string, params?: Record<string, string | number | null | undefined>) => string;

/** The progress of a copy: from the running job's live numbers, else from the stored counts. */
export function moveProgress(m: Pick<LibraryMove, "live" | "counts">): {
  filesDone: number;
  filesTotal: number;
  bytesDone: number;
  bytesTotal: number;
  fraction: number | null;
  speed: number;
  etaS: number | null;
  current: string;
} {
  if (m.live) {
    const { files_done, files_total, bytes_done, bytes_total, speed, eta_s, current } = m.live;
    return {
      filesDone: files_done,
      filesTotal: files_total,
      bytesDone: bytes_done,
      bytesTotal: bytes_total,
      fraction: bytes_total > 0 ? Math.min(1, bytes_done / bytes_total) : files_total > 0 ? files_done / files_total : null,
      speed,
      etaS: eta_s,
      current,
    };
  }
  let filesTotal = 0;
  let bytesTotal = 0;
  for (const [state, c] of Object.entries(m.counts)) {
    if (state === "gone" || state === "kept" || state === "damaged") continue; // left the library's folder: nothing to copy
    filesTotal += c.files;
    bytesTotal += c.bytes;
  }
  const done = m.counts.done ?? { files: 0, bytes: 0 };
  return {
    filesDone: done.files,
    filesTotal,
    bytesDone: done.bytes,
    bytesTotal,
    fraction: bytesTotal > 0 ? done.bytes / bytesTotal : filesTotal > 0 ? done.files / filesTotal : null,
    speed: 0,
    etaS: null,
    current: "",
  };
}

/** One line on what the move is doing or waiting for. ``server`` translates the server's stop message (one with
 *  numbers or a path inside: api.serverText); plain ``t`` when not given. */
export function moveHeadline(
  m: Pick<LibraryMove, "status" | "busy" | "mode" | "message"> & { result?: LibraryMove["result"]; live?: LibraryMove["live"] },
  t: Translate,
  server: (message: string) => string = (message) => t(message),
): string {
  switch (m.status) {
    case "measuring":
      return m.busy ? t("Measuring the library…") : t("The measurement was cut off: measure again");
    case "planned":
      return t("Measured: check the numbers, then start the copy");
    case "copying":
      if (m.busy) return m.live?.step === "cancel" ? t("Cancelling: each original is read again before its copy is removed…") : t("Copying…");
      return m.message ? t("Unfinished copy: {why}", { why: server(m.message) }) : t("Unfinished copy: continue it, check it again or cancel the move");
    case "checking":
      return m.busy ? t("Checking the new folder…") : t("The check was cut off: check again");
    case "checked":
      return t("Checked: switch the library to the new folder when everything is there");
    case "switched":
      return m.busy ? t("Removing the old copy…") : t("Moved. The old copy is still in the old folder");
    case "done": {
      if (m.mode === "manual") return t("Moved: the library uses the new folder");
      const r = m.result ?? {};
      if (r.kept_old) return t("Moved. You kept the old copy: it stays in the old folder and the app no longer tracks it");
      if (typeof r.removed === "number") {
        return Number(r.left_files ?? 0) > 0
          ? t("Moved. The old copy was removed; files that were not part of the move are still in the old folder")
          : t("Moved. The old copy was removed");
      }
      return t("Moved: the library uses the new folder");
    }
    case "cancelled":
      return t("Cancelled: the library stays in its folder");
  }
  return m.status;
}

/** Waiting time as "12 min" / "2 h 05 min" / "40 s". */
export function etaLabel(seconds: number | null, t: Translate): string {
  if (seconds === null || !Number.isFinite(seconds) || seconds < 0) return "";
  const s = Math.round(seconds);
  if (s < 60) return t("{n} s", { n: s });
  const minutes = Math.round(s / 60);
  if (minutes < 60) return t("{n} min", { n: minutes });
  const h = Math.floor(minutes / 60);
  return t("{h} h {m} min", { h, m: String(minutes % 60).padStart(2, "0") });
}

const OPEN_STATUSES = new Set(["measuring", "planned", "copying", "checking", "checked"]);

/** The library whose move is open (not switched yet) when it is not ``libraryId``: one move at a time, so the other
 *  libraries' Move buttons wait for it. Null when nothing blocks. */
export function otherOpenMove(moves: Pick<LibraryMove, "library_id" | "library" | "status">[], libraryId: number): string | null {
  const m = moves.find((x) => OPEN_STATUSES.has(x.status) && x.library_id !== libraryId);
  return m ? (m.library ?? "?") : null;
}

/** The confirmation dialog offers "Download the full list" only for a stop that carries its list (the server answers
 *  404 for one without, such as a stop written by an earlier version or one about the folder itself). */
export function offersGuardList(g: Pick<NonNullable<LibraryMove["guard"]>, "listed"> | null | undefined): boolean {
  return g?.listed === true;
}

/** A stop that asks the user to look at the library's folder: the button that confirms it, the dialog's title and
 *  what the confirmation means, with the numbers the stop showed (the confirmation covers exactly those). */
export function guardAsk(g: NonNullable<LibraryMove["guard"]>, t: Translate): { label: string; title: string; text: string } {
  if (g.kind === "identity") {
    return {
      label: t("The folder is right"),
      title: t("Is this the right folder?"),
      text: t(
        "The library's folder is another folder on disk than when the move measured it. Confirm only after you checked that it is the right disk with all its files (for example, it came back as another device after it was reconnected); otherwise mount the right disk and continue. After the confirmation every file is compared again and copied again where needed.",
      ),
    };
  }
  if (g.kind === "damaged") {
    return {
      label: t("Switch with these copies as they are"),
      title: t("Switch with copies that changed in the new folder?"),
      text: t(
        "{n} files left the library's folder during the move, and the copies kept of them in the new folder changed since they were written (first: {path}). They are the only copies left, so the move never deletes them. Look at them first; confirm only if the library may switch with them as they are: files the library lists among them are flagged missing at the switch, the others stay in the new folder as they are. A later library scan reads whatever file is at such a place and shows it as a normal item again, so after the switch replace each damaged file with a good copy or delete it.",
        { n: g.count ?? 0, path: g.first ?? "" },
      ),
    };
  }
  const label = t("These files were removed on purpose");
  const title = t("Were these files removed on purpose?");
  if (g.kind === "known") {
    return {
      label,
      title,
      text: t("{n} files the library lists are no longer in its folder (first: {path}). Confirm only if they were removed on purpose: the library then switches to the new folder and they become missing files.", {
        n: g.count ?? 0,
        path: g.first ?? "",
      }),
    };
  }
  if (g.empty) {
    return {
      label,
      title,
      text: t("The library's folder is empty, but {n} files were measured in it. Confirm only if the whole library was removed on purpose: the copies already made stay in the new folder (the move never deletes them). If its disk is not mounted, mount it and continue instead.", {
        n: g.files ?? g.count ?? 0,
      }),
    };
  }
  return {
    label,
    title,
    text: t("{a} of {b} files are no longer in the library's folder (first: {path}). Confirm only if they were removed on purpose: the copies already made stay in the new folder and are listed after the move, so you can delete them there. If a disk or a share went away, reconnect it and continue instead.", {
      a: g.count ?? 0,
      b: g.files ?? 0,
      path: g.first ?? "",
    }),
  };
}

/** What the move's report says about files that left the library's folder during the move: those whose copy stays
 *  in the new folder (verified against the last version the move saw), those whose copy may hold an older version,
 *  those whose kept copy changed in the new folder (switched as the user confirmed) and those with no copy. One line
 *  each, none when nothing left; ``loud``: the user must hear about it (the page shows it as a warning, not folded). */
export function vanishedLines(result: Record<string, unknown> | null | undefined, t: Translate): { text: string; loud: boolean }[] {
  const v = (result?.vanished ?? null) as { kept?: number; unsure?: number; damaged?: number; gone?: number } | null;
  const out: { text: string; loud: boolean }[] = [];
  if (v && Number(v.kept ?? 0) > 0) {
    out.push({ text: t("{n} files were no longer in the old folder during the move; their copies stay in the new folder", { n: Number(v.kept) }), loud: false });
  }
  if (v && Number(v.unsure ?? 0) > 0) {
    out.push({
      text: t("{n} files left the old folder before their copies were verified against their last version: the new folder may hold an older version of them", { n: Number(v.unsure) }),
      loud: true,
    });
  }
  if (v && Number(v.damaged ?? 0) > 0) {
    out.push({ text: t("{n} files left the old folder and the copies kept of them changed in the new folder (switched as you confirmed)", { n: Number(v.damaged) }), loud: true });
  }
  if (v && Number(v.gone ?? 0) > 0) {
    out.push({ text: t("{n} files were no longer in the old folder during the move and are not in the new one", { n: Number(v.gone) }), loud: false });
  }
  return out;
}

/** The manual mode's check: whether the switch dialog must warn that contents were not compared. "sizes": only
 *  names and sizes were checked (no compare asked); "partial": a compare was asked, but ``n`` files could not be
 *  compared (the old folder no longer has them, or they cannot be read), so only their names and sizes were
 *  checked; "none": every file was compared. */
export function contentWarning(result: Record<string, unknown> | null | undefined): { kind: "none" | "sizes" | "partial"; n: number } {
  if (!result?.content_check) return { kind: "sizes", n: 0 };
  const n = Number(result.not_compared ?? 0);
  return n > 0 ? { kind: "partial", n } : { kind: "none", n: 0 };
}

/** The planned copy cannot start: some entries cannot be moved as they are (the list says which). */
export function startBlocked(m: Pick<LibraryMove, "status" | "busy" | "actions">): boolean {
  return m.status === "planned" && !m.busy && !m.actions.includes("start");
}

/** How many entries in a state (0 when none). */
export function stateFiles(counts: LibraryMove["counts"], ...states: string[]): number {
  return states.reduce((sum, s) => sum + (counts[s]?.files ?? 0), 0);
}

/** A list of path problems worth a download (more than the page shows). */
export function problemCount(m: Pick<LibraryMove, "counts" | "mode">): number {
  return m.mode === "manual" ? stateFiles(m.counts, "missing", "different") : stateFiles(m.counts, "failed");
}
