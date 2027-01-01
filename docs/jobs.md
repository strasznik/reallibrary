# Background work and file locking

Read the [product rules](DEVELOPMENT.md#product-rules) first. Maintenance admission is process-local.
`maintenance_mode.Gate` counts requests through the final response byte. Workers enter at `_run_guarded`,
keep unstarted jobs queued and step aside at cooperative yield points. Scheduler, watcher hand-off and fast
follow-up work participate in the same barrier. The watcher retains pending batches while paused.
Never hold a database transaction or the file lock while waiting for admission. See [shutdown](deployment.md).

## Jobs, lanes and locks

Background work runs in-process as jobs (`backend/app/jobs.py`), shown in the jobs dock (`components/JobsDock.tsx`).
It asks `GET /api/jobs/dock` every 2 s while something runs, on every open page, so the answer stays small however long
the queue is: the running jobs, the next few waiting ones, the count of the others, and what ended since the answer
before. The open page is refreshed for each job that ended, only what its type can have changed (`jobRefresh.ts`), also
while others go on; many short jobs are gathered. A page that needs to know of certain jobs asks for their types
(`/api/jobs/active?type=`). Job progress lives in memory (`jobs._live`); never write to the DB from a progress callback
while the handler's session holds a write transaction.

- **Lanes.** One *main* worker on purpose (sequential disk access, one writing job). Beside it: the *fast* lane
  (`FAST_LANE`: `dump_apply`, `dump_actions`, the trash jobs, `back_to_dump`) for jobs of milliseconds, so an accept never waits behind
  a long rewrite; the *AI* lane (`AI_LANE`) for jobs that mostly wait for an AI and read covers from the thumbnails
  cache only; the *media* lane (`MEDIA_LANE`) for ffmpeg / Whisper / yt-dlp work, saved web pages (`article_fetch`)
  and YouTube downloads (`watch_later_download`), one at a time. `jobs.lane_status` is
  a heartbeat per lane (Diagnostics).
- **Tiers.** The main and AI lanes are `PriorityLane`s, ordered by (tier, job id): 1 = file-exclusive jobs, 2 = the
  user's requests (`enqueue(..., by_owner=True)`) and `scan_paths`, 3 = everything the scheduler and follow-ups queue.
  Tier-3 handlers with an item loop call `ctx.yield_point(rest, db, before)` per item: with a more urgent job waiting
  they commit, record what is done and raise `JobYielded`; the same row goes back to "queued" with the items left
  (`REST_IDS`) and its counts so far (`DONE_BEFORE`). A new long item loop gets a yield point, also in a job that
  changes files (only a stop or maintenance reaches it there: the rest is done after the restart), and goes over ids:
  the whole rows of all items take about 20 KB each.
- **Locks.** `locks.DUMP_LOCK` keeps the fast lane and the main lane apart on the Dump: held for the whole job by
  `DUMP_EXCLUSIVE` jobs, per item only for the short write elsewhere (the slow part runs without it after
  `jobs.file_stamp`; `jobs.dump_write` writes only when the item is still the same file at the same place). Never
  hold it around slow work. `locks.FILES_LOCK` keeps the trash jobs and the main lane's file-changing jobs apart (always
  taken before `DUMP_LOCK`); request-side moves take it with a 1 s wait, then answer 409 (a replaced file: asked before
  the upload, and the swap after it waits longer). The user goes first: requests
  wait through `locks.acquire_for_owner`, background work yields (`locks.background_hold`). Take a lock before the
  session's first write, never with a write open.
- **Scans** (`services/scanner.py`) walk with one light row per known file (`_KNOWN`), never with whole ORM rows, and
  load only the items they change. What a watcher batch found gone is marked in one pass per library. A library whose
  disk is not there is left alone, asked before the walk and again before anything is marked missing
  ([data safety](data-safety.md)).
  The scan steps aside between libraries, and between files only at shutdown. One library that fails does not stop the
  others. A scan that ended the whole process (`services/scan_place.py`: its place is kept in a small file) starts
  again once; ended twice at one place, it is failed, Diagnostics names the place and automatic scans leave that
  library out until somebody's scan gets through it.
- **A file that is not there** is asked about with `jobs.file_there` before a job reads it and again when the read
  failed. Nothing is written down about it ("checked", "no cover"), so a later run does it; the rest of a library whose
  disk is away is left alone and named at the end of the job's message. A look that repeats every few minutes and queues
  such a job passes only the items that are there (`jobs.files_there`), or it would queue one each time.
- **The user's Dump edits and trash** (`services/dump_actions.py`) are stored and applied in order: at once when the
  lock comes quickly, else by the `dump_actions` job (202, shown as pending); 409 only for a real conflict.
- **Item states.** proposed → queued (accepted, `dump_apply` lists it) → applied, or error (back in the list with the
  reason). An accept a stop of the app cut off is repaired at the next start: before the database has the file's new
  place the file goes back to the Dump (its journal in `<data>/accept-moves`, `organizer.recover_accepts`), after that
  the accept is finished with the values of its card (`organizer.finish_left`); typed values are in both. A comic on its
  way into the trash or back goes back in the same way (`trash.recover`), before any job goes on. An item is
  "queued" only while a queued or running `dump_apply` lists it; `jobs.release_items` gives
  orphans back. After a burst of accepts the follow-up (`_follow_up`: proposals of affected Dump files, duplicates,
  tag suggestions, previews, AI fill ...) runs once when the fast lane has been quiet for 15 s; it re-proposes only the
  Dump files the accepted items may change (`organizer.reproposal_ids`). A full `dump_analyze` runs daily.
- **Retryable and resumable.** Record per-item failures with `ctx.fail_item(id, error)` and say in `services/retry.py`
  how "Retry failed items" finds them: the kind's param names them (`NAMES_COMICS`, `NAMES_OTHERS`; the param `again`
  tells the handler to do them even when they are marked as done) or they stay "to do" (`KEEPS_TO_DO`);
  `test_retry_failed_items.py` fails for a kind that is in no list. Add a preflight branch for a job that changes
  files; keep handlers idempotent. Only types that are harmless to run
  again belong in `jobs.AUTO_RESUME` (side-effect-free, or skipping what is written already, as `corrections_apply`);
  `jobs.FILE_CHANGING` lists the ones that move, delete or rewrite files (a test keeps them apart). A job of a few
  long steps calls `ctx.keep_rest(rest)` before each: killed, it starts again with these. A job of `AUTO_RESUME` that was
  running at three ends of the process in a row is failed instead, and the app's own request for the same job rests for
  a day (`services/job_kills.py`); an orderly stop, a shorter rest and any end of the job start the count anew. A step of minutes or hours
  (ffmpeg, a request to Whisper) asks `jobs.ending(ctx)` while it runs - the user's Stop, a stop of the app or
  maintenance - and is cut off then with `jobs.cut_off(ctx, rest)`: stopped for good only by the user, else back in the
  queue with that item first. Waiting jobs merge their lists (`MERGE_LISTS`).
- **Pause background work** (`services/background_pause.py`): main-lane tier 3 and the automatic AI jobs
  (`BACKGROUND_AI_JOBS`) are held; a new automatic AI job joins that set and checks `jobs.held_by_pause` between items.
- **Stop.** On shutdown every job steps aside at its next yield point and the lanes are joined for 15 s. The user's
  Stop on a media job gives status `stopped` (never auto-resumed); also on a library move and an EPUB copy of a PDF
  (`jobs.STOPPABLE`).
- **Scheduler.** A tick a minute (`_scheduler`): each step runs on its own (`jobs._step`), one that fails is logged and
  the others go on. A new step or background pass (`_queue_background_passes`) is started the same way.
- **ETA** (`services/job_eta.py`): progress samples in memory, history medians per type, `starts_in` per lane.

### Moving a library

`services/library_move.py` (user guide: [MOVING.md](MOVING.md)). A `LibraryMove` row per attempt (mode `copy` or
`manual`, status `measuring` → `planned` → `copying` → `switched` → `done`, or `checking` → `checked` → `done`, or
`cancelled`) and a `LibraryMoveFile` row per entry (relative path, kind file/link/dir/other, size, mtime_ns, mode as
last seen in the source, with `ctime_ns` and `ino` (`_i64`: an inode at or above 2**63 is stored wrapped to a
negative number, one-to-one and idempotent, so comparisons stay exact), state (`pending`, `done`, `failed`, `gone`:
left the source with nothing of it in the target, `kept`: left the source after the move copied it, the copy stays,
`damaged`: a kept copy that no longer matches what the move wrote, never deleted, switched only when confirmed),
`vanish_ok` = a vanish the user confirmed, `at_switch` = verified at the switch, `placeholder_dev`/`placeholder_ino`/`placeholder_ctime_ns`
= the placeholder a copy reserves its name with, recorded right after it was created) with two separate
records: the copy in the target (`created`, `copy_kind`, `copy_size`/`copy_mtime_ns` read back from the target after
the write, `sha256` of the bytes written) and the source when that hash was taken (the hash basis
`hash_size`/`hash_mtime_ns`/`hash_ctime_ns`/`hash_ino`, `hashed_at_ns`). The move itself keeps `source_json` (the
measured library folder: device, inode, mount point or not, the device above it, and each mount point `walk` met
inside the library (`Walk.mounts`) with its own device and inode; `root_identity`) and `guard_json` (a stop waiting
for the user's look at the library's folder or at changed kept copies, with its `token`, the first paths it showed,
every path of its set (`rels`: the route `guard-list` offers them as a download; the page payload carries only the
sample) and whether it was confirmed).
The rows ARE the durable state: committed per file, so a stop, a crash, a full disk or a vanished disk loses nothing.

- **Jobs.** `library_move_scan` (read-only, main lane, the user's tier): the measurement (an `lstat` walk of
  everything under the library folder, not only what the database knows; `SKIP_NAMES` system folders are left and
  reported; a file the database lists inside one blocks the start, `tracked_excluded`) and the manual mode's check. `library_move` (`FILE_CHANGING`, so tier 1 holding `FILES_LOCK` for the
  whole job): the copy and its switch, "Check again", the cancel that removes a partial copy, the removal of the old
  copy. Both are in `STOPPABLE`; the user's Stop and an app stop end between two files (`ctx.yield_point`). Neither
  is in `AUTO_RESUME`: an interrupted copy waits for "Continue" on the Libraries page.
- **Read-only while copying.** `library_move._active` (library id → folder) is set only while the copy job runs:
  `upload_guard` (every upload into a library) answers 409, `organizer.apply_item` refuses Dump accepts into or out
  of it, the watcher drops the library from its roots; `FILES_LOCK` keeps the trash and every other file-changing
  job off; the main lane is busy anyway. Reading continues from the old folder. The library's path cannot be edited
  and the library cannot be removed while a move is open. `claim_problem` (used by `admin._check_path` for every
  library add or path edit, and by the trash folder setting) refuses a folder at, inside or around the new folder
  of an open move or the old copy of a switched one.
- **Where a path really is.** Every overlap check (`check_target`, `create`, `claim_problem`, `remove_old_problem`,
  `_target_problem`) uses `_overlap`: the paths as written, with links resolved (`realpath`), and the folders'
  device and inode compared with the other side and every folder above it (a bind mount or a disk mounted twice
  shows one folder under two names). A target that is itself a symbolic link is refused.
- **Copy.** Folders first, then files by path; rows that left the source (`gone`, `kept`) are never worked on.
  Each file: free space checked (`RESERVE` kept free), streamed into `.rc-move-<token>-<row id>.part` (`_temp_for`:
  the move's own random token is in the name, so a file of that name is this move's leftover and nothing else is
  ever removed as a temp) in the target folder with
  SHA-256 over the bytes read (the source disk is read once), fsync, mtime/permissions set, pages dropped
  (`posix_fadvise DONTNEED`) and read back to compare the hash (the new disk's bytes are proved), size/mtime/ctime
  of the source compared again on the open file (changed → pending), the temp's own size and date `lstat`ed (what the target
  stored: a FAT clock rounds), the row noted as `created` with its hash, the source's hash basis at the read and the
  copy's record, then `safe_move.rename_noreplace` into place (its placeholder on a file system without
  RENAME_NOREPLACE and hard links holds the move's token and the row id, `_placeholder`; a crash between the
  placeholder and the rename leaves one that the next run proves its own, `_own_placeholder`, and replaces; the
  placeholder's device, inode and status change time are recorded on the row by `rename_noreplace(on_reserve=...)`
  right after it was created and before it is written, so a half-written one at exactly that device and inode (its
  content the start of the placeholder) is the move's own too, and an empty one only with that status change time as
  well (a freed inode number given to a user's new empty file has another one; a row without it proves no empty
  file); one without the record is never removed: the row names the file and says what to do, `PLACEHOLDER_LEFT`), the
  copy's record checked once more, then `done`.
  **What makes a row verified** (nothing else does): that fresh copy, or a copy already in the target (a stop, a
  crash after the rename, a cancelled move taken up again) when `_source_unchanged` (the source's size, date, status change time and
  inode, just `lstat`ed, are exactly the hash basis: no slack anywhere, a row without the full basis never) and the target re-reads to the hash with
  an unchanged `lstat` around the read. A changed source always means a real copy; the old hash only lets `_ours`
  recognise the move's own outdated copy. A target name the move did not write is never replaced, and one it wrote
  is replaced or removed only while `_ours` holds (exactly the recorded copy size and date, or still the hash it was
  written with), asked again right before the unlink; otherwise the row fails with a message. An entry that changed
  kind (a folder now a file) has its old copy dropped first (`_drop_own`: a folder only when empty; a folder copy holding kept copies fails
  the row with `KEPT_INSIDE`). A leftover temp of this move
  is thrown away. Taking up a cancelled move again (`create` finds its marker) sets its verified file rows back to
  pending, so every copy left there is hashed again before it counts, and its measurement reads every `kept` copy
  back (`_look_at_kept(read_back=True)`). A `gone` row that still claims a copy (a shape a run
  never makes) stops a run with `LEGACY_ROWS` (cancel keeping the partial copy, start again); taking the move up
  again turns such rows into `kept` (unsure) copies, read back like the others. Progress is
  published at least every `SHOW_EVERY` seconds, also inside one big file. Links are recreated as links
  (`_link_problem`: an absolute link into the library or a relative link out of it is a problem, never rewritten).
  ENOSPC/EDQUOT, a vanished target (`MARKER` file with the move's token) or a source root that is not the measured
  one stop the run with a `StoppedResult`; other errors fail the one file. Failed files block the switch. Every
  "is it there" decision uses `_lkind` (`lstat`; only ENOENT/ENOTDIR mean absent, any other error is raised and
  fails the row or keeps the entry). The copy is recorded (`_record_copy`) before `rename_noreplace` gives it its
  name, so a crash after the rename finds the move's own file; a rename that does not happen restores the previous
  record (`RECORD`, or none when the move's own outdated copy was removed for it).
- **Never "gone" from a folder it cannot prove** (`_run_measure`, `_Run.check_source`, `sync_rows`, `_known_check`).
  `root_identity` of the library folder is recorded at the measurement and compared before every comparison, before
  every copy pass, before each copy of a gone entry is dropped, around every walk and twice right before the switch;
  a mismatch is a `_GuardStop` (`SOURCE_OTHER`), an unreadable root `SOURCE_GONE`, a move without the record
  (`LEGACY`) is refused with instructions. `walk` lists folders it cannot read in `unlisted`: rows under them keep
  their state, and a copy run stops naming the folder (`UNLISTED`). **A vanish never deletes a copy**: `sync_rows`
  marks a vanished row `kept` when the move made a copy of it (`created`; the copy stays in the target, the row's
  error says so, the log names it) and `gone` otherwise. **Kept copies are looked at like verified ones**
  (`_look_at_kept`): in every `_check_copies` (kind, size and date against the copy record) and, with their bytes read
  back against `sha256`, by "Check again" and by the measurement of a move taken up again; only while the target
  carries the move's marker, before and after the look (an unmounted new disk changes no record); a kept copy no longer in
  the target becomes `gone` (nothing claimed), one that changed becomes `damaged` (never deleted, never taken as
  good). A copy that cannot be looked at or read (an `OSError`, as opposed to a mismatch) keeps its row as it is and
  stops the step once the others are looked at (`KEPT_UNREADABLE`, every reason logged). `damaged` is not one-way:
  with `read_back` a damaged copy is read again (`_read_copy`), and one with the recorded `sha256` again is `kept`
  again (`KEPT_NOTE` or `KEPT_UNSURE` by `_source_unchanged`, its size and date as found recorded; a `DAMAGED_OK` it
  had is gone with it). `_damaged_check` stops the switch (`DAMAGED_STOP`, every path logged) until the user
  confirms exactly that set, each copy with its size and date (`_damaged_seen` in the token: a copy changed after the
  confirmation asks again); the rows then carry `DAMAGED_OK`, so a later stop of the same move asks only about
  others; a cancel (the route or the cancel job) and a move taken up again (`create`) drop it (`drop_damaged_ok`).
  Confirmed damaged copies of files the database lists become missing files at the switch, and `switch` refuses
  while an unconfirmed one is left. A kept file copy whose name comes back as another kind of entry (a
  folder) is never dropped to make room (`KEPT_RETURNED`: the row fails until the user moves the copy away). The
  mass-vanish rule is cumulative per move: `sync_rows` counts every
  file row that vanished now or earlier and is not `vanish_ok`, against every file row the move ever had, and raises
  `_Vanish` (before writing anything) when `_vanish_trips` (more than `VANISH_FILES` and more than `VANISH_SHARE`, or
  half of a small library and at least two, or an empty walk while file rows exist). A file that vanishes under
  `_copy_row` stays pending for the next comparison (never marked there). Right before the switch `_known_check`
  looks up every `known_files` path in the source and the target: a `kept` one whose copy is in the target exactly as
  written (`_same_copy`) stays in the library from there (one that changed becomes `damaged` and stops); one that a
  walk of this move saw, with no copy, stops the switch (`KNOWN_GONE`). The run's result and
  `result_json["vanished"]` (`_vanished`) count and name, each group apart, the sound kept copies, the kept copies
  that were not verified against the file's last version (`unsure`: the new folder may hold an older version), the
  confirmed damaged ones and the gone files (also those under the limit); the files route lists them
  (`state=vanished`). Every stop that asks for a confirmation about files logs each of its paths. **Confirmations are bound to the exact stop**: every guard
  stop stores a `token` (`_token`: the kind with the sorted set of paths, or the folder identity seen) and the first
  `SAMPLE` paths; `confirm_gone` (route `confirm-gone`, admin, CSRF) needs kind, count and that token, and the run
  that uses it derives the token again from what it sees: another set (even as large) or another folder stops again
  with the new list. Every job step takes the stop off the move at its start (`_take_confirmation`; only the copy and
  the measurement use a confirmation), and the continue, verify, measure and cancel routes drop one that waits
  (`drop_confirmation`). A confirmed identity becomes the recorded one, a confirmed vanish set becomes `vanish_ok`,
  confirmed known files become missing files at the switch (`switch(missing=...)`). The measurement applies the same
  rule to the files the database lists that its walk did not find (`_known_absent`, `KNOWN_ABSENT`): a first
  measurement of an empty mount point never plans a move of "0 files".
- **Final passes and the switch.** After the copy, `_settle` compares: the source walked again (`sync_rows`: new →
  pending, changed → pending (also a pending row whose file changed again, or changed kind), vanished → kept or gone,
  never a copy dropped), every verified copy `lstat`ed in the target against its copy record
  (`_check_copies`, every round), verified rows whose record does not prove them demoted (`_demote_unproved`: copied
  again), sources whose date lies within `RECENT_NS` of the moment their hash was taken read again and hashed, and
  every verified link's text compared (`_recheck_recent`: a rewrite in the same clock tick keeps size and dates; a
  difference clears the hash basis, so a real copy follows); rows still pending count as changes, so another pass
  copies them. Every copy pass is followed by a comparison, up to `FINAL_ROUNDS` passes, then `KEEP_CHANGING` (a
  source whose status change time keeps moving ends there too: each change only costs a copy). Then, under
  `DUMP_LOCK` (`locks.background_hold`), up to `HOLD_ROUNDS` more: compare (and copy if needed), `check_target`,
  `tracked_excluded`, this move's temp files removed by row id (`_drop_temps`), once more `_check_copies` +
  `_unsettled`, the source identity, `_damaged_check`, `_known_check`, the source identity again, every check that
  can refuse the switch (`switch_problem`: the library's folder, `_unsettled`, unconfirmed damaged copies,
  `path_clash`), and only then the folders' dates and permissions (`_settle_dirs`: only folders the move made,
  `created`, never through a link; a folder that was in the target before keeps its own; nothing is written into them
  afterwards; a switch refused after all gives them back the owner's write permission, `undo=True`) and `switch`. `switch` refuses a copy move
  while `_unsettled` (NULL-safe: `IS DISTINCT FROM`, `coalesce`) finds any row that is not verified or kept, gone
  while claiming a copy, or verified with an incomplete record or a hash basis that does not describe the source as
  last seen: no library switches with a file that is not proved in the new folder. It also refuses, before writing,
  when `path_clash` finds a row of a unique path column (`UNIQUE_PATHS`) already at a path a rewritten row would get
  (a stale row under the target); the copy run turns that into a stop with the message.
  `at_switch` is set only on rows whose hash describes their source. A failure after the switch's commit (marker,
  caches, watcher) is logged and the switch still reported. It rewrites every stored path in one transaction (`rewrite_root`), records
  the old folder's resolved path (`old_real` in the result), removes the marker (a crash before that: removed at the
  next start by `drop_stale_markers`), invalidates the Dump and Home caches, the folder-exists cache and the Dump
  cover counts, and restarts the watcher (its catch-up scan only `stat`s: dates were kept, nothing is read again).
- **Old copy.** Removed only on the user's request. `remove_old_problem` (API and job, and shown on the page)
  refuses the whole step when the old and new folders overlap (`_overlap`), when the old folder leads elsewhere than
  at the switch (`old_real`, kept in `result_json` across reports), when it cannot be read or its `root_identity` is
  not the recorded one, when the new folder is missing, or when any library or app folder (data, reader cache,
  thumbnails, trash) overlaps the old folder. An old file that is not found counts as removed only when
  `_old_root_ok` holds at the end of the run (never for a move without the record). Then file by file, each check right before its `unlink`: the row's hash describes
  its source (`hash_size`/`hash_mtime_ns` = size/mtime), no link on the way to the old file (`realpath` of its
  folder), the old file is on the device the measurement recorded for its place (`_devices`: the library folder's,
  or that of the deepest recorded mount point holding it; a disk mounted inside the old copy later is never
  emptied, `OTHER_DISK`), the old file still has exactly that size and mtime (a link: its text's hash), its device and inode differ
  from the new file's, the new file reads back with the recorded SHA-256 (`_hash_of`), the OLD file reads back with
  it too (a same-size rewrite with the date kept is caught; both sides are read), and its `lstat` is unchanged after
  those reads (its status change time too); then empty folders of the move (never through a link, never the new
  copy's own folder). The recorded basis is compared by size and date only: the old file's bytes are read anyway,
  and a status change time moved by the removal itself (a hard link's count) must not keep files forever. The
  library root folder is never removed. Removed rows lose `at_switch`; while any verified file is kept the move
  stays `switched` with a message (remove again, or keep it), else `done`. Kept rows (no source left) have no
  `at_switch`: there is nothing to remove for them.
- **Cancel with the removal of the partial copy** (`_run_cancel`). `cancel_problem` (the route answers 409 with it,
  the job checks again and stops with it, the move stays open): while the move wrote copies, the library's folder
  must be the recorded one and readable, else nothing is removed (an unmounted or dying source disk: the copies may
  be the only bytes left). Then file by file: only a copy whose original provably still holds the same bytes
  (`_original_problem`: the cheap look first, an entry of the copy's kind whose `lstat` is exactly the row's hash
  basis and that opens for reading with the same `fstat`, a link whose text has the hash; then, for a copy `_ours`
  still recognises, the original is read in full from the disk (`read=True`, `_sha_fd` with the cache dropped) and
  must have the row's SHA-256 and the same basis after the read; no basis, another kind, a changed, truncated or
  replaced file, a read error, other bytes or any other error keeps the copy, listed with the reason); the source
  identity (`_source_problem`, one look at the folder) is checked right before every removal (a change keeps every
  copy not removed yet). The job reads about as much as the copy did: `ctx.yield_point` before every file (the
  user's Stop leaves the move open with `CANCEL_STOPPED`), `_live` with `step: "cancel"` (files and bytes read) for
  the page. The move's own temp files are removed (`_drop_temps`) even when the library's folder stopped being the
  measured one during the removal: a temp is an unfinished write of this move in the new folder, never a verified
  copy, so it holds no file the user could lose.
- **Manual mode.** `known_files` (comics, variant covers, audiobook tracks, video lessons with their subtitle files
  and attachments, podcast episodes' audio and video files and extracted audio) checked in the new folder by path and
  size (`_manual_state`: a size the library does not know, stored as None or 0, never accepts an empty file,
  `EMPTY_FILE`), optionally by content against the old folder; by default contents are not compared, and the switch
  dialog says so and offers the comparison first; files a requested comparison could not reach (the old copy gone or
  unreadable) are counted (`not_compared`) and the dialog keeps the "names and sizes only" warning for them. The switch is a request (`FILES_LOCK` + `DUMP_LOCK`) that runs
  `check_target` again and `stat`s every known file once more: a file the check found fine that is missing or
  different now refuses the switch ("check again"); accepted missing files get `Comic.missing`, and an audiobook,
  course or podcast whose own file or folder is missing gets `missing` (`_flag_missing_items`); a single missing
  track, lesson, subtitle, attachment, episode or variant cover is left to the next scan.

**Where absolute paths are stored** (all rewritten by `library_move.rewrite_root`, which `maintenance.fix_moved_mount`
uses too; a new column that stores a library path must be added to `PATH_COLUMNS` or `JSON_COLUMNS`):
`libraries.path`, `comics.path`, `comics.unpack_note` (the folder a Dump ZIP was unpacked into), `audiobooks.path`,
`video_courses.path`, `podcasts.path`, `variant_covers.path`, `own_places.path`, `trash_items.original_path`, `trash_items.trash_path`,
`organize_items.dest_path`; inside JSON: `own_places.pending_json` and `gone_json`, `trash_items.snapshot_json` (a trashed lesson's
`folder`), `dump_actions.payload_json` (a stored Dump edit's file stamp), `jobs.params_json` of every job (an interrupted,
stopped or failed one may be resumed or retried with its parameters, e.g. `scan_paths`), and every value of the
`settings` table; dictionary keys are rewritten too (`_unzip_depth` is keyed by path). Relative paths (`audio_tracks.rel_path`,
`video_lessons.rel_path`, `podcast_episodes.audio_rel`/`video_rel`, `podcast_extracts.audio_rel`/`video_rel`, `video_courses.attachments_json`, `thumbs_json`, subtitle rows) need nothing. Caches are
keyed by comic id + mtime (reader cache, covers, previews, offline bundles) or by content (KOReader hashes), so a copy
that keeps mtimes keeps them valid. A move is refused while the data folder or a cache folder lies inside the library
(their settings would follow the paths, their files would not; the trash folder can never be inside one), and a
target overlapping any of them is refused too.
