// Server messages with a path, an address or a reason inside ("Cannot create /library/Comics:
// Permission denied") never match a whole entry of locales/pl.ts, and splitting them at the first ": " (api.serverText)
// misses those whose dynamic part comes first or holds ": " itself. Each pattern below is an English server message
// with {placeholders}, also its key in locales/pl.ts; a message must match a pattern as a whole. A {reason} is passed
// through t() as well (a known server sentence inside); names, paths and addresses stay as they are (a library's
// name is the user's own). Pure (t is passed in): scripts/test-server-messages.mjs. A new server message: add its
// pattern here and its Polish to locales/pl.ts (the test checks every pattern has one, with the same placeholders).
export type Translate = (text: string, params?: Record<string, string | number | null | undefined>) => string;

/** more specific first where two patterns can match one message */
export const SERVER_MESSAGE_PATTERNS = [
  // the cover of an EPUB, chosen from its pictures (backend api/comics.py)
  "Cannot use this picture: {reason}",
  "Cannot read the picture: {reason}",
  // a series is a run: the run matcher's reasons and checks (backend services/series_match.py, run_match.py,
  // series_report.py)
  "its collected list names the {year} run, this is the {run} run",
  // creative runs and runs a year apart (backend services/creative_runs.py, series_report.py)
  "ComicVine: {writer} writes the matched issues of both volumes",
  "includes your series {names}: accepting this group is your new decision for it",
  "the edition line {name} collects both volumes",
  "the same main writer on its volumes: {writer}",
  "its name gives the run's writer: {writer}",
  "the {year} run, a year from that, fits it",
  "the {year} volume",
  "its collected list names the {year} run",
  "#{n} is within its {count} issues",
  // the run a collected list names (backend services/contents.py)
  "it collects {title} #{numbers} ({year})",
  "it collects {title} #{numbers}",
  "it already holds {volumes} of the same name",
  "#{n} is beyond its {count} issues",
  "ComicInfo volume {year}",
  "its number and year fit the {year} run",
  "its year is off the usual pace of the {year} run",
  "#{n} of {year} cannot be an issue of the {run} run",
  "an issue of {year} cannot be an issue of the {run} run",
  "printed in {year}: it cannot reprint issues of the {run} run",
  "printed in {year}, before the {run} run of its series began",
  "collects up to #{n}, the {run} run has {count} issues",
  "the target shows ({year}) but its files are the {run} run: check its year",
  // setup wizard: folders (backend/app/services/setup.py check_path, plan_libraries, make_folders, apply_disk)
  "Folders overlap: \"{first}\" ({path}) and \"{second}\" ({other})",
  "The trash folder overlaps \"{name}\" ({path})",
  "The app cannot write to {folder}: check PUID/PGID or the folder's owner",
  "Cannot read the trash folder: {reason}",
  "Cannot create {folder}: {reason}",
  "Cannot write to {folder}: {reason}",
  "Unknown library kind: {kind}",
  "{name}: a folder is required",
  "{name}: use an absolute path (e.g. /library/Comics)",
  "{name}: the root folder cannot be used",
  "{name}: the path contains a character a folder name cannot have",
  // Admin -> Libraries -> Move (backend services/library_move.py)
  "The new folder overlaps library \"{name}\" ({path})",
  "The new folder overlaps one of the app's own folders ({path})",
  "One of the app's own folders is inside this library ({path}): move it out first",
  "Library \"{name}\" is being moved; one move at a time",
  "Not enough free space in the new folder: {free} free, {need} needed",
  "The new folder cannot be created: {reason}",
  "The new folder cannot be written to: {reason}",
  "The library's folder cannot be read: {reason}",
  "Cannot be copied: {reason}",
  "Cannot be read: {reason}",
  "Cannot be put in place: {reason}",
  "Cannot be read in the new folder: {reason}",
  "The folder cannot be created: {reason}",
  "The folder cannot be listed: {reason}",
  "The link cannot be read: {reason}",
  "Differs only in upper/lower case from \"{name}\": the new folder ignores case",
  "Another size: {a} bytes, the library knows {b}",
  "Not compared: {reason}",
  "Its old copy in the new folder (another kind of entry) cannot be removed: {reason}",
  "This folder overlaps the old copy of a moved library ({path}), which \"Remove the old copy\" may still delete from: remove the old copy or keep it first (Admin → Libraries)",
  "This folder overlaps the new folder of a library move under way ({path}): finish or cancel that move first",
  "The new folder overlaps the old copy of another moved library ({path}): remove that old copy or keep it first",
  "The new folder overlaps library \"{name}\" ({path}) now: nothing was removed",
  "The new folder overlaps one of the app's own folders ({path}) now: nothing was removed",
  "Library \"{name}\" uses a folder at, inside or around the old copy ({path}): nothing was removed",
  "The old copy overlaps {reason} ({path}): nothing was removed",
  "The old folder leads somewhere else than at the switch (now {now}, then {then}): nothing was removed",
  "{n} files of the old copy were kept (see the list): remove again, or keep the old copy",
  "{n} entries are not verified in the new folder yet: the library stays where it is",
  "The new folder changed since the check ({n} files missing or different now): check again first",
  "Stopped: {a} of {b} files are no longer in the library's folder (first: {path}); nothing was changed. Check the disk and try again; if they were removed on purpose, confirm it in Admin → Libraries",
  "Stopped: the library's folder is empty, but {a} files were measured in it; nothing was changed. Check the disk (a folder whose disk is not mounted looks like this) and try again; if the files were removed on purpose, confirm it in Admin → Libraries",
  "Stopped: {a} files the library lists are no longer in its folder (first: {path}); the library was not switched. Check the disk and try again; if they were removed on purpose, confirm it in Admin → Libraries (they become missing files)",
  "Stopped: {a} files the library lists are not in the new folder (first: {path}); the library was not switched. Continue the move to compare again",
  "Stopped: a file the library lists cannot be looked at ({path}: {reason}); the library was not switched",
  "Stopped: the folder \"{path}\" in the library cannot be read ({reason}); nothing was changed. Make it readable again, then continue the move in Admin → Libraries",
  "Left the library; its copy in the new folder stays: {reason}",
  "Cannot be looked at in the new folder: {reason}",
  "Cannot be removed: {reason}",
  "The old folder cannot be read ({reason}): nothing was removed",
  "Stopped: {a} files the library lists are not in its folder (first: {path}): is its disk mounted? Mount it and measure again; if they were removed on purpose, confirm it in Admin → Libraries (they become missing files at the switch)",
  "{a} files the library lists are not in its folder (first: {path}); they become missing files at the switch",
  "The library's folder cannot be read ({reason}): nothing was removed from the new folder, whose files may be the only copy left. Try again when it is back, or cancel the move keeping the partial copy",
  "Its original cannot be looked at ({reason}): kept",
  "Stopped: Another entry in the database already has the path {path} ({name}), which the library would get in the new folder: the library stays where it is. Remove that entry, or the library it belongs to, first",
  "Another entry in the database already has the path {path} ({name}), which the library would get in the new folder: the library stays where it is. Remove that entry, or the library it belongs to, first",
  "Its original cannot be read ({reason}): kept",
  "Stopped: {a} files left the library's folder during the move and the copies kept of them in the new folder changed since they were written (first: {path}); the library was not switched and nothing was deleted. Look at them; to switch with these copies as they are, confirm it in Admin → Libraries (files the library lists among them become missing files)",
  "Stopped: {a} copies kept in the new folder of files that left the library's folder could not be read (first: {path}); nothing was changed for them and nothing was deleted. Try again when the new folder can be read (the app log names the reason for each)",
  "An empty or partly written file is at this name in the new folder ({path}): most likely the placeholder this move was writing when the app was cut off, but it cannot be proved to be the move's own. If it is empty or holds only \"RealLibrary move placeholder\", delete it, then continue",
  "Stopped: {a} kept copies changed in the new folder and were not confirmed: the library stays where it is",
  "{a} kept copies changed in the new folder and were not confirmed: the library stays where it is",
  "{a} copies kept in the new folder from an earlier attempt changed there since they were written (first: {path}); they are never deleted, and the copy stops before the switch to ask you about them",
  "Stopped: {reason}",
  // AI and web search tests (services/ai.py, services/web_search_external.py)
  "{name} did not answer with JSON (is the address the SearXNG page, with the JSON format on?)",
  "{name} did not answer with JSON",
  "{name}: rate limit or quota reached — try again later",
  "{name} answered with HTTP {code}",
  "AI server error {code}",
  "Cannot reach {name} ({reason})",
  "Cannot reach {url}: {reason}",
  // the trash of every kind (backend services/trash.py, own_files.py and the media services)
  "No longer in the trash: {path}",
  "File is no longer in the trash: {path}",
  "Already in the trash: {path}",
  // notes and video categories (backend services/own_files.py, video_categories.py)
  "The note is too long (at most {count} characters)",
  "At most {count} categories",
  // podcasts (backend services/podcasts.py)
  "A file of this name is in the podcast folder already: {name}",
  "A file named {name} is there already: nothing was written",
  "A file named {name} appeared meanwhile: nothing was replaced",
  "The result is {length} s long, the video {video} s: it was not kept",
  "ffmpeg failed: {reason}",
  "ffprobe could not read the file: {reason}",
  // EXPERIMENTAL Watch later (backend services/watch_later.py)
  "The video is bigger than the size cap ({size} MB, Admin → Libraries → Articles and YouTube)",
  "Not enough free space on the library's disk for this video (about {size} MB needed)",
];

const escape = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

const COMPILED = SERVER_MESSAGE_PATTERNS.map((pattern) => {
  const names: string[] = [];
  const source = pattern
    .split(/(\{\w+\})/)
    .filter((p) => p !== "")
    .map((part) => {
      const m = part.match(/^\{(\w+)\}$/);
      if (!m) return escape(part);
      names.push(m[1]);
      return "(.+?)";
    })
    .join("");
  return { pattern, names, re: new RegExp(`^${source}$`, "s") };
});

/** The message translated by the first pattern it matches as a whole; null when none does. */
export function serverPattern(message: string, t: Translate): string | null {
  for (const { pattern, names, re } of COMPILED) {
    const m = re.exec(message);
    if (!m) continue;
    return t(pattern, Object.fromEntries(names.map((n, i) => [n, n === "reason" ? t(m[i + 1]) : m[i + 1]])));
  }
  return null;
}
