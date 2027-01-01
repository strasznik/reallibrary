// 0.74: job results come from the server in English with numbers in them ("Files: 50, new/changed: 9, ..."), so
// t(message) never finds them. The results are translated here piece by piece: each piece is an English pattern with
// {placeholders}, which is also its key in locales/pl.ts. A one-letter placeholder ({a}, {n}) is a number ({n} also
// picks a Polish plural form: "1 plik|2 pliki|5 plików"); a longer one ({reason}, {name}) is a piece of text, itself
// passed through t() (a known server sentence inside a result is translated too). A pattern without placeholders is
// a fixed sentence that may appear inside a longer result. A message with a known full text still goes through t() as
// a whole; pieces nobody knows stay English. Pure (t is passed in): scripts/test-job-messages.mjs.
// 0.77: every result format of backend/app/jobs.py and of the services its handlers return from is covered;
// backend/tests/test_job_messages_i18n.py walks them (ast) and fails on a result this list does not translate.
export type Translate = (text: string, params?: Record<string, string | number | null | undefined>) => string;

/** longest first where one pattern is part of another */
export const JOB_MESSAGE_PATTERNS = [
  // scans
  "Files: {a}, new/changed: {b}, missing: {c}, errors: {d}", // scan
  "{n} file(s) still being copied", // scan, 0.77
  "{n} audiobook(s) still being copied", // scan
  "{n} video course(s) still being copied", // scan
  "{n} podcast(s) still being copied", // scan
  "Audiobooks new/changed: {a}", // scan
  "Video courses new/changed: {a}", // scan
  "Podcasts new/changed: {a}", // scan
  "Processed: {a}, missing: {b}", // scan_paths
  "Database busy; {a} paths queued again", // scan_paths
  "Readable now: {a}, still unreadable: {b}", // read_retry
  "database busy, {a} queued again", // read_retry
  // ComicVine, AI
  "Stopped: {reason} (found writers for {a} — review them in Admin → Gaps after updates)", // fill_creators
  "Found writers for {a} of {b} — review them in Admin → Gaps after updates", // fill_creators
  "Stopped: {reason} (found {a} descriptions — review them in Admin → Gaps after updates)", // fill_descriptions
  "Found {a} descriptions from {where}, {b} had no text, {c} failed — review them in Admin → Gaps after updates", // fill_descriptions
  "(found {a} descriptions — review them in Admin → Gaps after updates)", // fill_descriptions
  "Stopped: {reason} (ComicVine + AI {a}, AI {b})", // ai_fill
  "Stopped: {reason} (matched {a})", // metadata
  "Stopped: {reason} (checked {a} series)", // check_new_volumes
  "Stopped: {name} is unavailable ({reason}); the automatic fill tries again in {a} min", // ai_fill
  "Stopped: {name} is unavailable ({reason}); tried again in {a} min", // fill_after_ban
  "Stopped: {name} is unavailable ({reason})", // book_classify and the other AI jobs
  "Stopped: every switched-on AI provider failed", // ai.ProviderChain.stop_message
  "Stopped: the automatic AI was switched off", // ai_fill.TURNED_OFF
  "Stopped: ComicVine cannot be asked now ({reason}); the rest waits", // cv_pending_fill
  "Stopped by the owner", // series_describe
  "Matched {a} of {b}", // metadata
  "Filled {a} of {b}", // ai_fill
  "({a} with ComicVine facts)", // ai_fill
  "AI unsure about {a}", // ai_fill
  "ComicVine after the AI: {a} of {b} matched", // ai_fill
  "ComicVine for comics the AI left open: {a} matched, {b} not found, {c} with nothing left open", // cv_pending_fill
  "Web check of comics filled without ComicVine: {a} filled, {b} unsure or nothing new, {c} with no empty field", // fill_after_ban
  "{a} with web sources", // fill_after_ban
  "Book types and tags: {a} books asked, {b} got a type, {c} got tags", // book_classify
  "Dump kinds: {a} files looked at, {b} decided already, {c} searched on ComicVine, {d} asked the AI, {e} proposed again", // dump_kind_check
  "the daily limit of {a} AI questions is reached", // dump_kind_check
  "its switch was turned off", // dump_kind_check (after "the AI stopped:")
  "{name} is unavailable ({reason})", // dump_kind_check (after "the AI stopped:")
  "the AI stopped: {reason}", // dump_kind_check
  "{a} needed nothing", // book_classify
  "Dump book types: {a} books asked, {b} got a type from the AI", // dump_book_types
  "({a} replaced an earlier AI type)", // dump_book_types
  "{a} without a fitting type", // dump_book_types
  "{a} typed by the owner (not asked)", // dump_book_types
  "{a} with the library book's type (not asked)", // dump_book_types
  "Video categories: {a} courses asked, {b} got a proposal", // video_category_ai
  "{a} without a fitting category", // video_category_ai
  "{a} chosen by the owner meanwhile", // video_category_ai
  "Book names: {a} books asked, {b} got a name from the AI", // book_titles_ai
  "Publisher names: {a} names made one on {b} books and {c} Dump proposals, {d} merges, {e} locked names and {f} unclear names to review in Admin -> Tools -> Publisher names", // publisher_names_pass
  "Publisher names: {a} names made one on {b} books and {c} Dump proposals, {d} merges and {e} locked names to review in Admin -> Tools -> Publisher names", // publisher_names_pass (older wording)
  "Book authors: {a} library books and {b} Dump books put in order, {c} authors merged, {d} stray names removed, {e} locked authors to review in Admin -> Tools -> Book authors", // book_authors_pass
  "Book names: {a} Dump books named, {b} library books renamed, {c} put into a cycle, {d} locked names to review in Admin -> Tools -> Book names, {e} books for the AI", // book_titles_pass
  "({a} in the Dump", // book_titles_ai
  "Dump proposals refreshed: {a} checked, {b} to another library, {c} with another name, {d} with other changes", // dump_repropose
  "{a} renamed in the library", // book_titles_ai
  "{a} to review in Admin", // book_titles_ai
  "Series descriptions: {a} from ComicVine, {b} by the AI, {c} the AI did not know", // series_describe
  "Waiting: today's {a} AI descriptions are written; it continues tomorrow", // series_describe
  "Author notes: {a} written, {b} the AI did not know", // author_bio
  "Waiting: today's {a} author notes are written; it continues tomorrow", // author_bio
  "Publishers: {a} files from the AI ({b} series asked, {c} not sure), {d} from the library or ComicVine, {e} from earlier answers", // dump_publishers
  "{a} AI calls failed", // dump_publishers
  "Run check of library series: {a} one run, {b} several runs, {c} unsure, {d} from their Dump frame's check", // series_run_check
  "Run check of Dump frames: {a} one run, {b} several runs, {c} unsure", // dump_run_check
  "{a} changed meanwhile", // dump_run_check
  "split not applied", // series_run_check
  "split applied", // series_run_check
  "Tags deleted: {a} ({b} comics changed)", // tag_cleanup_apply
  "Tags tidied: {a} merged into universes, {b} kept as your tags, {c} removed from comics, {d} over the limit trimmed, {e} universe tags added, {f} moved to the genres, {g} suggestions dismissed ({h} comics)", // tag_universe_cleanup
  "; {a} genres joined that differed only in case", // tag_universe_cleanup
  "; {a} genres under several names wait in Admin → Tools", // tag_universe_cleanup
  "Tag cleanup taken back ({a} comics)", // tag_universe_undo
  "; the AI step for {a} editions follows (job {b})", // coverage_recalc
  "applied to {a} file(s)", // dump_frame_ai
  "(saved: applied when the Dump is free)", // dump_frame_ai
  "Reading plan recalculated: {title} (#{a}): added {b}, removed {c}, moved {d}", // reading_plan_recalc
  "Reading plan ready: {title} (#{a})", // reading_plan
  "Checked {a} manga series, {b} with new volumes", // check_new_volumes
  // books
  "Found {a} of {b} books, filled {c}", // isbn_lookup
  "Found covers for {a} of {b} audiobooks", // audiobook_covers
  "every online source is paused", // audiobook_covers
  "the catalogues cannot be asked now (paused or not answering)", // isbn_lookup
  "ISBN found for {a} of {b}", // isbn_read
  "Read {a} collected editions: {b} new lists, {c} corrected, {d} removed", // contents_reread
  "ISSN found for {a} of {b}", // issn_read
  "{a} books wait for the AI", // books_ai
  "E-books e-readers can sync: {a}", // reader_ids
  "Books indexed: {a}", // fulltext_index
  "without a text layer: {a}", // fulltext_index
  "not on the disk now, tried again later: {a}", // fulltext_index
  "removed: {a}", // fulltext_index
  "Counted the text of {a} e-book(s), {b} without countable text", // book_pages
  "One-page PDFs: {a} had more pages and were read again, {b} really have one", // pdf_recount
  "Measured {a} book file(s)", // book_quality
  "Sent to Kindle: {title} ({a} MB)", // send_to_kindle
  "Ready for Kobo: {name} ({a} MB)", // convert_book
  // 1.4: an EPUB copy of a PDF (services/pdf_epub.py)
  "EPUB made: {name} ({a} headings, {b} notes, {c} pictures)", // pdf_epub, pdf_epub_ai
  "Read {a} pages; the AI checks the structure next", // pdf_epub with the AI
  "AI: {a} parts checked, {b} blocks changed", // pdf_epub_ai
  "stopped asking after 3 errors in a row", // pdf_epub_ai
  "stopped asking: {reason}", // pdf_epub_ai
  "added as another quality version", // pdf_epub
  // video subtitles (services/video_subtitles.py)
  "Subtitles: {a} extracted from the files, {b} made by Whisper, {c} skipped (they have subtitles), {d} kept (your own files), {e} without speech, {f} failed", // video_subtitles
  "YouTube subtitles: {a} from the author, {b} automatic (YT auto), {c} translated (YT translation), {d} skipped (they have subtitles), {e} kept (your own files), {f} without subtitles in this language, {g} without a chosen video, {h} failed", // video_youtube_subs
  "yt-dlp failed: {reason}", // video_youtube_subs
  "{a} with picture subtitles only (no text to extract)", // video_subtitles
  "{a} without text subtitles in the file", // video_subtitles (extract only)
  "{a} from YouTube (the author's subtitles)", // video_subtitles "best", 0.90
  "Stopped by you", // 0.90: "Stop" on a media-lane job (the result follows in brackets)
  "Transcribing lesson {a} of {b}: {name}", // video_subtitles (progress)
  "Video thumbnails: {a} made, {b} failed (placeholder kept), {c} course(s)", // video_thumbs
  "Extracted the audio of {a} episode(s), {b} failed", // podcast_extract
  "Articles saved: {a}, failed: {b}", // article_import
  "Not a Markdown or MHTML file: {name}", // article_import (a file that failed)
  "The file is too big to read as an article: {name}", // article_import (a file that failed)
  "The page is only a redirect ({address}): save the address it leads to instead", // article_fetch, article_import
  "Pictures stored: {a}, left as links: {b}", // article_fetch ("Store the pictures")
  "Saved: {name}", // article_fetch
  // EXPERIMENTAL Watch later (services/watch_later.py)
  "Downloaded: {name}", // watch_later_download
  "Saved already: {name}", // watch_later_download
  "Summary: {name}", // watch_later_summary
  "reading YouTube's details", // watch_later_download (progress)
  "downloading the subtitles", // watch_later_download (progress)
  "{a} of {b} MB", // watch_later_download (progress)
  "{a} MB/s", // watch_later_download (progress)
  "Lesson {a} of {b}: {name}", // video_subtitles (progress)
  "Whisper refused the API key (HTTP {a})", // video_subtitles
  "Whisper answered HTTP {a}", // video_subtitles
  "Whisper did not finish within {a} min", // video_subtitles
  "Whisper is not reachable: {name}", // video_subtitles
  "Whisper request failed: {name}", // video_subtitles
  "Whisper server: the name {name} does not resolve", // video_subtitles
  "ffmpeg could not read the audio: {reason}", // video_subtitles
  "ffmpeg could not be started: {reason}", // video_subtitles
  "The subtitle file could not be written: {reason}", // video_subtitles
  "The subtitle file could not be recorded: {reason}", // video_subtitles, 0.90
  "The lesson's folder cannot be read: {reason}", // video_subtitles
  // Dump
  "Proposals: {a}", // dump_analyze
  "Moved {a}, errors: {b}", // dump_apply
  "Applied {a} Dump change(s)", // dump_actions
  "not applicable: {a}", // dump_actions
  "Unpacked: {a}", // dump_unzip
  "not unpacked: {a}", // dump_unzip
  // dump_unzip: why a ZIP was not unpacked (its failed items)
  "Too many files in the ZIP ({a}, at most {b})",
  "The ZIP unpacks to {a} GB, more than {b} GB",
  "The ZIP holds a symbolic link ({name}): not unpacked",
  "Unsafe path inside the ZIP ({name}): not unpacked",
  "The ZIP holds more than its directory says: not unpacked",
  "The ZIP unpacks to far more than its size (a ZIP bomb?): not unpacked",
  "{name} unpacks to far more than its size (a ZIP bomb?): not unpacked",
  "The ZIP holds {name} twice: not unpacked",
  "The unpacked folder cannot take its place: {reason}",
  "The ZIP cannot be unpacked: {reason}",
  "The ZIP cannot be read: {reason}",
  "The ZIP is damaged: {reason}",
  // files, trash, maintenance
  "Moved {a} file(s) to the trash, {b} group(s) resolved", // trash_duplicates
  "Moved {a} comic(s) to the trash", // trash_comics
  "{a} waiting for the Dump", // trash_comics
  "Back in the Dump: {a} item(s), {b} file(s)", // back_to_dump
  "Moved {a} of {b} files", // reorganize_folders
  "Copied {a}; {b} could not be copied — still using the old folder {path} (retry to finish the move)", // move_thumbs
  "Moved {a}; {b} could not be copied — the old folder {path} was kept (retry to finish the move)", // move_thumbs
  "Moved {a} covers and page previews to {path}", // move_thumbs
  // library_move, library_move_scan (backend services/library_move.py)
  "Stopped: {a} files could not be copied; see Admin → Libraries",
  "Stopped: {a} of {b} files are no longer in the library's folder (first: {path}); nothing was changed. Check the disk and try again; if they were removed on purpose, confirm it in Admin → Libraries",
  "Stopped: the library's folder is empty, but {a} files were measured in it; nothing was changed. Check the disk (a folder whose disk is not mounted looks like this) and try again; if the files were removed on purpose, confirm it in Admin → Libraries",
  "Stopped: {a} files the library lists are no longer in its folder (first: {path}); the library was not switched. Check the disk and try again; if they were removed on purpose, confirm it in Admin → Libraries (they become missing files)",
  "Stopped: {a} files the library lists are not in the new folder (first: {path}); the library was not switched. Continue the move to compare again",
  "Stopped: a file the library lists cannot be looked at ({path}: {reason}); the library was not switched",
  "Stopped: the folder \"{path}\" in the library cannot be read ({reason}); nothing was changed. Make it readable again, then continue the move in Admin → Libraries",
  "The library's folder cannot be read: {reason}",
  "Stopped: {a} files the library lists are not in its folder (first: {path}): is its disk mounted? Mount it and measure again; if they were removed on purpose, confirm it in Admin → Libraries (they become missing files at the switch)",
  "{a} files were no longer in the old folder, their copies stay in the new one (first: {list}; all in Admin → Libraries)",
  "{a} files were no longer in the old folder and are not in the new one (first: {list}; all in Admin → Libraries)",
  "{a} files left the old folder before their copies were verified against their last version: the new folder may hold an older version of them (first: {list}; all in Admin → Libraries)",
  "{a} files left the old folder and the copies kept of them changed in the new folder, switched as you confirmed (first: {list}; all in Admin → Libraries)",
  "Stopped: {a} files left the library's folder during the move and the copies kept of them in the new folder changed since they were written (first: {path}); the library was not switched and nothing was deleted. Look at them; to switch with these copies as they are, confirm it in Admin → Libraries (files the library lists among them become missing files)",
  "Stopped: {a} copies kept in the new folder of files that left the library's folder could not be read (first: {path}); nothing was changed for them and nothing was deleted. Try again when the new folder can be read (the app log names the reason for each)",
  "Stopped: {a} kept copies changed in the new folder and were not confirmed: the library stays where it is",
  "Stopped: Another entry in the database already has the path {path} ({name}), which the library would get in the new folder: the library stays where it is. Remove that entry, or the library it belongs to, first",
  "Copied {a} files; the library now uses {path}",
  "Checked {a} copied files: {b} to copy again; {c} kept copies changed in the new folder (see Admin → Libraries)",
  "Checked {a} copied files: {b} to copy again",
  "Checked {a} files: {b} missing, {c} different",
  "Cancelled; removed {a} files of the partial copy",
  "Removed {a} files of the old copy; {b} kept (see Admin → Libraries); {c} left in {path}",
  "Removed {a} files of the old copy; {b} left in {path}",
  "Measured {a} files",
  "Reader cache: {path}; removed {a} working copies from {old}", // move_reader_cache
  "Merged into {name}: {a} comics, {b} files moved to its folder, {c} publisher entries removed", // merge_publishers
  "Moved {a}", // dump_apply
  "Written {a} (converted to CBZ: {b}), unchanged {c}, skipped {d}, failed {e}", // write_comicinfo
  "Converted {a}", // convert_cbz
  "Indexed {a} comics ({b} archive directories read)", // content_hashes
  "New duplicate groups: {a}", // duplicates
  "Series report: {a} groups; creative runs asked: {b}, confirmed: {c}, left: {d}. {reason}", // series_report
  "Series report: {a} groups; creative runs asked: {b}, confirmed: {c}, left: {d}",
  "Series report: {a} groups", // series_report
  "Corrections to look through: {a}, new: {b}", // corrections_scan
  "kinds that failed: {a}",
  "Corrections applied: {a}, left out: {b}", // corrections_apply
  "Corrections undone: {a}, left out: {b}", // corrections_undo
  "New tag suggestions: {a}", // tag_suggestions
  "Detected {a} of {b}", // collected, detect_language
  "assumed the default language for {a}", // detect_language
  "Built previews for {a} comics", // page_previews
  "Read the page size of {a} comic(s)", // page_sizes
  "Read the cover size of {a} comic(s)", // cover_sizes
  "Restored {name} (safety backup: {backup})", // restore
  "Deleted {a} file(s), freed {b} MB", // trash_purge
  "Forgot {a} missing file(s)", // forget_missing
  "Not done for {list}: too many of its files are missing at once (a disconnected share?); use 'Forget missing files' in the admin panel if they are really gone", // forget_missing
  "Removed {a} junk file(s), {b} leftover working file(s) ({c} MB), {d} empty folder(s)", // disk_cleanup
  "moved {a} file(s) to their folders", // disk_cleanup
  "Removed {a} tags, {b} publishers, {c} cached ComicVine responses, {d} cache entries; database {e} KB smaller", // db_cleanup
  "Applied {a}, skipped {b} (written by hand meanwhile)", // apply_proposals
  // fixed sentences inside longer results (stepping aside, waiting)
  "Paused for your AI request; continues after it",
  "Paused for another AI job; continues after it",
  "Stepped aside for the owner's AI request; continues right after it",
  "Waiting: background work is paused",
  "filled {a}", // ai_fill (its progress in a stop message)
  // generic tails last
  "{a} unsure", // book_titles_ai
  "errors: {a}",
  "failed: {a}",
  "failed {a}",
  "{a} failed",
  "{a} renamed", // reorganize_folders: book files renamed
  "skipped {a}",
  "not moved {a}", // back_to_dump
  "(of {a})",
  // a text to the end of the message: after every piece it may hold
  "Left for later, the disk of the library is not there: {list}", // the end of every job that reads files
  "The server ended twice while this scan was at the same place, so it is not started again by itself. Library: {library}. Place: {place}", // scan
  "The server ended three times in a row while this job was running, so it is not started again by itself. Use Retry in the job history to start it again. Job: {job}", // jobs._recover
  // the last list of a scan's message first: each one runs to the end
  "Not scanned because of an error (see the log): {list}", // scan
  "Left out, because scanning it ended the server twice (see Diagnostics): {list}", // scan
  "Skipped (the disk is not there or the folder is empty): {list}", // scan
  "Stopped after {a} AI errors in a row: {reason}", // ai.ProviderChain.stop_message
  "switched AI: {list}", // ai.ProviderChain.summary
  "AI step: {text}", // coverage_recalc_ai
  "not applied: {reason}", // dump_frame_ai
  "stopped: {reason}", // isbn_lookup
  "Nothing to convert: {name}", // convert_book
  "Backup verified",
  "Created {name}", // backup
  "Found {a} groups of duplicate tags in {b} tags ({c} AI calls, {d} failed) — review them in Admin → Tools", // tag_cleanup
  "Found {a} groups of duplicate tags in {b} tags ({c} AI calls) — review them in Admin → Tools", // tag_cleanup
  "The AI found writers for {a} of {b}, {c} failed — review them in Admin → Gaps after updates", // fill_creators with the AI
  "The AI found writers for {a} of {b} — review them in Admin → Gaps after updates", // fill_creators with the AI
  "Plan kept as it was: {reason}", // reading_plan_recalc
  "; {a} without an answer", // story_dates_ai
  "First publication of {name}: the AI dated {a} of {b} comics, {c} unknown", // story_dates_ai
  "Nothing left to ask the AI about", // story_dates_ai
  "Looking for collected issues: {name}", // detect
  "Accepted as a book of its own, not as a quality version: {reason}", // accept
  "Waiting for the file to finish copying: {name}", // accept
  "Unpacked into {name}, but the ZIP could not go to the trash: {reason}", // dump_unzip
  "Comparing contents: {name}", // duplicates
  "Reading the series of {name}", // series_report
  "Tie-ins of {name}: {a} in the library, {b} missing", // plan_tie_ins
  "series descriptions are stopped (Admin → Tools → Series descriptions)", // series_describe ("Not run: ...")
  "Not run: {reason}",
  "Waiting: {reason}",
  "Failed: {reason}",
  "Stopped: {reason}",
];

const escape = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** One letter = a number; a longer name = text (lazy, or to the end of the message when it ends the pattern). */
export const isNumberPlaceholder = (name: string) => name.length === 1;

const COMPILED = JOB_MESSAGE_PATTERNS.map((pattern) => {
  const names: string[] = [];
  const parts = pattern.split(/(\{\w+\})/).filter((p) => p !== "");
  const source = parts
    .map((part, i) => {
      const m = part.match(/^\{(\w+)\}$/);
      if (!m) return escape(part);
      names.push(m[1]);
      if (isNumberPlaceholder(m[1])) return "(\\d+(?:\\.\\d+)?)";
      return i === parts.length - 1 ? "(.+)$" : "(.+?)";
    })
    .join("");
  // a pattern starting with a letter or a number never starts inside a word
  const lead = /^[\w{]/.test(pattern) ? "(?<![\\w])" : "";
  return { pattern, names, re: new RegExp(`${lead}${source}`, "g") };
});

/** A message stored by an older version names places of the admin panel as they were called then: today's names. */
const withPlacesOfToday = (message: string) =>
  message
    .replace(/(groups of duplicate tags .*review them|genres under several names wait) in Admin → Updates/, "$1 in Admin → Tools")
    .replace(/Admin → Updates/g, "Admin → Gaps after updates")
    .replace("Admin → Jobs → Series descriptions", "Admin → Tools → Series descriptions");

/** ``reasonText`` translates a reason inside a message; the app gives api.serverText, which also knows the server
 *  messages with a path, a name or a code in them (serverMessages.ts). */
export function jobMessage(stored: string, t: Translate, reasonText: (text: string) => string = (text) => t(text)): string {
  const message = withPlacesOfToday(stored);
  const whole = t(message);
  if (whole !== message) return whole;
  // placeholders while replacing, so a translated piece is never matched again by a later pattern
  const done: string[] = [];
  let out = message;
  for (const { pattern, names, re } of COMPILED) {
    out = out.replace(re, (...m) => {
      const params = Object.fromEntries(
        names.map((n, i) => {
          const v = m[i + 1] as string;
          // a text part holding pieces translated already stays as it is (they are put back below)
          return [n, isNumberPlaceholder(n) ? Number(v) : v.includes("\u0000") ? v : reasonText(v)];
        }),
      );
      done.push(t(pattern, params));
      return `\u0000${done.length - 1}\u0000`;
    });
  }
  // reasons joined with "; " (the failed items of a job, a 409 with several reasons): each part
  // that is a known sentence is translated on its own
  out = out.split("; ").map((part) => (part.includes("\u0000") ? part : reasonText(part))).join("; ");
  // a piece may hold earlier pieces (a text placeholder): put back until none is left
  for (let i = 0; i <= done.length && out.includes("\u0000"); i++) out = out.replace(/\u0000(\d+)\u0000/g, (_, k) => done[Number(k)]);
  return out;
}
