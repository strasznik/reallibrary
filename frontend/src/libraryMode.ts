// In-place libraries (backend services/write_guard.py, library_caps.py, change_detect.py): what an item's library lets
// the interface offer, and the words for how an in-place library notices outside changes. Pure (no React, no i18n
// import: the English texts are translated where shown), so scripts/test-library-mode.mjs runs it under Node.
import type { LibraryCapabilities, LibraryDetection, LibraryMode } from "./api";

/** A managed library's capabilities: every action (also for a library list of an older server without them). */
export const MANAGED: LibraryCapabilities = {
  mode: "managed", can_add_files: true, can_move_files: true, can_rewrite_files: true, can_trash_files: true,
  remove_hides: false, dump_target: true, sidecars: true, extras_in_data: false,
};

interface LibraryLike {
  id: number;
  mode?: LibraryMode;
  capabilities?: LibraryCapabilities;
}

/** The capabilities of the library with this id in a list from GET /api/libraries (unknown: managed). */
export function capsOf(libraries: LibraryLike[] | undefined, libraryId: number | null | undefined): LibraryCapabilities {
  const lib = libraries?.find((l) => l.id === libraryId);
  return lib?.capabilities ?? MANAGED;
}

export const isInPlace = (caps: LibraryCapabilities | undefined) => !!caps && caps.mode === "in_place";

/** The label of the remove action: "Hide" in an in-place library (nothing moves), else the trash. */
export const removeLabel = (caps: LibraryCapabilities | undefined) => (isInPlace(caps) ? "Hide" : "Move to trash");

/** Why an action is not offered in an in-place library (English; the same texts the server answers with). */
export const IN_PLACE_REASON = {
  add: "An in-place library keeps its folder as it is: files cannot be added to it",
  move: "An in-place library keeps its files where they are: they are not moved or renamed",
  rewrite: "An in-place library keeps its files as they are: they are not rewritten, converted or replaced",
} as const;

export const DETECTION_SETTINGS: LibraryDetection["setting"][] = ["auto", "events", "scheduled", "manual"];

export const DETECTION_LABELS: Record<LibraryDetection["setting"], string> = {
  auto: "Automatic",
  events: "Change events",
  scheduled: "Scheduled check",
  manual: "Only “Scan now”",
};

/** One line for Admin -> Libraries: the method in use and why (English with {placeholders}; translate, then fill). */
export function detectionText(d: LibraryDetection | undefined): { text: string; params: Record<string, string | number> } {
  if (!d) return { text: "", params: {} };
  const fs = d.fstype ?? "";
  if (d.method === "events") {
    return d.reason === "chosen"
      ? { text: "Watching for changes (change events, chosen)", params: {} }
      : { text: "Watching for changes (change events: {fs} delivers them)", params: { fs } };
  }
  if (d.method === "manual") {
    return d.reason === "watch_off"
      ? { text: "Only “Scan now”: change events need folder watching, which is off or set to polling in Settings", params: {} }
      : { text: "Only “Scan now” (chosen)", params: {} };
  }
  const hours = d.every_hours ?? 6;
  const why: Record<LibraryDetection["reason"], string> = {
    chosen: "Checked every {hours} h and at night (chosen)",
    network: "Checked every {hours} h and at night: a network share ({fs}) gives no change events",
    fuse: "Checked every {hours} h and at night: a FUSE mount ({fs}) gives no change events",
    unknown: "Checked every {hours} h and at night: the file system ({fs}) is not known to give change events",
    watch_off: "Checked every {hours} h and at night: folder watching is off or set to polling in Settings",
    local: "Checked every {hours} h and at night",
  };
  return { text: why[d.reason], params: { hours, fs: fs || "?" } };
}

/** The confirmation text of "Hide" in an in-place library. */
export const HIDE_NOTE =
  "This library keeps its files in place: nothing on the disk changes. The item is hidden in the app and can be shown again from the trash page (Restore).";
