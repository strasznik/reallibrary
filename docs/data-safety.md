# Protecting files and the catalog

- Check the library mode before changing a path. Use the existing write guard for every side effect.
  Removing an in-place item hides it. Renames, sidecars and archive writes belong to managed libraries.
- Move a file with `safe_move.move_file` only: it never replaces another file, notices a source that somebody wrote to
  during a copy to another disk, takes a disk that refuses dates or permissions, and moves a symbolic link as a link.
  Compare two paths with `safe_move.same_entry`: on a disk that ignores case "Dc" and "DC" are one folder. A change
  made of several moves writes a journal first (`audiobooks.Move`), and the next start finishes or undoes it.
- Choose a folder name with `organizer.safe_folder`. It avoids the names the scan passes by (`scanner.seen_folder`).
- A folder that is not there proves nothing: its disk may be away. Forget no trash item, and follow a renamed mount
  only when the library's own files are found under the new name (`maintenance.fix_moved_mount`).
- Setup records each directory it creates and each exclusive cache marker with its filesystem identity.
  Rollback walks the list backwards, skips symbolic links and replacements, and removes only empty directories.
  A dangling link occupies a path. See [setup](setup.md) and the regression cases in test_setup_wizard.py.
- A bulk preview reads the catalog without opening files. Include alternate formats when they follow the main
  book. Revalidate each item at execution, as a file, a permission or a library may have changed.
- For a library relocation, follow [Moving](MOVING.md) and the [copy journal](jobs.md#moving-a-library).
  Diagnostics counts logical bytes where the operation already knows them. A verified copy reads the source
  and rereads the destination. Downloads report catalog size, even if a client disconnects early.
- A library whose disk is not there is never written to and loses no items
  (`backend/app/services/library_disk.py`). What decides is whether one of the files known in it is there, then
  whether the folder is the one that held them (`Library.folder_ino`), never the bare existence of a folder: a mount
  point without its disk is an empty folder. Writes under a library go through `write_guard`, which asks; a step that
  makes a folder first asks before it. Diagnostics and Admin → Libraries name such a library. A folder emptied or
  replaced on purpose is confirmed there by an administrator (`POST /api/admin/libraries/{id}/accept-folder`).
- Backups use the online SQLite backup API. Verification reads the ZIP, restores a temporary database and
  checks core tables and SQLite integrity. A failed trial prevents publication or restoration. When the
  temporary disk has no room for the trial, a new backup is kept without the badge and a restore stops. The badge
  records the last successful check for a given archive size and modification time. Recheck after transfer.
  Protect the archive like the live database. It includes credentials and excludes the collection itself.
  Of the data folder it holds only texts (`backup.TEXTS`: notes, subtitles made for in-place courses). A restore
  writes the missing ones, never over a file, and ignores every other path an uploaded ZIP names.
- Database ids are given again after a delete. Never keep something under an id without a foreign key unless
  `services/left_behind.py` lets go of it. Folders of the data folder kept for a removed item move to
  `data/extras/removed`; nothing in them is deleted, and the user may.
