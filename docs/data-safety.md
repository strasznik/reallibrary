# Protecting files and the catalog

- Check the library mode before changing a path. Use the existing write guard for every side effect.
  Removing an in-place item hides it. Renames, sidecars and archive writes belong to managed libraries.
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
