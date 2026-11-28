# Moving a library to another folder or disk

*Admin → Libraries*, the arrow button on a library's row: **Move to another folder / disk**. It works for every
library and for the Dump. Reading progress, covers, metadata, lists, notes and the trash keep pointing at the right
files: the app rewrites every stored path at once, so nothing is scanned or imported again.

There are two ways.

## The app moves the files

1. Enter the new folder (as the container sees it, e.g. `/library2/Comics`). It must be empty (or not exist yet:
   the app creates it), writable, and outside every library, the trash folder, the app's own folders and the old
   copy of another move. It must not be a symbolic link (enter the folder the link points to). These checks look at
   where a path really leads: links on the way are followed, and a folder that is the same as another one on disk
   (a bind mount, the same disk mounted twice) counts as the same folder. The same holds when the library's own
   folder is reached through a link.
2. The app **measures** the library first: every file on disk, not only what the library lists (your own notes,
   sidecars, cover folders and attachments move too), plus the free space in the new folder. The page shows both
   numbers and refuses a folder without enough room (a safety margin of 2 %, at least 1 GB, is kept). Problems are
   listed before anything is copied: links that would point somewhere else from the new place, files that cannot be
   read, names that clash on a disk that ignores upper/lower case, paths too long for the new disk. NAS snapshot
   folders, recycle bins and similar system folders are not moved and are named; a file the library lists inside
   such a folder is a problem too (it would be missing after the move): move it out or remove it from the library.
   Files the library lists that are not in its folder are named; they become missing files at the switch. When many
   of them are missing at once (or all: the folder of a disk that is not mounted is empty), the measurement stops
   instead: mount the disk and measure again, or confirm that they were removed on purpose.
3. **Start the copy.** It runs as a job (the jobs dock shows it; the Libraries page shows files and bytes done, the
   speed, the time left and the current file). This can take hours for a large library on hard disks. Meanwhile the
   library is **read-only**: uploads into it and Dump accepts into it are refused, nothing goes to the trash, the
   folder watcher leaves it alone and other jobs that change files wait. Reading keeps working from the old folder.
4. Every file is written under a hidden temporary name, flushed to the disk, read back and compared with the original
   (SHA-256), and only then given its real name, with the original's date and permissions. A half-written file never
   looks finished. The app notes the checksum, the original's size, date, status change time and inode at the time it
   was read (the status change time cannot be set back by a tool that restores dates, and a file replaced by another
   one has another inode), and the copy's own size and date as the new disk stored them (a disk with a coarse clock,
   such as FAT or exFAT, rounds dates). The move only ever reads the library's files: it never changes their
   permissions, dates or links.
5. Before the switch, the app compares the library with the copy once more, as often as needed (a few rounds): files
   that changed or appeared during the copy are copied; a folder that became a file (or the other way round) is
   copied as what it is now; every copy is looked at in the new folder (size and date exactly as
   written) in every round and once more right before the switch. A copy counts only while the original is exactly
   as it was when the copy's checksum was taken: any change of its size, date, status change time or inode means a
   real new copy (a change of permissions by another program counts too; it only costs a copy). A file whose date
   lies within 5 seconds of the moment it was copied is read again in the final rounds and compared by checksum, because
   a rewrite within one tick of the disk's clock (up to 2 seconds on FAT or exFAT) can keep its size and its dates;
   every link's text is compared again too. Right before the switch every file the library lists is looked up in the
   library's folder and in the new folder. The library switches to the new folder only when every file and folder
   still in the library's folder is verified there; if files keep changing, the copy stops ("files in the library
   keep changing") and the library stays in its old folder until a later *Continue*.

   **Files that go away during the move keep their copies.** A file that is no longer in the library's folder after
   the move copied it is never deleted from the new folder: a file that vanishes may be on a dying disk, and its copy
   may be the only one left. Its copy stays where it is, the file is marked "no longer in the library's folder" on
   the Libraries page, the result of the move says how many and names the first few, the list can be downloaded and
   the app log names every one. A file the library lists whose copy stays is simply in the library from the new
   folder after the switch (not missing). If you removed such files on purpose, delete their copies in the new
   folder after the move. A file that comes back before the switch is compared and copied again like any other.
   A folder that became a file while copies of files it held were kept, or a file whose kept copy is in the new
   folder and whose name comes back as a folder, cannot get its new content in the new folder until the kept copies
   are moved out of the way by hand: the copy stops and says so (the kept copy is never deleted to make room).

   Kept copies are watched like every other copy: in every round each one is looked at in the new folder (size and
   date exactly as written), and *Check again* and a move taken up again read each one back and compare it with its
   checksum. A kept copy that disappeared from the new folder is no longer claimed; one that changed there (a failing
   new disk, a program that wrote into it) is never deleted and never taken as a good copy: the copy stops before
   the switch and names every such file. Look at them; if the library may switch with them as they are, confirm it
   (**Switch with these copies as they are**): files the library lists among them are flagged missing at the switch
   (the app log names each one), the others stay in the new folder as they are. Nothing remembers them after that: a
   later library scan reads whatever file is at such a place and shows it as a normal item again, with the changed
   bytes. So after the switch replace each damaged file with a good copy, or delete it. The confirmation covers each listed copy as it was shown (its size and date):
   a copy that changes again before the switch asks again, and a cancelled move (or one taken up again) asks again
   about every such copy. A changed copy that you put back exactly as it was written (from another copy you have) is
   recognised by *Check again* (or a move taken up again) and kept as a good copy again. A kept copy that cannot be
   read at all (a read error, not other bytes) is left as it is: the step stops, says so, and you try again when the
   new folder can be read.

   The result of the move tells the kept copies apart: those verified against the last version of the file the move
   saw, and those of files that changed (or were not verified again) before they left the old folder. For the
   second group the new folder may hold an older version than the one that was in the old folder last; the result
   and the Libraries page say so in a warning of their own and name them.

   **A disk that goes away never counts as deleted files.** A disk that is not mounted (or a network share that
   dropped, or a container started without its disk) leaves an empty folder at the library's path, and an empty
   folder looks exactly like "every file was deleted". So the app notes which folder it measured (its device and
   inode, whether it is a mount point, and the folders inside it where another disk is mounted) and looks at it again before every comparison, before every copy pass and
   right before the switch. It decides that a file left the library only from that folder, and only in these limits:
   - the library's folder is another folder now, or cannot be read: the copy stops ("the library's folder is not
     the folder this move started with"), nothing is changed;
   - a folder inside the library cannot be read (no permission, a disk error): the copy stops and names it;
     nothing under it counts as gone;
   - more than 20 files and more than a tenth of the files the move has seen are gone (in a small library: half of
     its files, at least two), or the folder is empty while files were measured in it: the copy stops and names the
     numbers and the first files. The count covers the whole move, every comparison, *Continue* and measurement
     together, so many small losses add up; files already confirmed (below) no longer count;
   - a file the library lists (a comic, a book, a track, ...) went away during the move before it was copied (so
     the new folder has no copy of it): the copy stops before the switch and names it;
   - a kept copy changed in the new folder (above): the copy stops before the switch and names it.

   Each of these stops leaves the library in its old folder and the copy as it is. Mount the disk and *Continue*: the
   app compares again. If the files really were removed on purpose, or the disk came back as another device (a USB
   disk plugged in again can get another device number), the Libraries page offers **These files were removed on
   purpose** or **The folder is right** for that stop; the dialog lists the first files and offers the full list as
   a download (the app log names every one too).
   The confirmation covers exactly the files (or the folder) that stop showed and is used by the one run that comes
   right after it: if other files go, even as many, or the folder changes again, the copy stops and asks again, and
   any other action on the move (*Continue*, *Check again*, *Measure again*, *Cancel*) drops a confirmation that has
   not been used yet. Files the library lists that were confirmed as removed (with no copy) become missing files at
   the switch, as with *I moved the files myself*; the copies of confirmed files that were copied stay in the new
   folder as described above.
6. **The old copy stays.** The Libraries page shows "Old copy at …, size". **Keep the old copy** leaves it where it
   is and the app stops tracking it. **Remove the old copy** goes file by file and deletes an old file only when all
   of this holds right before the delete:
   - the old file is reached without a link on the way, is on the disk the library was measured on (a disk mounted
     inside the old copy later is never emptied), and is still exactly as it was copied (size and date; a link's
     text);
   - it is not the new file itself under another name (device and inode are compared);
   - its copy in the new folder is read back and has the checksum (SHA-256) taken when it was copied;
   - the old file itself is read back and has that same checksum (a change that kept the file's size and date, by a
     tool that restores dates or within the same second, is caught here).

   Reading both sides is the price of deleting an original: the removal reads the whole new copy and the whole old
   copy once, so it takes about as long as reading the library twice.

   Anything that fails a check is kept and listed; while such files remain, the old copy stays tracked (remove again
   later, or keep it). The removal refuses to delete anything at all, and the page says why, when the old folder
   and the new folder are the same place on disk (the old folder replaced by a link to the new one, a bind mount,
   the new disk mounted at the old place), when the old folder leads somewhere else than at the switch, when the
   new folder cannot be found, when the old folder cannot be read or is not the folder the library was moved from
   (another disk mounted there, or the empty folder an unmounted disk leaves), or when a library, the Dump, the
   trash, the data folder or a cache folder is at, inside or around the old folder. An old file that is not there
   any more counts as removed only while the old folder is provably the one the library was moved from; otherwise
   it stays on the list.

   While the old copy is tracked, no library and no trash folder can be put at, inside or around it (the path edit
   is refused with a message): finish with the old copy first.

### If the copy does not finish

Stopping the job, a restart of the app or the machine, a full disk, a disk that disappeared (the new one or the
library's own, see step 5), files that cannot be read: the library simply stays in its old folder, fully usable. The Libraries page shows the unfinished move with the
numbers (copied and verified, still to copy, failed with the reason; the full list can be downloaded) and offers:

- **Continue**: copies only what is not verified yet. Files copied before are not copied again when the original is
  still exactly as it was when they were copied (a copy kept in the new folder is then read back and checked by its
  hash); an original that changed since is copied again. Temporary files a cut-off run left in the new folder are
  removed (by this move's own names, before the switch and by a cancel; never a file or folder of anyone else). A
  file in the new folder that this move wrote but that changed since (by hand, for example) is never replaced: it
  is listed, and the copy stops until you remove or rename it.
- **Check again**: reads back every verified copy in the new folder and compares it with its hash, and looks at the
  original (size and date); missing, changed or damaged copies, and copies of originals that changed, are copied
  again by the next *Continue*. Kept copies (their originals left the library) are read back too; one that changed is
  marked so and stops the switch until you confirm it. It never marks anything as verified.
- **Cancel the move**: the library stays where it is. Optionally the partial copy is removed: only files this move
  wrote and that are unchanged, its temporary files, the folders it made once empty, and its marker file. A copy is
  removed only while its original provably still holds the same bytes: the original must be the same kind of entry,
  exactly as it was when the copy's checksum was taken (size, date, status change time and inode), and it is then
  **read again in full** and must have the copy's checksum. Reading every original again takes about as long as the
  copy did; the removal is a background job with its progress on the Libraries page and can be stopped like the copy
  (the move then stays open; cancel it again to remove the rest). A copy whose original is gone, of another kind, cut
  short, replaced or changed, cannot be read (a read error) or reads back different (or that was never verified
  against it) stays and is listed with the reason: it may be the only copy of those bytes. Before every
  removal the app looks at the library's folder again; while it is not the folder the move measured (a disk that is
  not mounted) or cannot be read, nothing is removed and the move stays open (if that happens during the removal,
  every copy not removed yet stays); you can still cancel it keeping the partial copy.
- **These files were removed on purpose** / **The folder is right**: only after a stop that asks you to look at the
  library's folder (step 5), and **Switch with these copies as they are** after a stop about kept copies that
  changed in the new folder.

Cancelled without removing the partial copy, it stays, and a later move of the same library into the same folder
takes it up again: every copy left there is read back and compared with its checksum before it counts as done, the
kept copies of files that left the library included (one that changed meanwhile is marked so, and the copy stops
before the switch to ask about it).

Files in the library are never deleted or changed by a move until you remove the old copy.

### The same disk

A move to another folder on the same disk copies too (it needs room for both copies). A rename would be faster, but
it would take the files away from the old folder: a cancel could no longer leave the library as it was and there would
be no old copy to fall back on.

## I moved the files myself

For a copy made with other tools (rsync, a NAS file manager, a disk swap). Enter the new folder; the app checks that
every file it knows for the library is there under the same relative path with the same size: comics, books and
magazines, variant covers, audiobook tracks, video lessons with their subtitle files and attachments, podcast
episodes (audio and video) and audio extracted from them. Your own notes and other files the library does not list
are not checked. **By default only names and sizes are compared, not the contents**: a file of the right size whose
contents are damaged or still zeros (an interrupted or preallocated copy) passes. An empty file is never taken as
fine when the library knows no size for it (subtitles, some attachments): it is listed as different. The check
report and the switch dialog say when contents were not compared, and the dialog offers **Compare the contents
first**, which reads every file in both folders; use it when you have the time, and before you delete the old copy
yourself. A comparison needs the old copy: files it could not reach (the old folder is gone already, or a file there
cannot be read) are counted in the report as not compared, and the switch dialog warns that only their names and
sizes were checked. Missing or
different files are listed (and can be downloaded). **Switch** only when everything is there, or tick "Switch anyway"
to accept the missing ones. At the switch a missing comic, book or magazine is marked missing, and so is an audiobook,
a video course or a podcast whose whole file or folder is missing; a single missing track, lesson, subtitle,
attachment, episode or variant cover inside a folder that is there is noticed by the next scan of the library (the
folder watcher starts one after the switch when it is on). At the switch the app looks at every file again: if the
new folder lost or changed a file since the check, the switch is refused until you check again. The old folder is
never touched in this mode.

## Replacing a disk at the same place

The app moves between two folders it can see at the same time. To replace the disk a library is on with a new one:

1. Mount the new disk at a second place (e.g. `/library2`) next to the old one, and move the library there with
   *The app moves the files*.
2. Remove the old copy (or keep it) while both disks are still mounted at their own places. If the new disk is also
   visible at the old place (mounted twice, a bind mount, a link), the app refuses to remove anything ("the same
   place on disk"); if the old disk is already gone, there is nothing to remove: choose *Keep the old copy*.
3. Only then take the old disk out. To have the new disk at the old place again: stop the app, mount the new disk at
   the old place instead of the second one and start the app. Then look at the library's path in Admin → Libraries:
   - if the second place is gone altogether (its mount point disappeared with the mount) and the old place lies at or
     under the collection folder the app is configured with, the app has already pointed the library back to the old
     place at the start (it notices a folder that moved to another mount) and there is nothing more to do;
   - otherwise (the second place still exists, e.g. as an empty folder, or the old place is elsewhere) the library
     still points at the second place: use *I moved the files myself* with the old path (the files are all there, so
     the check finds nothing missing).

## Good to know

- One move at a time: while a move has not switched, the other libraries' Move buttons wait. A library with an
  unfinished move cannot be removed or have its path edited, and no library can be put into the new folder of a
  move under way.
- The copy keeps file dates, so the reader cache, covers and previews stay valid.
- A library folder that is a mount point is fine: removing the old copy removes the files in it, never the folder.
- Symbolic links are copied as links, never followed.
- **Backups:** a backup made before the switch still names the old folder. After restoring one, the library points
  at the old folder: if the old copy was removed, its files show as missing (nothing is forgotten on its own). Use
  *I moved the files myself* with the new folder to point it back.
- The app log (Admin → Diagnostics) has a line for the measurement, the start, the switch and the removal of the
  old copy, and a warning for every stop or file that could not be copied.
- **What the checks cannot see.** Changes are found by size, date, status change time and inode, and by checksum
  where it matters. A rewrite that keeps the size and sets the date back is seen by its status change time. What is
  left: a file rewritten twice within one tick of the disk's clock with its dates restored each time; a file system
  that does not keep a real status change time or real inode numbers (some network shares and FUSE file systems
  invent them); a network share that caches file details and shows another machine's change only after a while.
  Such a file may switch with its older bytes. Nothing is lost: *Remove the old copy* reads the old file too and
  keeps it ("its content differs from the verified copy"). A copy in the new folder changed with its size and date
  kept is found by *Check again* (it reads every copy back). Let other machines stop writing to the library while it
  is copied. Something that changes a file's permissions or attributes again and again (a backup tool) makes the
  copy stop with "files in the library keep changing"; *Continue* once it is quiet.
- File systems that hash their inode numbers (some FUSE and union file systems use numbers above 2^63) are fine:
  the numbers are stored so that they still compare exactly.
- On a network share without atomic "rename without replacing" and without hard links, the app reserves a file's
  final name with a small placeholder that names the move; the move notes which file the placeholder is before
  writing into it. If the app is cut off right then, the next run recognises its own placeholder (also an empty or
  half-written one it noted; an empty one only while it still has the status change time it had when the move
  created it, so an empty file you made at that name later is never taken for it) and finishes the file. A file of
  that name that is not provably such a placeholder is
  never touched: when it looks like one cut off before it could be noted (empty, or the start of a placeholder), the
  list names it and says to delete it, then continue.
