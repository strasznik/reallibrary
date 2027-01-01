# History

What was added or changed in each version of RealLibrary (RealComics until 0.03). The current version is in [`VERSION`](VERSION).

New work is recorded under **Unreleased**. When a release is made the version goes up one step: the part
after "1." is a counter that goes up by one (1.0, 1.1, ..., 1.9, 1.10, 1.11, ...); the Unreleased entries then
move under the new version heading (with the date) and `VERSION` is updated. 1.0 is the first public release;
the 0.x versions below are the history before it.

## Unreleased

### Features
- Administrators can use optional catalogue plugins on comic and manga series pages to find missing issues, chapters and the next volume, then open matching entries.

## 1.21 (2027-01-01)

### Fixes
- Reading order by first publication: opened under another spelling than the library uses ("Spiderman" for "Spider-Man"), it now shows your saved changes and the lock.
- Reading order by first publication: two changes made at the same moment, in two tabs or by two people, are both kept, and a change made while the order is being locked is refused.
- Corrections: undoing one also brings back the mark "(a guess)" of a title or an author and the end of a range of numbers ("1-10" no longer stays "1"). This holds for corrections made from now on.
- Articles: "Store the pictures" no longer writes over a change you made to the article in another program while the pictures were being fetched.
- A library whose disk is not connected while its folder holds some other file: deleting a missing article or YouTube video is refused there, so its entry and its read state are not lost, and a copy of an audiobook, a video course or a podcast in the Dump no longer takes the entry of the original.
- Replacing a comic's or a book's file with an upload waits its turn: while a job moves files it is refused before the upload starts, so the new file can no longer end up in a folder the item has just left. When the disk is full or the folder cannot be written to, the page says so.
- Converting CBR, CB7 and CBT files to CBZ keeps the owner and the permissions of the file, so other apps and users can still open it. Files converted before stay as they are.
- A move, a replaced file or an accepted Dump file that succeeded is no longer reported as failed when only the clean-up after it did not work (a file of the app's own that could not be removed): it is a warning in the log now.
- The list of reading plans opens several times faster when many characters' orders are saved.
- Search on the home page after one or two letters in a large library no longer draws every matching series at once: the first ones appear right away, more as you scroll. The number on the “Series” button still counts all of them.
- Duplicates: “Select smaller files” no longer ticks files of two series that would not be removed anyway (another language, a language that is not known), so its number of files is right, and such a file says why it stays.
- Admin panel → Metadata and AI: a ChatGPT card you closed no longer opens by itself.
- An open reading order and the magazines to join on a Magazines library refresh by themselves after a scan and other jobs that change the library, and when the magazines to join cannot be read, the page says so.
- Dependency updates: FastAPI 0.168.5 (finds the right address of the API faster).
- A book kept in several formats or versions shows the newest place, whichever file you read: in “Continue reading” and “Recently read” on the home page, once per book, and on the book's own page. “Continue” opens the file you read last.
- A book read in another of its formats or versions counts everywhere else too: for "Next up", the filters "Unread", "In progress" and "Read" with their numbers, the sort "Recently read", the series, and the lists an AI client gets (MCP). The OPDS list "Continue reading" offers an e-reader the file you read last when it can open it, and names a page only with the file it was made in.
- Two first saves of the place in a comic, a book, an audiobook, a podcast, a video or an article, or of a book's reading status, at the same moment (two tabs, two devices) no longer end in an error for the second one.
- KOReader sync: a question about a document the library does not know no longer opens the same unreadable e-books again every time; such a file is tried again after an hour.
- A library whose path leads through a hidden folder (a name that begins with a dot) is watched like any other, so new files in it come in by themselves.
- Disk cleanup leaves empty hidden folders alone, such as Syncthing's ".stfolder": without it Syncthing stops syncing the folder.
- Files with a very long name (236 bytes and more) get their metadata file next to them too, like every other file.
- Converting CBR, CB7 and CBT files to CBZ keeps every page when two pages have names that differ only in upper and lower case and the disk does not tell them apart.
- A background job that ends the server (for example by taking all the memory) is no longer started again for ever: after the third time in a row it is marked as failed, names itself in the job history and waits for Retry.
- Emptying a large trash no longer takes minutes when there are many large reading plans: each plan is read once, not for every deleted file.
- On the two days a year when the clocks change, the AI usage of "today" and the daily limit of web searches count from midnight, not from an hour before or after it.
- An infinite number in an answer of the AI is an empty field; before, the item failed with an error.
- An Anthropic account without credit stops that AI provider, as a rejected key does, instead of putting the comics aside for a month as failed.
- On a browser shared by several users, downloaded comics, books and audiobooks are listed and opened only for the user who downloaded them, and the stored copy opens only when the server does not answer, never when it refuses the item.
- The API documentation page for administrators (`/api/docs`) loads one fixed version of Swagger UI whose files must match a known hash, has a content security policy of its own and no longer asks another site for its icon.
- Changing your password: after five wrong current passwords in a browser left signed in, the next tries wait longer and longer, as at the sign-in. Your other devices and the sign-in itself do not wait because of it.
- Where registration is open, one address can make a few accounts in a row and then waits longer and longer between two tries.
- Until the setup wizard is finished, the server's folder paths are told only to the signed-in administrator, not to anybody who opens the address; the wizard fills them in right after the account is made.
- An address no file can have (`/%00`, or a very long one) opens the app's page like any other unknown address, instead of an error 500.
- File names with a word for "issue" before the number ("Example nr 12", "Example Nr.12", "Example - zeszyt 3", "Example Issue #4") are read as that number of "Example"; the word no longer becomes a part of the series name. "No." stays, because it stands in titles, and files already in a library keep their names.
- Volumes written with a word are read as volumes: "Example Volume One", "Example Book Two", "Example Compendium Three", and "Example - Book 2". A number word counts only after Vol, Volume, Book and Compendium, and a title that ends in "Book" ("The Jungle Book 2") stays whole. Files already in a library keep their names.
- A month in a ComicInfo.xml that is no month (-1, 0, 13) is ignored instead of stored.
- "Digital", "Webrip" and other source words outside brackets after the year ("Example 001 (2016) Digital.cbz") no longer hide the issue number. Files already in a library keep their names.
- The readers of comics and books leave Ctrl, Alt and Cmd shortcuts to the browser: Ctrl+F searches instead of switching to full screen, Alt+Left goes back.
- In the readers of comics and books Space on a button reached with the Tab key presses it instead of turning the page. After a click with the mouse Space still turns pages.
- The e-book reader keeps the page layout of the books read last only, and these layouts make room for reading progress that waits to be sent: a full browser storage no longer loses it.
- The audiobook player hands the title and the cover to the lock screen only when they change, not several times a second.

## 1.20 (2026-12-28)

### Features
- Reading plans can be locked: "Lock plan" on a plan's page keeps its order as it is. A locked plan cannot be recalculated or deleted until an administrator presses "Unlock plan", and "Recalculate all" leaves it alone.
- Reading order: all comics of a character or a team in the order their stories were first published, writer by writer, with the next one to read marked. Open it from a search in Comics or on Home, from a series, a tag or Reading plans ("By first publication"). Collected editions stand by the issues inside them, editions that overlap stand next to each other with their issue numbers, and what has no known date is listed at the end instead of being placed by the year of the edition. New comics fall into place by themselves. An administrator can set a date or a writer, move comics, take them out, lock the order, and ask the AI for the missing dates.

## 1.19 (2026-12-26)

### Features
- Duplicates: "Select smaller files" ticks every copy but the largest file of each group, also in the groups "One comic in two series?", which "Select all" leaves alone. Protected files are not ticked, and neither are a smaller file marked "Best quality" and files of a clearly different length: those groups are counted so you can compare them. When you tick the copy marked "Best quality" yourself, the page and the confirmation say so.

## 1.18 (2026-12-25)

### Features
- "Select all" and "Select none" stand above the lists with many tick boxes. "Corrections" (Admin → Tools) has them for each list and for all lists at once: "Select all" takes the doubtful ones too, and "Tick the certain ones" goes back to what the app proposes. The other lists are "Duplicate tags", "Tidy tags", magazines to join, the fields and files of an AI suggestion, YouTube videos of a course, the comics of a new reading plan and the libraries of an account.

### Fixes
- Dependency updates: py7zr 1.1.5, which fixes three security advisories (7z archives made on purpose to keep the processor busy or to get around the size limit of a check), httpx2 2.18.2; frontend: Vite 8.4.6, lucide-react 1.96; image: current Python base image.

## 1.17 (2026-12-25)

### Features
- Corrections of stored values: when a new version reads a title, a number, a year, a person or a language better, items added before keep the old value. After this update Admin → Tools → "Corrections" lists what the better rules would change, the old and the new value side by side, with the reason. Nothing is written before you accept it, no file is touched, what you set yourself is never ticked for you, and every correction can be undone.
- What "Corrections" looks through: authors, titles, cycles and ISBNs of books, one book kept as two or two kept as one, numbers of comics, manga and magazines, publishers, languages, broken letters in audiobooks, titles and authors of video courses, tags lost in old merges, and notes that an earlier version put on the wrong item. Doubtful ones are listed but not ticked. With "Leave it" a value stays, and nothing is offered for it again until the app would propose something else.
- Reading on two devices: a comic, book, audiobook, article or video left open on one device no longer takes back what you read, heard or watched on another. The page tells you, for example "You read on to page 501 on another device", and you choose "Go there" or "Stay here".
- Every search box works the same way now: the library pages, the search at the top of the window, the dialogs that pick an item or a series, the catalog of the reading apps (OPDS) and AI clients (MCP). Words may stand in any order and in any field, so "gaiman sandman", "dune 5" or "batman 2016" find what you mean; a number is the item's number, its year or the year its series began. When nothing matches exactly, the page shows names that differ by a typing slip.
- Lists by name put Polish letters in their place: "Łowca" stands after "Lord", not after "Zebra". Quotes and other signs at the beginning of a name are skipped, and "Tom 2" stands before "Tom 10". Technical settings → Other → "Ignore “The”, “A” and “An” when sorting" puts "The Boys" under B; it is off until you turn it on.
- The tag and language filters work in the Series and Titles layouts too, and the numbers on the cards follow them. "Mark as read" on ticked series then takes only the comics that the filters show.
- Books filed by a library manager such as Calibre: the `metadata.opf` file beside a book now gives its title, authors, cycle and volume, ISBN, publisher and language, which helps most with PDF and MOBI files. It is read together with a new or changed book, and what you set yourself still comes first. "Tidy up folders" and the Dump take this file and `cover.jpg` along when nothing else is left in the folder.
- Books: when a file name does not say which part is the title and which the author, the app takes its best guess and marks it "(a guess)" in the book's editor. A catalogue, the AI or better data in the file may correct a guess, but never something you typed or confirmed.
- Dump: a new book joins the cycle it belongs to when its title or file name says one your library has, with the volume when the name tells it ("Winter Saga III. Title", "Title (Winter Saga)"). The author must fit.
- Books in MOBI and AZW3 get the ISBN of their copyright page and their language from their own text, as EPUB files do. When no online catalogue knows the ISBN of an item, up to two others printed in the same file are asked, the print edition's first. Admin → Gaps after updates → "ISBN: read from files" offers the books this may help.
- Genres of books: an automatic genre takes the spelling your library uses already, and one you type stays as you typed it. "Tidy tags" joins genres that differ only in case, and two names of one genre ("History", "Historia") are offered as a merge for you to confirm.
- Audiobooks: a single file without chapters of its own takes them from a `.cue` sheet next to it, and M4B files that are the parts of one book become one audiobook with all their chapters. The audiobook's page says which track numbers have no file, for example after a copy that lost some. A linked book gives its cover to an audiobook without one, when "Find covers of audiobooks online" is on.
- Video courses: lesson titles are shown without the clutter of downloaded files (the resolution, a YouTube id, the name of a site or of the course on every lesson), and an administrator can rename a lesson with the pencil next to its title; the file keeps its name. Subtitles are also found in a "Subs" folder, in a folder named after a language, and with the language written in other ways ("Lesson_en.srt").
- Magazines: the names of issues are read in twelve languages and in many more forms, such as months and seasons in words ("Juillet-Août 2024"), volumes with numbers ("Vol. 12 No. 3"), weeks and double issues, and so are the folders of your own collection. A magazine that starts again at number 1 every year or volume is ordered year by year, and so are its next issue, its missing issues and the issue map.
- Dump: a file whose name only looks like a magazine issue stays where its card says and gets a "Magazine?" chip. By itself it goes to Magazines only with a title from the list of known magazines, a title your Magazines library has, or an ISSN. What reads like a special issue of a magazine nobody knows is offered as one on its card.
- Manga: one file with several chapters or volumes ("Example c001-010", "Example v01-03") is shown with its range, "Ch. 1–10", and counts for every number in it, so missing chapters, coverage and the check for new volumes know what it holds. It is never taken for a copy of its first chapter. You can type a range into the number field too ("1-10").
- Manga: file names are read in many more languages and forms: the words for volume and chapter in French, Spanish, Italian, Portuguese, German, Polish, Czech, Russian, Japanese, Chinese, Korean and others ("Tome 5", "Kapitel 12", "第05巻"), webtoon seasons ("S2 Ep. 14") and "3-in-1".
- Webtoons in a manga library read left to right when the file says so or most of its pages are tall strips, and a file that says it is no manga keeps the western direction. A direction you set stays.
- Dump: manga is recognised better. A volume with black and white pages is proposed for Manga when your library knows the release tag at the end of its name from manga. A note in the file, "(Manga)" in the name, a Japanese or Korean name and publishers known for manga only count too, also when the publisher is found later.
- Search inside books finds Japanese and Chinese words anywhere in a sentence, also in books that were searchable before. A word that a PDF breaks at the end of a line is found whole, in books added or changed from now on.
- Duplicates also shows the same comic filed under two series. Nothing is ticked there and "Keep the best, trash the rest" leaves such copies alone, because often the two series should be joined instead.
- Setup wizard: when you choose an AI, it asks whether the AI fills in what is missing in new comics, manga and books by itself, and says that every new file is a request, which a paid service charges for. Existing installations keep their setting (Admin → Metadata and AI → "Automatic filling of new items"). For the app's own certificate the wizard says that the container must publish port 8443 and shows the lines for it.

### Fixes
- A library whose disk is not connected is left alone: nothing is written into the empty folder in its place, none of its files is marked missing, and what could not be read is read later. The Dump card, the job and Admin → Diagnostics say what is wrong, and when the disk is back the library is scanned again by itself. If you emptied the folder yourself, confirm it in Admin → Libraries.
- Moving files: a file that is still being written to is no longer cut short; the move stops and asks you to try again. A network share that refuses a file's date or permissions no longer makes a move fail. On disks that ignore upper and lower case (exFAT, macOS, Windows, many shares) "Tidy up folders" no longer adds "(2)" to files, and a note in a series folder is no longer lost when only the spelling of the folder changes.
- A restart, an update or a crash in the middle of work no longer leaves it half done. The next start repairs an accept from the Dump (with what you had typed on the card), a replaced file and a merge of audiobooks, and jobs such as "Tidy tags", the conversion to CBZ and unpacking ZIPs go on where they were. A comic or book that was on its way into the trash or back is where it was before; it could disappear from both places, or come back without your reading place.
- Your notes, variant covers and subtitles stay with the item they belong to. Before, after a library was removed and added again or an item was deleted, they could show up on another comic, book or series. "My notes" keeps the notes of a deleted item and says what they were for, and a comic deleted for good leaves the reading plans.
- Books: when another file becomes the main one (a better format arrives, an EPUB copy is made, a format goes to the trash), the book keeps its shelves, its place in the queue and among the favourites, its status, highlights, links and your corrections. Marks that an older version left on another file of the book are put back once; corrections found there wait in "Corrections". A book restored from the trash gets all this back too, and its formats become one book again.
- Trash: audiobooks, courses, podcasts, articles and saved videos can be restored after their library was removed from the app and added again, and a restored lesson goes back to where its course is now. When the folder of the trash is not available, the files in it are no longer forgotten: emptying waits and says why.
- What you type and save while the AI or ComicVine is still answering stays. Before, a late answer could replace the title, the description, the match you chose or your note about an author. A series description you cleared stays empty until you ask for a new one.
- Editing an audiobook, a podcast, a video course or a series saves only the fields you changed, so automatic sources go on filling the others. "Edit coverage" saves only the lists you wrote in, several tags added or removed in a row are all kept, and a tag given to a series reaches its specials too. A mistyped year, month or number of volumes is refused with a message; it used to be saved as empty.
- The admin panel open in two windows no longer loses settings: an old window cannot remove an AI provider, its key or another entry added in the newer one. After a library was moved to another folder, saving its name no longer sends it back to the old one.
- Actions on many files take only what you see. "Select all" on a series page with a language chosen no longer ticks the hidden comics, which could go to the trash with the others, and "Tidy up folders" moves only the files it shows. "Forget missing files" and the questions before an account or a library is removed name everything that goes and what stays.
- Comics, books, articles, audiobooks, podcasts and videos open where you stopped, also when you come back within a few minutes, read a downloaded copy without a connection or close the page before it has loaded. Before, they could open at an older place and save it over the right one. A book last read on an e-reader opens at that place at once.
- A finished item opens at its beginning. When you read on in it, it opens where you stopped the next time and stays marked as read. "Mark as unread" also works for a book that was finished in another format.
- Imported highlights no longer go to another author's book of the same title or to another volume of the series. A file imported on a book's own page goes to that book, and highlights that an earlier import put in the wrong place move there too. The same short text highlighted in two places is kept in both.
- Deleting a highlight asks first.
- Merged series: a new issue of the series you merged goes to the series you merged it into, instead of starting the old one again. Undoing the merge ends this and gives those files back. The undo also brings back the cover, the group in the Titles layout and the place among the favourites and in the queue, and a merged or renamed series keeps its start year.
- Books you finished still count for the year's goal, pages and days in a row after you delete them or empty the trash. The app keeps only the sums of each day, no titles.
- Audiobooks, video courses and podcasts keep your place, progress and notes when a folder cannot be read for a moment or when they are moved or renamed outside the app. A video course you accepted, edited or watched stays one course at every scan. Courses that a scan took apart earlier are put together again at the next one, when nothing on the parts was changed since.
- Articles and saved videos whose folder was deleted on the disk leave the lists after a scan, and come back with what you have read when the folder returns. "Delete" works for them too.
- Saved articles: a page sent with the "Save to RealLibrary" button is kept when saving it fails, so "Retry" saves the page you saw and not the site's sign-in page. The browser window says "Saved" only once the page is saved. A note with its pictures in an "images" folder keeps them.
- Backups hold the notes and AI subtitles that the app keeps in its data folder for libraries left in place, and Admin → System → Backups says which folders to copy yourself. A backup made by a newer version is refused with a clear message, and a restore that failed says why.
- Books: "Title - Author" and "Author - Title" are told apart much more often, also with initials, several authors and names in capitals. "Smith John" becomes "John Smith" where it is clear which is the given name, two people written as one are separated, and "Unknown author" or the name of a converter is no longer an author. Titles such as "Untitled" or "chapter1.indd" no longer replace the name of the file.
- Books: the EPUB, the MOBI and the PDF of one book find each other much more often, although they usually have different ISBNs and often different years. Another volume is no longer taken for a better version or a duplicate of the one you have, even when both carry the ISBN of the whole set.
- Cycles of books: "Cycle 02 - Title", "Title (Cycle, Book 2)" and more forms are read, while "Windows 10 - Guide" and "World War II" are no cycles. A publisher's line such as "Modern Classics" no longer becomes a book's series only because a catalogue names it. A single book with a high number no longer gives hundreds of missing volumes.
- Titles in Japanese, Chinese, Korean or Cyrillic, and titles with letters such as "ł", "ø" or "ß", no longer land in one series with unrelated ones. "C", "C++" and "C#" are three different names, and two books of one title by two authors are two series. Series that turn out to have the same title are not merged for you; "Tidy series names" offers it.
- ISBN: the number of an advertised book is no longer taken for the item's own, and a damaged one is no longer stored as another number. A catalogue's record of another book no longer fills in the year, page count or description; the item's page names the book that was left out. When the first catalogue names a shop as the publisher, the next one is asked. When the ISBN changes, what the old one had filled in is cleared, never your own edits.
- Languages: a word of the title no longer decides ("Learn Japanese" says what a book is about), and neither does an English publisher or ISBN, which translations often keep. The pages are read first, also in PDF books. Polish text without Polish letters is no longer taken for English, and Chinese is no longer shown as Japanese.
- Publishers: a new file in the Dump takes the publisher of the run it joins, in its own language, and no longer the most common publisher of that title. "Company - Imprint" and "Company (Imprint)" are one publisher, and "(Image)" or "[Viz]" in a file name is read as the publisher. Shops, copyright notices and login names are no publishers.
- Merging publishers: a publisher you set while the merge runs stays, and items whose disk is not connected at that moment get the new name too. "Undo" in Admin → Tools → "Book names" brings the book's old series back whole, with its year, publisher, notes and place in the queue and among the favourites.
- Authors: one person under several spellings is one author ("JRR Tolkien" and "J.R.R. Tolkien", "Jean-Claude" and "Jean Claude"). A name with an initial joins another author by itself only when the family name is the same; otherwise the pair waits in "Authors to merge". The search for people finds names without diacritics ("zolc" finds "Żółć"), and undoing a merge of authors gives all their books back.
- Tags: merging duplicate tags stays inside one kind, so a universe no longer becomes a character of the same name, and groups you rejected are not offered again. A universe named with a plain word ("The Darkness") is no longer suggested only because the word stands in a title. "Tidy tags" is many times faster and finishes in one run.
- Audiobooks added from now on: discs named after the book ("Title CD1", "Disc 1 of 2") are one audiobook, an author's folder of whole books is several, tracks play in the right order more often, and "Unknown Artist" or a web address no longer becomes the author or title. Broken letters in tags are put right, and the front cover is chosen before the back or the disc label. Audiobooks you already have are never joined or taken apart.
- Podcasts: dates and episode numbers are read in more forms and languages ("Season 2 Episode 5"), and "10 Tips ..." is no episode number. One trailer without a date no longer changes the order of all episodes.
- Video courses: lessons and chapters are in the right order more often ("Part 2" before "Part 10", V before IX). A platform such as Udemy is the author and never the title. Clips in "Exercise Files" and "Sample" folders are attachments, not lessons, and videos with a wrong extension no longer show a length of 0:00.
- Magazines: numbered comics and books ("Name #56", "Room No. 13 - A Novel") are no longer taken for magazines, and the day a PDF was made is no longer the year of an issue. Dated weeklies, double issues and the same number of two years are no longer shown as worse copies of each other. A file in the Dump with a number but no year is no longer filed with the oldest issue of that number.
- Saved articles: headings, tables, lists, code and footnotes stay in the text, while cookie banners, share buttons and lists of other articles are left out. Pictures keep their good quality, and the author and the date are found on more pages. A page without any readable text is refused instead of saved empty, and pages that begin with an XML declaration can be saved.
- Manga: chapters inside your volumes are no longer shown as missing, and a high chapter number no longer hides new volumes. A long chapter stays a chapter, "3-in-1" and thick deluxe editions stand next to the normal volumes, and renaming files writes "Ch. 097" instead of "Vol. 97". A manga stays one series when a chapter or a new printing carries a much later year.
- ComicVine: automatic matches of single issues follow the year, so issue 1 of 2016 no longer gets the data of issue 1 of an older series with the same name. When two series fit equally well, the comic waits for your choice. The match dialog lists all issues of very long series, and only those of the volume you have open.
- Comic series: a series of which ComicVine recognised only some issues is in the right order again, and "Next" opens the next number. Annuals and issues of other series in a book's list no longer count as issues of this one, and one misread number no longer shows thousands of missing issues. On the coverage map a gap of more than 100 issues is one cell.
- Dump: a series of the same name in another library no longer takes a file over when ComicVine or the AI says it is something else, a scanned book with recognised text is proposed as a book, and a wrong "manga" is taken back together with its reading direction. "AI checks what a Dump file is", when unsure, now asks only about doubtful files, once per series, and no longer about every novel.
- Dump: what you type on a card counts. "Undo" of an AI answer or of a split no longer erases it, a run you picked earlier no longer overrules it, the AI button leaves a typed series, publisher or number alone, and an accept files exactly what the card showed. Only a ComicVine match you choose afterwards replaces typed values, so the card and the comic say the same.
- Dump: accepting a new monthly series that crosses a year (#1 of 2012, #2 to #7 of 2013) moves all of its files; before, only the first one went in. A file that could not be moved keeps the reason on its card, and a library that is switched off or keeps its files in place takes no files any more.
- Dump: comics in a top folder called "My notes", "Moje" or "Variant covers" get cards; they were passed by in silence. The page also says how many audio and video files lie outside Dump/Audiobooks and Dump/Videos, where they get no card.
- Duplicates: the EPUB and the MOBI of one book, variant covers, a short preview and two editions with ISBNs of their own are no longer copies, so they are not offered to the trash, and waiting groups of this kind close by themselves. "Best version": one or two extra pages no longer beat a scan of higher resolution. When a ticked file could not go to the trash, the message says why and the group stays on the list.
- Search boxes no longer lose letters or spaces while you type, and no longer pull you back to the library you have just left. A short word no longer brings longer unrelated names, and "enders game" finds "Ender's Game".
- Reader: one damaged page no longer makes a comic unreadable; "This page is damaged" stands in its place and you read on. The vertical mode opens at the saved page and counts only the pages you scrolled to, and going back in "Double page" no longer passes over a page. After "Replace file" the new file is shown at once.
- E-books: entries of the contents that did nothing when tapped lead to their chapters, books read from right to left turn their pages the right way, and another text size keeps your place. A book with a damaged cover picture or small mistakes in its file is read like any other; for books listed as unreadable use "Try again". "Make an EPUB copy" no longer fails on mathematical letters or emoji.
- Downloaded comics, books and audiobooks open after a few seconds when the network is there but the server does not answer, and what you read meanwhile is sent later. A download cut off by closing the tab gives its space in the browser back.
- E-readers go on syncing a book whose file was edited or replaced after it was copied to the device, a book finished there in another format counts as read, and a PDF from KOReader opens at the same page, not one further. The first sync of a new device no longer reads every e-book of the library. The size limit of "Send to Kindle" counts the e-mail, which is about a third bigger than the file.
- When ComicVine does not answer, the search for missing writers and descriptions stops and goes on by itself later, instead of listing every comic as failed. One comic or book that ComicVine, a book catalogue or the AI never answers for no longer keeps the others waiting, and merging or deleting a manga series no longer ends a running check for new volumes.
- Automatic AI tasks no longer ask about the same items again and again, which cost money on a paid provider: after two unusable answers they leave an item alone for a month, or until its data or your AI settings change. When you click, the AI is always asked. A provider, a key or a switch that you turn off counts at once, also for a task that is already running.
- AI: an unusual answer costs one question and no longer ends the whole task, and "Found with a web search" appears only when the provider really searched the web. Local models that write down their thoughts (`<think>`) before the answer work, two questions at the same moment no longer sign you out of ChatGPT, and an empty daily limit no longer switches the work off.
- Big libraries are faster: searching, also while you type and for an author or an artist, the pages of libraries with thousands of series, a series page while a scan or ComicVine is working, the Dump with many waiting files, Admin → Tools, story arcs, the reading queue and statistics, the catalogue for reading apps, removing a library, and the page slider of a scanned PDF. Turning a page, saving a note and editing an item answer sooner. A new file in a large library of audiobooks, courses or podcasts is noticed much sooner.
- In a big library Home opens at once for every user until something changes. For a user who sees only some libraries every page and every reading app is much faster: lists of authors, publishers, tags and characters could take a minute.
- A server with a big library does much less work while nobody uses it, needs far less memory for Home, the reading plans and the export of books, and is ready sooner after a restart. The first start after this update takes as long as before, because it prepares the database for that.
- Scans, the search for duplicates, tag suggestions and ComicVine matching need far less memory in a large library, and many slow downloads at the same time no longer stop the app. A name that repeats "Vol 1" many times no longer keeps the server busy for minutes. One library or folder that cannot be read no longer ends the scan of the others. If a scan still ends the server twice at the same file, it is not started a third time: Admin → Diagnostics names the file.
- Jobs: a scan or a task of yours no longer waits until long background work is completely done. "Retry failed" does the failed items of every kind of job; for some it answered "0 of 0". Open pages show at once what a finished job changed, the folded panel on a phone says when a job failed, and users who are not administrators see why their own job failed.
- Admin → Gaps after updates: a value you unticked stays unticked and a text you wrote stays until it is saved, also after an error, and a row that was refused says why. In Tools "Show older" lists the older corrections, accepted series groups and tag merges, so each of them can still be undone.
- A page that could not be loaded says so and offers "Try again", instead of a loading sign without end or "nothing found". When the server answers with an error at the start, the app says so and opens by itself once it works again. An unknown address in the admin panel opens its overview, and the folder of a library can be read whole in Admin → Libraries.
- Privacy: when another person signs in in the same browser tab, nothing of the account before is shown. API keys and passwords are masked in the log also inside the details of an error.
- Installation and updates: an empty or wrong `RC_…` variable no longer keeps the app from starting; the default is used and the log names the variable. An update whose first start fails, for example on a full disk, is finished properly by the next one. The daily check for a new version tries at another hour when GitHub gave no answer.
- Messages and hints name the places of the admin panel as they are called today. In Polish, many messages of the server and the names of background tasks no longer appear in English, and one thing has one name everywhere.

## 1.16 (2026-12-24)

### Fixes
- Security: home-network passwords (My account → Reading apps) are checked more strictly. If your app can be reached from the internet, remove the ones made so far and add new ones.
- Signing in is steadier when many wrong passwords arrive at once: they are checked two at a time and all of them count for the pause after too many attempts, for reading apps too.
- Users without administrator rights no longer see names from switched-off libraries and from the Dump (series, publishers, authors, universes, story arcs) in lists and suggestions, and such items no longer show in reading plans, in the catalog of the reading apps or as the item read now.
- When a password is changed, the app says how many keys of reading apps and AI clients keep working, and "Remove them too" removes them. This is in My account and in Admin → Users → "Set password".
- A password has at most 256 characters, as many as the sign-in form takes. A longer one could be set before, and then nobody could sign in with it.
- User names: "Żaneta" and "żaneta" are the same name now, as "Anna" and "anna" always were, in reading apps too. A name made of spaces is refused.
- Importing highlights: a very large file no longer holds up the app, and a damaged one gets a message instead of an error. A note from a Kindle is joined to the right highlight when several notes stand together.
- Saved articles: a page with very long or damaged code no longer holds up the app, and a site that answers extremely slowly is given up when its time is over.
- Saved articles: at most 20 of one user's pages wait to be saved, and none is taken when the data disk has less than 1 GB free. At most 20 of one user's books wait to be sent to a Kindle.
- KOReader sync: a device that asks about a book your library does not have no longer makes other saving wait.
- When a file cannot be read, the reader shows the reason without the server's folders. The full message is in the log.
- A damaged comic no longer keeps the reader at "Preparing for reading" and the server busy with the same file again and again: the reason is shown at once.

## 1.15 (2026-12-24)

### Fixes
- Lists of collected issues: a page with the publisher's catalogue ("Example Hero Vols. 1-19") is no longer taken for the list of the book, and the credits of single issues no longer outweigh the list of the whole book. Version 1.14 could show such a page instead of the right list. Admin → Gaps after updates offers "Collected issues: read again": the texts are kept, so this takes minutes.
- More lists are read right: "Originally published by … as", an opening word the page reader damaged ("G@ollecting"), and a first number torn apart ("#1 46-153" is #146-153).

## 1.14 (2026-12-24)

### Fixes
- Lists of collected issues name the right titles more often. Titles printed one after another without a comma keep their own issues, a title cut at the end of a line or misspelt takes the spelling of the book's own name, and words around a title ("award-winning", "story from") are no longer part of it.
- More lists are complete: issues printed without "#", numbers in words ("issues one through four"), bonus issues named after the authors, and lists that give only the numbers of the book's own series. A page that advertises other books is no longer taken for the list of this one.
- "Collected issues: read again" could drop the last titles of a very long list, because only the beginning of the list had been kept. Such books are read once more from their file. Admin → Gaps after updates offers the task again: it corrects the lists from the texts already kept, and only a few books need their file.

## 1.13 (2026-12-23)

### Fixes
- "Collected issues: read again" no longer holds other background work, such as the scan of the library, until it is done. It steps aside after every book, and the lists that need no file are corrected first, within minutes.
- Text recognition loads the server much less: it uses one processor thread at a low priority instead of four that wait for each other. An English book is read with English alone, which is faster and finds as many lists.

## 1.12 (2026-12-23)

### Features
- A single issue goes to the series that holds its neighbours. With #20 and #22 of the same years in one series, #21 joins it without a question, also when several series share the title.
- Lists of collected issues are read much better: damaged titles and numbers, lists without the word "collecting", titles with "and" inside, years beside the titles. The best list in the book is taken, not the first page that looks like one.
- When no page gives a list, up to three pages of print, the back cover first, are read once more in enlarged parts. This finds small print and light text on dark covers.
- The text of the pages searched for collected issues is kept in the database, so a better reader never has to open the files again. Admin → Gaps after updates offers "Collected issues: read again" once: it corrects the lists found earlier, mostly without the files, and looks once more at the books without a list.
- A book named after its story also gets a proposed run when its list names a title your library does not know yet. A damaged title takes the spelling of the book's own name, and issues of other titles in the AI's lists are kept instead of dropped.
- Books put together from single issues tell what they hold by the names of their pages ("Example Hero 012-003.jpg"). The list is read from those names when no page has a printed one, without opening a page.
- Fan-made collections are recognised by their name ("Fan-Made", "Unofficial Collection") and get a "Fan-made" badge. They stay in the run they reprint, but they are never offered as a duplicate or a better version of a published book, their year is not taken for a year of print, their volume number starts no series of its own, no ISBN is read from their pages and ComicVine is asked about them only when you ask.

### Fixes
- Dependency update: lxml-html-clean 0.4.9, which fixes two security advisories (a way past the HTML cleaning, and very slow cleaning of crafted text).

## 1.11 (2026-12-23)

### Features
- The Dump recognises magazines better: country editions ("Title UK 187"), month names, seasons, editions and names left by download sites. An ISSN, a magazine site or a periodical's publisher counts as a sign too.
- A list of known magazine titles decides without the AI. Titles that also publish bookazines, such as Retro Gamer, are always magazines, whatever the rest of the name says. Add your own titles in Files and disks → Own words for file names and tags; magazines already in your library are known without it.
- Special issues and bookazines have their own section on a magazine's page, named by topic, and the page and the card count them apart from the numbered issues. Issues show the cover month in words, and "01" and "1" are the same issue.
- The Dump card of a magazine says "Issue 187 · 2018" or "Special" with its topic, and one click switches between the two.
- Specials and issues that were filed as magazines of their own ("Example Weekly The Book of Bikes" beside "Example Weekly") are listed on the magazine library's page with what each file becomes. You join the ones you tick, every join can be undone for 30 days, and "Keep separate" stops the question.
- The Dump recognises books in PDF better: textbooks and cookbooks with pictures on every page, thin text, scanned books with white pages, and files named the way book shops and book archives name them. A scanned comic with recognised lettering stays a comic.
- A volume with grey pages and the length of a manga gets a "grey pages, manga?" note on its Dump card, with a button that sends it to Manga. It is only a suggestion, because black and white comics look the same; with a second sign of a manga the Dump proposes Manga by itself.

### Fixes
- Magazines in the Dump are no longer searched for collected issues, runs or ComicVine data like a comic book. Files that failed such a search are corrected once after the update.
- The name of a download site is no longer proposed as the title or the series of a file.
- A supplement to something else ("supplement to a course no. 1") is no longer taken for a magazine.
- "Series and their runs": one writer's run over several volumes no longer takes a book whose own list of collected issues names another run, and no longer leaves volumes of the writer's line behind. When the run's first series holds files of another run, the group is a "check first".
- "Series and their runs": an omnibus that collects two volumes of a title is never a certain proposal.
- The notice about a new version works: the daily check found no answer on GitHub before.
- A thick paperback of a line such as Epic Collection is no longer proposed as an omnibus because of its page count.
- One thick book in a series no longer turns every thinner volume added later into an omnibus. A format you pick for a title yourself still applies to its volumes.
- "Art of" in a comic's or a book's title no longer makes it an artbook when the name has an issue number or the PDF is full of text.
- Debug files of programs (.pdb) in the Dump are no longer taken for Palm e-books.

## 1.10 (2026-12-23)

### Features
- Comic libraries open with a new Titles layout: one card per character or title, with its runs, collection lines and single books inside. Series and files stay as they are. The Series layout is one click away, and the library remembers the last choice.
- The series editor can set the character or title a series is shown under.
- A collected edition named after its story goes to the run it reprints: "Example Hero: The Long Night" with Example Hero (1974) #12-17 inside joins Example Hero (1974) and keeps its own name as its line. The Dump proposes this when the list of collected issues is clear, and offers it with one click when it is not.
- "Series and their runs" uses the same lists for books already in the library. When a book's list contradicts a series you set by hand, the change is offered separately and is never part of "Accept all certain groups".
- Settings are easier: one page per topic (Libraries, Files and disks, Metadata and AI, Look and reading, System, Users) with an overview of what works now. Pairs of switches that belong together are one choice, and each setting is explained in a sentence or two with the rest under "more".
- About thirty settings that almost nobody changes moved to a page of their own, Technical settings. What you set earlier keeps working; the page marks what was changed and can put the default back. Old links lead to the new places.

### Fixes
- An AI run split of single issues files each run into one series. Before, every issue could get a series of its own.
- Admin → Tools → "Series and their runs" finds runs stored as several series with the same title and start year and proposes to merge them. Each merge can be taken back.
- "Series and their runs" no longer mixes two runs that started a year apart when ComicVine or several books know both.
- A title written two ways ("Example & Other", "Example and the Other") is one series: a new file joins the series the library has, and "Series and their runs" proposes to merge the ones already there.
- One special of a title no longer turns the numbered issues added after it into one-shots. Issues stored that way are corrected once after the update.
- A #0 or #-1 issue published in the middle of a run no longer sets the run's start year.
- Reading progress made offline on several devices: the later reading wins, whichever device is back online first, and it counts for the day it was read.
- E-readers (KOSync) are no longer sent back to an old place after reading on in the browser.
- CrossPoint: a place read earlier and synced later no longer replaces newer reading in the app.
- OPDS: downloading a file that is missing from disk says so instead of a server error.
- The reading position is kept and sent later also when the server is restarting, under maintenance or has signed you out; on a shared browser each user's unsent progress is their own.
- Search inside books: a reader with selected libraries no longer misses matches because of books in other libraries.
- Saved articles: a page or picture packed to unpack to a huge size can no longer exhaust the server's memory.
- CBR and CB7: an archive too large to unpack, or larger than the free space, is refused before it fills the cache disk.
- Backups: when the temporary disk has no room to verify a new backup, it is kept and shown as not verified instead of being discarded.
- A file dropped into the Articles inbox is never lost when saving it as an article fails: it goes back to the inbox (under a free name when its name was taken), also after a crash.
- An audiobook, video course, podcast, article or saved video whose move was interrupted is put together again also when its library was not mounted at the start; a move that cannot be finished is listed in Diagnostics.
- Moving a comic to Books: a problem in a later step no longer leaves the file in one folder and the library pointing at another.
- A folder that cannot be read during a scan no longer marks its files as missing or undoes attachments linked by hand; the scan reports an error.
- Merging publishers goes on past a file that cannot be moved: it stays in its folder and is counted as failed; "Tidy up folders" can move it later.
- Replacing a comic with a Dump file never runs while another job is moving files or the library is being moved: it asks to try again later.
- Replacing a comic with a Dump file no longer blocks other changes during a long copy.
- Writing ComicInfo.xml keeps the file's permissions, group and owner where the disk allows it.
- On a phone, Admin → Libraries no longer scrolls sideways and the list of backups is readable.
- Dependency updates (minor and patch versions): FastAPI 0.168.4, Starlette 1.11, anthropic 2.25, pypdfium2 5.16; frontend: TypeScript 7.1, React Query 5.108.9, React Router 8.5.5, Vite 8.4.5, lucide-react 1.95, Tiptap 3.35.3; image: current Debian base images with their security updates, Deno 2.9.10.

## 1.9 (2026-12-18)

### Features
- Admin → Diagnostics can pause new requests and background jobs before a restart and shows which operations are still running.
- Admin → Users can give a reader access to selected libraries. Existing accounts keep their access until edited.
- Backups are checked by restoring the database in a temporary directory. Admin → Backups can also check an older archive.
- Bulk edit, trash and return to Dump show the affected files and sizes before confirmation.
- Diagnostics shows measured bytes read and written by source alongside the operation counts.

### Fixes
- Failed setup leaves pre-existing folders and symbolic links alone. A restart respects the first scan scheduled for tonight.
- Book file names have room to wrap on tablets, with actions underneath in narrow columns.
- The Compose examples allow 30 seconds for a graceful shutdown.
- Dependencies updated: anthropic 2.22.0, FastAPI 0.168.2, uvicorn 0.58.0, jiter 0.21.0, lxml-html-clean 0.4.8, markdown-it-py 4.4.0, PyYAML 6.0.5, urllib3 2.8.1, OpenTelemetry API 1.46.2; in the web app Vite 8.4.4, React Router 8.5.5, TanStack Query 5.108.8 and lucide-react 1.94.0.
- Undoing a file move after a failed database write no longer takes back a different file that the file system placed at the same spot meanwhile.
- When a library folder exists under more than one accepted name (for example both "Books" and "ebooks"), the default name is always the one used; before, the choice depended on the order the file system listed the folders in.

## 1.8 (2026-12-14)

### Features
- Home: the newest works ("Newest", the most recently added) are now right under "Reading now" instead of near the bottom of the page.
- Search finds titles typed in another grammatical form: a word matches when only its ending differs ("wyprawy" and "wyprawa", "różane" and "różanych"), case and diacritics ignored, and a series is found through the title of any of its books. The search by a part of the text works as before.

### Fixes
- Change cover on an EPUB book shows the pictures inside the file (the declared cover first, then the illustrations) instead of page thumbnails that never loaded, since an EPUB has no page images; the chosen picture stays the cover after a rescan and a cover rebuild. An e-book without pictures (MOBI, FB2) says so.
- Dependency updates (minor and patch versions): FastAPI 0.168, SQLAlchemy 2.1.10, uvicorn 0.56, pydantic 2.14.4, anthropic 2.20, cryptography 51.0.1, yt-dlp 2026.12.12 and others; frontend: React Query 5.108.7, React Router 8.5.4, Vite 8.4.2, lucide-react 1.91, Tiptap 3.35.2; image: current Debian base images with their security updates, ffmpeg 7.1.6, Deno 2.9.9, kepubify 5.1.0 (faster "Download for Kobo" conversion with many fixes; a book sent again may get slightly different reading positions on the Kobo).

## 1.7 (2026-12-08)

### Features
- AI clients (MCP), off by default: an administrator switches on Admin → Settings → AI - details → "AI clients (MCP)" and each user makes a key in Account → AI clients (MCP); an AI app you run yourself (Claude Code, Codex CLI, LM Studio) then connects to `/mcp` on the app's port with the key in the `Authorization: Bearer` header. It searches the library, reads items and series (with the missing numbers), what you read, your lists and tags, and for administrators what waits in the Dump; it never wakes a library disk to answer. With a key made with "allow changes" it also edits an item's metadata and tags (administrators), reading state, the read-later queue, favourites and shelves, as the app's own editors do: it never moves, renames or deletes a file, never accepts from the Dump, leaves fields you set by hand alone, and every change is logged with its old value (Admin → Diagnostics → Logs → "AI changes"). Open pages refresh by themselves after such a change. The switch and "allow changes" warn that the AI reads text from your items and articles, which can contain instructions meant for it. See `docs/mcp.md`.
- Annual is a comic format of its own (next to Issue, One-shot, TPB, ...), not a special: a file whose name says "Annual" ("Example Hero Annual 001", "Example Hero Annual 1995") is read as one, as is ComicInfo `<Format>Annual` and a ComicVine volume named "... Annual"; a collection of annuals ("Example Hero Annuals v01") stays a TPB and a word in brackets counts for nothing. Annuals have their own section on the series page, a format chip and filter, and their own numbering: an Annual #2 fills no gap of issue #2 and is not counted in the missing numbers, the coverage or "next" of the regular issues; a series of annuals ("Example Hero Annual") does show its own missing numbers (never for annuals numbered by year). A file dropped onto a series with "Annual" in its name is offered as an annual, no longer as a special. Comics stored before as issues or one-shots with "Annual" in the file name become annuals at start (sidecars rewritten, no file moved, a format you set yourself stays), listed in Admin → Libraries → Naming with an Undo.
- Dump, "Uncertain which run this belongs to": each candidate series opens (the arrow next to it) to show its files with their format, number and year, so you can look before you pick. A collected edition whose earlier volumes of the same name and format already sit in exactly one of the candidate runs ("Example Hero Omnibus v01–v04" for "Example Hero Omnibus v07") now goes into that run by itself, with the reason "it already holds Omnibus v01–v04 of the same name" ("Choose again" still changes it); only when its number and year continue those volumes, never as a second book with a number they already have. When several runs hold such volumes the question stays and each of their chips says what it holds.

### Fixes
- Dependency updates: anthropic 2.16.0, cryptography 51.0.0, lucide-react 1.86.0, @vitejs/plugin-react 6.3.1, vite 8.4.1.

## 1.6 (2026-12-03)

### Features
- Creative runs: one writer's run that the publisher numbered as several volumes can be ONE series, e.g. "Example Hero by Ann Writer" holding the 2011 volume, the 2014 volume and every collected edition of them. Inside such a series every single issue is shown with its volume's year ("2011 #1", "2014 #1"), and the reading order, "next", quality versions and the issue coverage keep the numberings apart. Admin → Tools → "Series and their runs" proposes such series as "Creative run" groups: when the volumes' single issues share their main writer and the second volume starts its numbers again right after the first, or when one edition line of a creator ("Title by Writer") collects both volumes. A group is certain only when it is confirmed: by ComicVine (both volumes' issues are matched and their credits name the same writer; read from the database, no request) or by the AI; otherwise it is marked "check first" and nothing is joined unless you accept it. The Dump files an issue of a confirmed creative run into that series, under its volume. A creative-run group may include a volume's series you decided yourself (a start year you set, a pin): it says so ("includes your series ..."), is accepted only on its own, never with "Accept all certain groups", and its undo gives the series back with its locks. While a creative-run group is waiting, the plain groups do not offer its files a second time; skip it and they come back.
- "Ask the AI about creative runs" in "Series and their runs": one short question per pair of volumes nobody confirmed yet, asked only on that click through your own AI provider (a provider that may search the web checks when its first answer is not sure), counted in AI usage. Only a "yes" with high confidence confirms; every answer is remembered, so a pair is asked once, and a "no" takes the pair out of the proposals.
- Home's search results show comics and manga as series or as volumes: a Series / Volumes switch (with the number of each) and the format chips of the library page (Issues, One-shots, TPBs, Omnibuses, Story arcs, Manga volumes; several at once) narrow the hits, sorted by the chosen sort; "Show more" loads further volumes. The layout and the formats stay in the address, so Back and a shared link keep them, and the layout picked last comes back on the next search. "Open in <library>" (one button per comic or manga library holding hits) opens that library page with the same search text, layout, formats and sort, ready for "Save this view". Books, audiobooks, videos and the other kinds keep their sections as before.

### Fixes
- Runs that start a year apart are no longer treated as the same run. A collected edition whose list names one year is joined to a run a year off only when the file itself fits it (its writers, its dates, its line); otherwise the Dump asks, and the series report marks the group "check first" instead of "certain" (also a new series a year from another run of the title, and the volumes of one creator line that would go to different series: "this line splits across runs").

## 1.5 (2026-12-03)

### Features
- Long lists in the admin, tool and review panels are folded until you open them, with their count on the fold: every list of Admin → Tools (CBR, CB7 and CBT files, Tidy series names, Publisher names, Files missing from disk and the others), Tidy tags and the tag suggestions, Gaps after an update, the passing health checks, unreadable files, backups, the trash and orphaned notes. Lists of up to 10 rows stay open, and Select all, Rename all, Move all and the other buttons for the whole list work without opening it. A list you ask for with a button (Show, Show proposals) opens with that click. The Tags page shows the 40 most used tags and folds the rest; a filter shows every match.

### Fixes
- The experimental Watch later section is called YouTube: in the menu, its page, Admin → Settings, Admin → Libraries, the setup wizard, the bookmarklet's window and the jobs. A library still named "Watch later" is renamed to "YouTube" once at the first start (a name you chose is kept; the folder on disk is not renamed); a new one goes to the folder "YouTube".

## 1.4 (2026-12-03)

### Features
- EXPERIMENTAL: Watch later, an optional section for YouTube videos, off by default. The setup wizard asks about it with a warning (downloading from YouTube may be against YouTube's terms and, depending on the video and where you live, the law; you are responsible), and Admin → Libraries can add it later. An administrator saves one video at a time (its address on the Watch later page, or the "Save to RealLibrary" bookmarklet on a YouTube video, which now offers the download there); the server downloads it with yt-dlp up to the chosen quality (1080p by default, H.264 + AAC in MP4 where YouTube has it), with its subtitles in the video's own language (the author's, else YouTube's automatic captions) and its thumbnail, after checking a size cap and the free space. Playlists, channels and other sites are refused. The download is a job with its progress that can be stopped; a failed one can be retried.
- Watch later list in two styles, "Study" (the thumbnail on the left, the title, the address and the start of the description on the right) and "Video" (a grid of thumbnails, two columns on a phone); the default is chosen in the setup wizard and in Admin → Settings, and each person can switch on the page (remembered in the browser). Search, watched / not watched filter, newest first.
- A Watch later video plays in the app's video player with its subtitles; the place you stopped and "watched" are kept per person; notes, the video and subtitle files to download, delete through the trash. "Summarise with AI" summarises the whole transcript (long ones in parts) with a prompt shown first and editable (it can be saved as the default for the server), in the language you pick; the summary is kept with the video and can be downloaded as Markdown.
- New settings for Watch later (Admin → Settings → Watch later): downloads on or off, highest quality, size cap of one video, list style, default summary prompt; the yt-dlp version is shown, and an administrator may upload a cookies file of their own YouTube session (only its YouTube and Google lines are kept, never shown again).
- The image includes deno, the JavaScript runtime yt-dlp needs for YouTube (pinned with a checksum per architecture).
- A series is a run: the issues published under one title from one start year, and every collected edition that reprints them, whatever the edition's line is called (a TPB, an omnibus, a second edition, "Title by Writer", a Masterworks volume). The Dump now decides the run of each comic from evidence: the run year its collected list names, a shared ComicVine volume, the issue numbers and dates, the creators of the files already in the run and the volumes of its own line. The card shows the decided run with the reasons, also for collected editions, and a run the library has no series of yet is started ("New series: Title (1964)"). An edition filed into its run keeps its own line name, shown on its card and page. Epic Collection lines stay series of their own.
- When the evidence does not name one run, the Dump no longer guesses: the card says "Uncertain which run this belongs to" and lists the candidates, most likely first; pick one, or type a start year for another run. An accept leaves such files out and tells you how many wait. A collected list that has not been read yet is a reason to wait when several runs are possible.
- The accept checks the run it files into: a file that cannot belong to it (a book printed before the run began, an issue number the run could not have reached that year, a collected list naming another run) is accepted only after "Accept anyway"; other doubts (the same issues by other writers, beyond the run's issue count) are shown as a warning on the card.
- Admin → Tools → "Series and their runs": a report, made on request from the database only, of where the library does not follow "a series is a run": editions kept apart from their run, files in the wrong run, runs without a series. Each group names one target series with its evidence, how sure it is and the files it covers; accept a group, skip it, or accept all certain groups at once. Nothing changes until you accept; an accepted group changes the series only (folders follow at the next "Tidy up folders"), is logged and can be taken back. What you decided yourself (merges, pins, start years, names set in the editor) is left alone and listed for information.
- Series pickers show one row per series with the years it ran and what it holds ("Title (2011–2014) · issues: 36, editions: 7"), so two runs of one name can be told apart, and a pick puts the comic into exactly that run (the comic editor, the bulk editor and the Dump card).
- Articles, a read-later section for web pages (an optional library kind). The setup wizard asks whether to turn it on (yes: the Articles library with its inbox folder, and whether the server may fetch the pages you save); Admin → Libraries can add it later. Save a page from its address, with the "Save to RealLibrary" bookmarklet (My account; it opens a small window that saves the page your browser shows after you press Save, also pages behind a sign-in), or by dropping a Markdown or MHTML file into the library's inbox folder. Each article is one folder: the readable text as Markdown with its pictures stored locally and its links kept, plus the original (an MHTML copy of the page, or the dropped file, unchanged). The list shows title, date and site, newest first; read and unread per user, the reading position, notes, the original page in a sandboxed tab, Download EPUB, Send to Kindle, an OPDS feed for e-readers with KOSync / CrossPoint progress, and delete through the trash.
- New setting "Fetch saved pages and their pictures" (on by default): when you save a page the server fetches that one page and its pictures from public addresses only, never its links and never again later; off, it makes no request at all (the bookmarklet then keeps the page your browser sent, its pictures stay links).
- The Dump decides whether a file is a book, a comic, a manga, an artbook or a magazine from every source together. ComicVine, the ISBN's book catalogue and the AI each give a vote, whatever the first guess was: a file linked to a ComicVine issue or series is a comic (a manga by its publisher), a catalogue category says book or comic, and a confident AI answer counts too. Each of them alone is enough; when several agree the card says how sure it is ("certain 2/3"), and when they disagree nothing moves: the proposal stays where it was and the card offers "It is a book" / "It is a comic" to pick. The file's own signs (text on the pages of a PDF, the file type, a hint folder, artbook and magazine names) are shown too and decide as before when no source says more. Hint folders, e-book-only file types and your own library or format choice always win, and the chips go away once you chose.
- The ISBN lookup asks about every Dump file with an ISBN, also the ones proposed as comics, to tell a book from a comic; a comic's catalogue answer fills nothing in the Dump. A "book" answer for a comic archive (CBZ, CBR) only counts as a hint, as catalogues often file collected comics under their genre alone.
- A Dump file that looks like a book is searched on ComicVine by its name when the other sources leave its kind open or disagree (with "Use ComicVine automatically", a few files an hour, through the usual limits and cache; nothing of ComicVine is written to the file). A series of the same name only counts as a hint unless its publisher or an issue of the file's number and year confirms it, as novels and their comic adaptations share titles.
- New setting "AI checks what a Dump file is" (Admin → Settings → Where the data comes from, and the setup wizard's AI step): always, when unsure (the default with an AI: a PDF or an EPUB that ComicVine and the catalogue leave open, or a file whose sources disagree; a plain comic archive is not asked), only on a click ("Ask the AI" on the Dump card) or off. One short question from what the app already knows about the file (names, numbers, the catalogue's categories, the text-layer measure, the ComicVine series found); no file is read and no cover is sent, at most 200 background questions a day, each counted in AI usage and cost. A new vote proposes the file again at once.
- Make an EPUB copy of a book's PDF (book page, and the icon next to a PDF in the book's files; admins, managed Books libraries): the text is rebuilt into a reflowing e-book with paragraphs, chapters and a table of contents (also for older readers), footnotes as end notes linked both ways, pictures with their captions, the cover and the book's title, authors, language and ISBN. Running headers, page numbers and the dotted lines of a printed contents page are left out; words cut at a line end are joined, while hyphenated words the book writes that way stay. The EPUB is saved next to the PDF, named like it, and becomes the book's main file ("Start reading" opens it; the book's details, locks and tags move with it), unless you made another file the main one yourself; the PDF stays among the book's files. When the book already has an EPUB you are asked and the copy becomes another quality version, labelled "Converted". The PDF is never changed. A job with progress and Stop; a stopped or failed job adds nothing. A PDF that is a scan without a text layer is refused (no OCR). Optional "Improve the structure with AI" (shown when an AI provider is on): the AI sees short excerpts and only marks headings and paragraphs, it never rewrites the text; its calls show in the AI usage.
- "Back to the Dump" on an item's page and in the selection bar of library and series pages (admins, managed libraries): an item filed into the wrong series goes back to the Dump's folder of its kind (Comics, Manga, Artbooks, Books, Magazines), leaves its series and its old proposal, and is analysed again, so you can accept a new proposal. A book goes with all its formats, quality versions and attachments and comes back as one book. The item keeps its id, reading progress, notes, highlights, lists and the fields you set by hand; a series it leaves empty goes away as after a trash. Refused with the reason for an in-place library, a missing file, an item in the trash and an item a running job still works on. Runs as a job.
- Library pages of comics, manga, magazines and artbooks have a "Covers" layout next to "Series": every item as a cover, without the grouping by series (it was "All files"; Books keep that name). The layout you picked last is kept per library in this browser.
- Format chips on the library page of comics and manga: tick one or several formats at once (issues, one-shots, TPBs, omnibuses, story arcs, manga volumes), in the Series and in the Covers layout.
- Saved views: "Save this view" on a library page keeps the layout, the formats, the search text, the sort, the reading status and the language under a name (proposed from the search and the formats, e.g. "Night Owl · TPB + Omnibus"). They show as chips at the top of the library and under My reading → Saved views, where they are renamed, reordered and deleted. Per user; new items that match show up in a view by themselves.
- New sorts for the Covers layout and the search results: release year (the item's own year: a TPB-only view lists the TPBs in the order they came out) and best match (the series of that exact name first). Sorting by run start keeps each run together in its number order; items without a year come last.
- The search results on Home can be sorted (best match, series name, run start, release year, title, recently added); the order picked last is kept. The series found sort the same way, by the year their run began.
- A long press on a cover (touch, or a held mouse button) starts the selection with that item ticked: series in a library (mark as read, add to a list, "Merge (2)" as soon as two are ticked), items in the Covers layout and on a series page (admins); further taps tick and untick. A moving finger still scrolls.
- "What's new" after an update: the first time each user opens the app after it was updated, a dialog shows what the versions since their last visit added (newest first, several versions if some were skipped; each change as one short line, a tap unfolds its full note), with the fixes folded under "Also fixed", in the user's own interface language. Closing it with OK keeps it closed until the next update; the version number in the footer opens it again, and admins get a link to the full version history. New accounts and fresh installs see nothing until the next update. The change notes now also exist in Polish (`HISTORY.pl.md`): the dialog and Admin → Gaps after updates → Version history show them in the Polish interface, and a line that has no Polish text yet is shown in English and marked so.

### Fixes
- A comic filed into its run no longer leaves it when a later scan or match reads the name of its edition line again.
- A collected edition is never filed into a run that began after it was printed, and filing an edition no longer moves the start year of an existing series.
- Dependency updates: uvicorn 0.55 and PyYAML 6.0.4 in the backend; React Router 8.5.3 (it also carries the 7.18.5 fixes of two security advisories about server rendering and turbo-stream data loading, neither of which RealLibrary uses), TypeScript 7 for the type check, Tiptap 3.35.1 and lucide-react 1.83 in the frontend.
- The server's request log keeps OPDS keys and signed stream addresses masked also when a client percent-encodes the address (uvicorn 0.55 logs the address as sent).

## 1.3 (2026-12-01)

### Features
- Tags are universes: a tag names the universe, the franchise or the main character an item belongs to ("Spider-Man", "Hulk", "Power Rangers", "Star Wars", "Wiedźmin" on a Polish install), the same for comics, manga and books. A shared list of well-known universes with their other spellings, translations and main characters ships with the app (`app/data/universe_tags.json`, open to pull requests). New items get the tags of the universes their series name names ("The Amazing Spider-Man" → Spider-Man, "She-Hulk" stays She-Hulk), books by their series' universe; ComicInfo.xml tags come in as the universes they name or as tags you already use; tag suggestions offer universes and your own tags instead of every character. Characters, teams, places, story arcs and genres from ComicVine and ComicInfo.xml stay as details of each comic, and the Tags page lists tags only ("Show details too" shows the rest).
- Tags page → "Tidy tags: universes only" (admins): a preview of what the rule changes in the tags you have (merged into their universe, removed, added from series names, kept because you wrote or edited them), with options for book subjects and your own spellings; names the shared list does not know can be ticked to stay as your tags. One job does it, logs every change and can be undone.
- Automatic tags only for new items: a file gets the universes of its series name when it enters a library (a Dump item when it is filed), never later from a scan, so an update changes no tags of the items you have, and a tidy-up you undid is not done again by the next scan. Existing items get universes only from "Tidy tags".
- At most 3 tags from automatic sources per item (series names, ComicInfo.xml, a book series' universe): the series' own universe first, then one the title names, then those more sources agree on. An automatic source adds a tag only while the item has fewer than 3 automatic tags; you add any number by hand, and your tags never count and are never removed. "Tidy tags" keeps at most 3 automatic tags per item and trims the rest (shown in the preview, logged and undoable).
- Each tag of an item records whether you added it (the item editor, the bulk editor, a tag page, an accepted suggestion, a name you kept in "Tidy tags") or an automatic source did (series names, ComicInfo.xml, a book series' universe); only automatic tags count towards the limit. Saving an item's tags in the editor makes them all yours. On update, existing tags are sorted once: tags of items whose tags you edited, suggestions you accepted, tags your own merges put on an item and names in your own spelling (with capitals, not a listed universe, outside Books) count as yours, the rest as automatic. Sidecars list the automatic tags (`auto_tags`), so a rebuilt database knows them too.
- Genres can be edited in the item editor. The AI's themes of books and the subjects from the book catalogues ("Fantasy", "Poradnik", ...) are stored as genres, not as tags; "Tidy tags" moves the existing ones to the genres (on by default), and re-spells your own spellings of a listed universe ("peter parker" → Spider-Man) by default.
- A book gets its universe's tag as soon as its series has a universe (set by you, in the Dump or in Books → Universes), not at the next scan.
- The single-tag page lists the items with that tag; characters, teams and story arcs of the same name with "Show details too" (their chips open it that way).
- The shared universe list knows about 130 more well-known franchises of comics, manga, games, film, TV and books ("The Crow", "The Mask", "The Boys", "Persona", ...).

- New version notice: once a day the app asks GitHub for its latest release and shows admins a newer version with a link to its release notes (a notice you can hide, and Admin → Gaps after updates). It is on by default, also on installs that update to this version, sends nothing about your install and stays quiet without network; Admin → Settings → "Tell me when a new version is out" turns it off.

- Annuals: every year of an annual series is a series of its own ("Example Hero Annual (1995)", "(1996)", ...), like a relaunch, also when the annual is numbered by its year ("Annual 1995") and whatever ComicVine volume lists them all. A ComicVine match never moves an annual out of its year series and never changes that series' year to the year the volume started. The Dump shows the annuals of different years as separate frames.

- Collected editions show which issues they reprint next to their format on the card ("#7–12"). On a series page, single issues that an omnibus or TPB you own reprints are no longer counted as missing: their placeholder says where you have them ("You have it in omnibus v02").

- Collected editions belong with their run: a TPB or omnibus joins the series of the run it reprints, next to that run's single issues and its other editions, chosen by the issues it collects (their years and numbers) or its ComicInfo volume year, else the latest run begun by its year. This replaces the earlier rule that put a run made only of collected editions into a series of its own starting in the year of its first edition. A file accepted from the Dump goes to the folder of the series it joins, spelled as that series is.
- Series show the years they ran: "1995–2001", or "2019–ongoing" while the latest item you have is from this year or last year.
- Admin → Tools → "Series to put right": a list of series made by older rules, each put right only by your click: annuals of several years split by year (with Undo), an annual's start year, the same annual year filed twice, and collected-edition series joined to the run of issues they reprint. Series you named, dated or merged yourself are left out.

### Fixes
- Tags made from every word of a series name ("amazing-spider-man", "daredevil-comics") are no longer added to new items.
- Renaming or deleting a tag on the Tags page changes only that tag: a ComicVine character, team or story arc of the same name stays, and a deleted tag no longer keeps the character of that name away from later ComicVine matches. Rename and delete are offered only for tags.
- One issue number in years more than a year apart (two annuals, an issue of a relaunch) is no longer shown as a lower-quality version of the other, in the Dump and on the series page; collected editions keep comparing their printings as before.
- The old "Tag cleanup proposals" code (hidden since "Tidy tags") is gone; deleting the tags of an AI duplicate proposal uses the Tags page's bulk delete.
- A lone PDF in the Dump is no longer always proposed as a comic. When the ISBN lookup has found its ISBN in a book catalogue, the catalogue's category decides ("ISBN: the catalogue says comic" for comics, graphic novels and manga, "ISBN: the catalogue says book" otherwise; an ISBN alone proves nothing, comics carry them too); else a PDF with text on its pages (a book exported to PDF) is proposed as a book in the Books library ("PDF with text on its pages - looks like a book"). A few pages spread over the file are checked when it is read; scanned PDFs (pictures only), magazine-like layouts and issue names, the Dump hint folders, a series folder's extras and artbook names stay as before, your library or format choice on the card always wins, and files already in libraries are not reclassified.
- Dependency updates: the backend (FastAPI 0.165, SQLAlchemy 2.1.9, httpx 0.29, the Anthropic SDK 2.14, pydantic-settings, pypdfium2 and yt-dlp 2026.11.23 for YouTube subtitles), the frontend (Tiptap 3.35, TanStack Query, lucide-react, Vite 8.4 and the React plugin) and the actions that build the Docker image.

## 1.2 (2026-11-29)

### Features
- In-place libraries: a library can leave its files exactly as they are. The setup wizard asks first whether the app should organise the files or leave them in place (listing what an in-place library does without), and Admin → Libraries changes it per library; every existing library stays as it was. The app only reads such a folder (it may be read-only): nothing is created, renamed, moved, rewritten or deleted there, whatever the other settings say. "Remove" hides the item (shown again from the trash page), duplicates are reported and hidden, and notes, subtitles, audiobook covers found online, variant covers and audio extracted from podcast videos are kept in the data folder. Single lessons and attachments of a course and single podcast episodes can be hidden the same way. A file renamed, moved or touched outside the app keeps its stored metadata (series, number, title, your edits). With every library in place there is no Dump; Admin → Libraries adds one later together with a trash folder next to it, and warns when the trash is on another disk than the managed libraries.
- In-place libraries notice changes made outside the app by change events where the file system delivers them, and on network shares and FUSE mounts by a light listing every few hours (setting "Check in-place libraries every", 6 hours) and at night; Admin → Libraries shows the method per library, lets you choose another one and has "Scan now". Files renamed or moved outside the app keep their reading progress.

### Fixes
- Security updates of dependencies: the XML parser the e-book reader can fall back to (`@xmldom/xmldom` 0.8.15, used by epub.js) and a backend library (`opentelemetry-api` 1.45.2).

## 1.1 (2026-11-28)

### Features
- Setup wizard: two last questions. "Show you around after the setup?" starts a short in-app tour when the library opens (libraries, search, details and the reader, adding files through the Dump with its real folder, the admin panel); it can be started again any time from the "?" button in the menu or from My account. "Add a few sample items?" copies three small public-domain files that ship with the app (an old comic, an e-book and a silent film) into the libraries of their kind and reads them with a normal scan; "No" adds nothing, and a file already in place is never replaced. An install set up earlier gets neither.

## 1.0 (2026-11-28)

### Features
- File names of new comics: a cover date written as yyyymm after the number ("Title_001_195211"), "#nn" for an issue without a number with "(Publisher, 1951)", and a year followed by a quality marker and other source tags ("Title_035_1947_c2c_...") are read as series, number, year, month and publisher. Files already in a library keep how they were read.
- Magazines: an issue can be switched between special and regular on its page (the choice is kept by rescans), and names such as "Title Vol. 1 No. 1", "TitleVolume01Number01" or "Title v01n01" are read as volume and issue number.
- A ready-made Docker image for `linux/amd64` and `linux/arm64` is published with every release (`ghcr.io/strasznik/reallibrary`, tags `latest` and the version); the README starts with a short `docker-compose.yml` that uses it. An image without RARLAB's `unrar` (freeware, not free software) is built with `--build-arg WITH_UNRAR=0`.
- Podcasts, an optional library kind (offered unticked in the setup wizard, or added in Admin -> Libraries): one folder is one podcast and its audio and video files are the episodes (an audio and a video file of the same name are one episode). Files come from the podcast's folder, `Dump/Podcasts` or "Add episodes" on its page; nothing is downloaded. Episodes go by the date or number in their names or tags, newest or oldest first per user; audio episodes play in the audiobook player and video episodes in the video player, with the position and a heard mark per episode and user, a Home shelf, search, an M3U playlist, trash and restore. "Extract the audio" (one episode or all videos of a podcast, a stoppable background job) makes an audio file next to the video with ffmpeg, keeping the sound as it is when it can (AAC, MP3, Opus, Vorbis, FLAC) or converting it to AAC, checks it before it gets its name and never replaces a file; afterwards "Delete the video, keep the audio" moves the video to the trash after a confirmation.
- New installs start with the automatic ISBN lookup and online audiobook covers off unless chosen (the setup wizard still asks). Existing installs keep both lookups as they were.
- The notices administrators see above every page (values waiting for review or data to fill in after an update, the AI sign-in, a missing reader cache or thumbnails disk) have a "Hide this notice" button. A hidden notice stays hidden for that account on every device until it has something new to say: more or newer values to review, more comics to fill in, a new sign-in problem, a disk that came back and went away again. The badge next to "Admin panel" and Admin -> Gaps after updates keep showing everything.
- Book types: a new install starts with a default list of twelve types in its install language (Fiction, IT, Psychology and self-development, Science and technology, Biography and reportage, Business and finance, Languages, Games, History, Cooking, Travel, Art and crafts; in Polish for a Polish install), shipped as data files and stored at the end of the setup wizard, so a later version's list never changes them. A list you saved is never replaced and no book's type is renamed; an existing install that never saved its list keeps the types its books already carry.
- Install language: the language chosen on the setup wizard's first screen is kept for good and names the folders the app writes for your own notes and files (English: "My notes" with "Note.md", "Images" and "Files"; Polish: "Moje" as before) and the language of the tags the AI gives books. Installs set up before keep the Polish names and tags. Folders of your own notes in either language are never scanned as library content.
- The AI's book tags follow the install language and prefer about twenty general starter tags (genres and subjects) when none of the library's own tags fits; catalogue subjects from ISBN lookups become tags in the same language.
- OCR languages of a new install default to English plus the install language (eng, or eng+pol); the wizard still offers the choice and existing installs keep theirs.
- The lists the app uses to read file names and tags (e-book shop names, release groups and download sites, scan words, markers of other tools, words that are no tag, starter book tags, publisher spellings) ship as data files anyone can extend through a pull request, and Admin -> Settings -> Advanced -> Name recognition lists adds an install's own entries on top of them.
- The setup wizard's welcome screen says that RealLibrary organises and plays your own files: it downloads no comics, books, audio or video, and optional lookups fetch only metadata, covers and, on request, subtitles of video lessons.
- Magazines: more well-known titles are recognised in file names (computing, games, science, news, film, music and photography magazines in several languages).
- The test scripts that sign in and change data (`scripts/smoke_api.py`, `scripts/ui_*.py`) run only with `--i-know-this-writes` or `RC_ALLOW_DESTRUCTIVE=1`; `smoke_api.py` also stops on an instance that has AI providers or a library that is not the sample library, unless `--even-if-in-use` is given.
- Licence: GPL-3.0-or-later.
- Admin -> Libraries -> "Move to another folder / disk" for every library and the Dump: the app measures the library (every file on disk, also notes, sidecars and covers) and the free space, copies it file by file with a read-back check, copies again any file that changed during the copy (a copy counts only while the original is exactly as it was when the copy was checked; recently written files are compared by checksum once more), and switches every stored path at once only when every file is verified in the new folder, so progress, covers and metadata stay; a stopped or interrupted copy continues where it stopped. The old copy is removed only on request, file by file, after both its copy in the new folder and the old file itself are read back and match; nothing is removed while the old folder leads to the new one (a link, a bind mount, the same disk mounted twice) or a library or one of the app's folders uses it, and a library cannot be pointed at the old copy while it is tracked. Or "I moved the files myself": the app checks the new folder for every file the library lists (also audiobook tracks, video lessons, subtitles, attachments and podcast episodes), lists what is missing and looks again at the switch. A disk that goes away during a move never counts as deleted files: the copy works only from the folder it measured (checked before every comparison and right before the switch), stops instead of dropping anything when many files vanish at once or a folder cannot be read, and checks every file the library lists in both folders before the switch; a file that leaves the library's folder after it was copied keeps its copy in the new folder (never deleted by the move; the result names such files and the list can be downloaded), the limit on vanished files counts every file the move saw go over all its comparisons, and a confirmation on the Libraries page ("These files were removed on purpose", "The folder is right") covers exactly the files or folder that stop showed (another set, even as large, asks again; any other action drops it). Copies kept of files that left the library are checked like every other copy (in every round, and read back by "Check again" and by a move taken up again): one that changed in the new folder is never deleted and never used silently, the switch stops and names it until confirmed ("Switch with these copies as they are"; the dialog, the guide and one log line per file say that a later library scan shows such a file again as a normal item, so it should be replaced or deleted; the confirmation covers each copy's size and date as shown and does not survive a cancel or a restart of the move), a changed copy put back exactly as written is kept again by "Check again", a kept copy that cannot be read is left as it is (the step stops and says so), and a kept copy is never removed when its name comes back as a folder. The result names kept copies that may hold an older version of their file apart from the sound ones. Every stop that asks for a confirmation offers its full list of files as a download (the link shows only when the stop carries that list), and a switch refused at the last check leaves the new folder writable. Cancelling with the removal of the partial copy removes a copy only while its original is unchanged since the copy was checked and, read again in full, matches the copy's checksum (this takes about as long as the copy did and is a stoppable job with its progress on the page; an original that cannot be read, reads back different, was truncated, replaced or changed keeps its copy, listed with the reason), looks at the library's folder before every removal and removes nothing while that folder is not the measured one or cannot be read. A placeholder cut off by a crash on a share without atomic rename is recognised when the move had noted it (an empty one only with the status change time it was created with, so an empty file made later at that name is never removed; otherwise the list names the file and what to do). "I moved the files myself" counts an empty file whose size the library does not know as different, the switch dialog says when only names and sizes were compared and offers the full comparison of contents first, and it also says when a comparison that was asked for could not reach some files.

- A shared list of several hundred publishers (comics, manga, books, magazines, audiobooks, video courses) makes their spellings one name on new items and Dump proposals: "Marvel Comics", "Marvel Worldwide, Inc." become "Marvel", "Kodansha USA" and "講談社" become "Kodansha", "Egmont Polska" becomes "Egmont". Imprints stay publishers of their own (Vertigo is not DC), a name you locked or merged yourself never changes, and a publisher the library already writes another way keeps that spelling until you merge it, also when only its folder writes it so (a library pointed at an existing "Publisher/Series" tree): its files and the new volumes of its series stay in that folder. Existing names are only proposed: Admin -> Tools -> Publisher names lists the list's merges for books (with undo) and for comic publishers (a click queues the publisher merge).
- Placeholders ("Unknown", "[s.n.]", "n/a"), self-publishing services ("Independently published", "CreateSpace") and shops in a publisher field mean no publisher on new items; a text naming two known companies ("Marvel Comics / Dynamite Entertainment") keeps the first. Admin -> Settings -> Advanced -> Name recognition lists gets "Values that are no publisher" for an install's own additions; "Publisher spellings" now takes effect.
- File names: more well-known markers are left out of tags (c2c, HQ / Hi-Res, page widths such as 1920px, video resolutions and codecs, e-book format and Retail markers, "... Scans" scanlation group names, a few e-book and course download sites), and more edition texts are always kept (Director's Cut, Collector's Edition, Uncensored, Black and White, ...).
- The settings search also finds the install language, every name recognition list and "Move a library to another folder or disk" (Admin -> Libraries), by English and Polish words.
### Fixes
- The web check of comics the AI filled alone while ComicVine was unavailable (its job, result and Diagnostics label) is described in those words.
- E-book reader: a section whose own CSS hides a heading far outside the page (as the imprint and colophon of Standard Ebooks books do) no longer turns into dozens of blank pages; such an element stays readable by screen readers and takes no room.
- Actions that need a service the install has not set up (AI providers, a ComicVine API key, a Whisper server for subtitles) follow one rule: hidden for users, and shown switched off for administrators with a hint naming where to set the service up. Installs with the services set up show every action as before.
- Video courses show lesson and chapter titles without the ordering number their file and folder names start with ("01 - Title" shows as "Title"); files and stored names are unchanged.
- Audiobook covers are shown whole on the tiles and the audiobook page instead of cropped to a portrait shape, so a square cover keeps its title readable.
- A new audiobook whose tags hold only a web address as the comment gets no description.
- Dump: an empty publisher field says "No publisher" instead of a grey "Unknown Publisher" that looked like a value (the destination below still shows the "Unknown Publisher" folder such files go to).
- Setup wizard: "Back to the summary" stays after a page reload while an answer is being changed from the summary.
- Settings search matches whole words from their start ("cover" no longer finds "discover"), and settings found only through a word their long explanation mentions in passing are left out when others are found by their names: "cover" no longer lists "Allow spoilers", "Look up books by ISBN online" or "Move a library to another folder or disk".
- New files and Dump proposals take the year their file name states in brackets also before 1930 ("Title (1913)", "Title 001 (1895)", a magazine's "(1857-01-03)"): such a year was dropped before, so a PDF's creation date or nothing at all became the year. An e-book's year in brackets in its file name now wins over the e-book edition's date inside the file, and an EPUB's original-publication date over its edition date. Files already in a library keep how they were read.
- The volumes of one book cycle (an EPUB series, a Calibre series) become one series in the Books library whatever the years of their e-book editions, starting in the earliest volume's year; a new volume dated earlier than the series no longer starts a series of its own.
- A setup finished with "No AI" and "No ComicVine" no longer shows "Custom" with warnings in Admin -> Settings: the automatic AI work is switched off with it and a new choice "ISBN lookup only" names that state; warnings about a library kind the install does not have (such as "Track new manga volumes" without a manga library) are left out.
- The search box on Home says "Search the library…" instead of naming only comics and manga.
- The audiobook page keeps a gap between the description and the chapter list.
- "Look for new files" says when a new audiobook, video course or podcast folder in the Dump is still being copied (it is read once the copy ends, without a second scan) and counts the audiobooks, courses and podcasts it added.
- Admin -> Libraries shows the real number of audiobooks, video courses and podcasts instead of "0 files", and counts every library the way the sidebar does.
- Magazines: the "special" flag no longer sticks to an issue after a rename, a move into its year folder or a refreshed Dump proposal; it follows the current name unless set by hand.
- E-books whose package gives the author several roles (for example author plus annotator) are no longer imported as "Unknown Author": a creator is an author when any of its roles is author.
- Home no longer says "Your library is empty" when the libraries hold only audiobooks, video courses or podcasts.
- The plain-http address for e-paper readers (My account -> Reading apps) no longer assumes fixed ports: every signed-in user gets the server's own http address, also on https.
- The trash folder's error message gives an example path that matches the sample compose file.
- Help texts name no prices, dates or real shop names (Brave Search, Dump proposals, book names, book types).
- When the collection is mounted under a new name, audiobooks, video courses, notes folders, variant covers, stored Dump edits and waiting jobs follow the new paths too (before, only libraries, comics, the trash and Dump proposals did).

## 0.105 (2026-11-27)

### Features
- Search in settings from anywhere: the search field sits in the header of every Admin tab, and administrators open the same search on any page with Ctrl+K (Cmd+K on a Mac) or "/" (arrow keys and Enter choose, Esc closes). Settings are also found by other words for them, in English and Polish (e.g. "pamięć podręczna", "bufor", "miniatury", "kosz", "hasło", "certyfikat", "LLM", "kopia zapasowa"), and the best matches come first.

## 0.104 (2026-11-27)

### Fixes
- Background jobs: a slow write of the held Dump follow-up could stall every job lane for a moment, and stopping a job could fail meanwhile (two parts of the job queue shared one lock by mistake).

## 0.103 (2026-11-26)

### Fixes
- Setup wizard hardening: every answer is checked before Finish changes anything, a refused or repeated Finish leaves no half-made setup, unusable folders and unknown AI providers get a clear message, and "Change" on the summary walks the screens the new answer needs.
- Setup wizard: a stalled local AI model download ends with an error, keys are never kept in the browser, saved progress survives reloads and other builds, and the Polish translation of the wizard was corrected.
- "Behind an HTTPS reverse proxy" can no longer be switched on while the app is open over plain http, which would have made signing in impossible.
- OpenRouter: running out of credits moves AI work to the next provider, the model list shows prices correctly, and only providers really on openrouter.ai are converted to OpenRouter.
- External web search results can no longer pose as instructions to the AI; small fixes to the settings summary, library path checks and the shown http address.

## 0.102 (2026-11-26)

### Features
- First-run setup wizard: a fresh install asks one question per screen (language and colours, administrator account, disks and cache, a folder per kind of file, Dump, trash, scanning, AI provider, ComicVine, book catalogues, extras) with a summary where every answer can be changed; nothing runs before Finish.
- The wizard can connect an existing local AI server or help create one: it measures the machine, recommends a model size, gives a docker-compose service for Ollama and downloads the model with progress.
- New AI providers: Azure AI Foundry and OpenRouter (model picker with context length, price, vision support and search).
- Colour palettes (Paper, Graphite, Sage, Dusk, each light and dark): the administrator sets the default, every user can pick their own.
- Web search for AI providers without their own, through a self-hosted SearXNG or Brave Search, with results passed to the AI as quoted data and counted towards the daily limit.
- Extras in the wizard (HTTPS, Send to Kindle, e-reader keys, backups, OCR languages) and an Admin switch for running behind an HTTPS reverse proxy; docker-compose works without a .env file.

### Fixes
- OCR language codes are validated when saved.
- The default colours meet WCAG AA contrast in light and dark mode.
- Two accounts registered at the same moment on a new install can no longer both become administrators; the documented upload limit matches the default.

## 0.101 (2026-11-24)

### Fixes
- Magazines: a file name with the year and month joined by an underscore is read as that month's issue, not as an issue numbered with the year.

## 0.100 (2026-11-24)

### Fixes
- Settings texts about the automatic AI fill and ComicVine now name the kinds of items they really apply to (comics, manga and books).

## 0.99 (2026-11-24)

### Features
- Favourites and a personal read-later queue for series, issues, books, audiobooks and video courses: the queue keeps your order, finished items leave it by themselves, it doubles as "Want to read" for books, and Home shows what is next.

## 0.98 (2026-11-23)

### Features
- Books: a file whose name ends with a marker word such as "extras", "bonus" or "errata" is recognised as an attachment of the matching book and filed next to it.
- Video courses: audio files are lessons too (audio-only courses play with the course cover), and MPG, VOB, WMV, TS and 3GP files are recognised as lessons with an "Open in VLC" option.
- The AI proposes a category for new video courses in the Dump, and can propose categories for existing courses without one, to accept, change or reject.

### Fixes
- Dump: clearer messages when a file or the same book is already in the library.

## 0.97 (2026-11-23)

### Features
- Video courses: FLV files are lessons, offered through "Open in VLC".
- Dump: a book in its own folder can take the folder name as its cycle when nothing better is known; a cycle from metadata or your edit always wins.
- Audiobooks have a series and a volume, proposed from the folder structure in the Dump and editable on the card and the audiobook page.

## 0.96 (2026-11-23)

### Fixes
- Audiobook covers from the internet are no longer searched again on their own after a miss, and a smaller matching cover is used when no larger one exists.

## 0.95 (2026-11-23)

### Features
- Audiobooks without a cover get one automatically from a linked book, iTunes, Open Library or Google Books when the title and author match; the cover is saved next to the audiobook and can be removed.
- Several audiobooks in the Dump can be merged into one, with the parts in a chosen order, and split back while they wait in the Dump.

## 0.94 (2026-11-22)

### Fixes
- Dump: "Match on ComicVine" is offered only for files going to comics or manga libraries.

## 0.93 (2026-11-22)

### Features
- Dump: all files of one book (formats, quality versions and attachments) are shown in one frame, even when their names differ slightly; accepting the frame files one book.

## 0.92 (2026-11-22)

### Features
- Dump: a lower-quality file is listed right below its better version for comparison.
- Dump: an archive next to a book of the same name is treated as that book's attachment and moves along with it.

## 0.91 (2026-11-21)

### Fixes
- Merge publishers: a different spelling of the same publisher name can be merged into the kept spelling, and the merged spelling is remembered.

## 0.90 (2026-11-21)

### Features
- Video courses on a phone: subtitle actions in one menu, audio lessons and the resume point marked in the lesson list.
- Subtitle and video thumbnail jobs can be stopped, and "Use the best available source" picks embedded, YouTube or Whisper subtitles per lesson.
- Own notes: tables, task lists, an "Open link" action, a notes icon on items that have notes, a "My notes" page with search, and handling of orphaned notes and unused pictures.
- Magazines: the ISSN can be edited; Settings tests the Google Books key and shows the state of each ISBN catalogue; the admin panel loads its sections on demand.

### Fixes
- Many video course fixes: dialogs on phones, kept subtitle language, faster course pages, safer Edit saves, subtitle job robustness and thumbnail recovery after a Dump accept or a restore.
- Book names: better reading of author names, publisher names and dated or double magazine issues; folder tidy-up no longer renames files back and forth.
- AI provider errors are retried before switching provider, and jobs return to the first provider afterwards.
- The service-problem banner shows only lasting problems; Google Books is skipped without a key; server errors reach the log file.
- Own notes follow series merges, keep unsaved text safely, open unsupported formatting read only, and never change a note just by opening it.

## 0.89 (2026-11-20)

### Features
- Books by ISBN can be looked up in Google Books with your own API key, which is never shown again or logged.
- Comics and manga volumes with an ISBN are looked up in book catalogues to fill only empty fields; descriptions found this way wait as proposals.
- Magazines: the ISSN printed in an issue is read and used to look the magazine up in the Polish National Library catalogue.
- Administrators see a banner on every page when an external service (AI providers, ComicVine, ISBN catalogues, Whisper) fails, which stays until acknowledged; Diagnostics has a row per service.

## 0.88 (2026-11-20)

### Fixes
- Magazines: a file name with the year and month is read as that month's issue, a cover date alone gives the month as the issue number, and a title written as one word keeps its spelling.

## 0.87 (2026-11-19)

### Features
- Own notes and files: a visual Markdown note editor with pictures, plus uploaded files, for video courses (course, chapter, lesson), series and single items. Notes are kept as plain files next to the item, save automatically, and move with it.
- A video course page separates the course's own materials from your own files.

## 0.86 (2026-11-19)

### Features
- Video courses without a picture get a cover from a frame of the first lesson, and every lesson shows a frame thumbnail; black intros are skipped. Made by a background job, configurable per course, and never changing the video files.

## 0.85 (2026-11-18)

### Features
- Video subtitles from YouTube: lessons are matched by the YouTube id in yt-dlp style file names or by a title search confirmed by the video length, and author subtitles, automatic captions or YouTube translations are downloaded in a background job, never overwriting your own files.

## 0.84 (2026-11-18)

### Fixes
- Video subtitles: the subtitle dialog asks for the language (or automatic detection) each time, and subtitles are only made on request.

## 0.83 (2026-11-18)

### Features
- Subtitles for video courses from a local Whisper server, per lesson or for a whole course, as a background job with progress; your own subtitle files are never replaced.
- Text subtitles already inside a video file are extracted instead of asking Whisper.
- Whisper settings in Admin with a connection test; only servers in your own network are accepted, so audio never leaves it.
- Subtitle downloads per lesson (SRT) and per course (ZIP); new video categories can be created from any category picker, also as an AI proposal.

## 0.82 (2026-11-18)

### Features
- Video courses: the end of a lesson asks whether to mark it watched and start the next one instead of doing it on its own; a whole course can be marked watched or not watched.
- Video course categories with their own list, filter and Edit field, and an "AI description" that writes a course description and proposes a category from its names.
- Video courses can be edited from the library and the Dump, and a single lesson can be moved to the trash and restored with its progress.
- Lesson order: unnumbered lessons are ordered by file date, and each course can choose automatic, by name, by date or a hand-made order.

## 0.81 (2026-11-18)

### Features
- "Download all books (EPUB)" streams every book of a library as one ZIP organised by type, author and cycle, keeping files byte-identical so reading-app sync still matches them.

### Fixes
- The "Universe" field of a book suggests the universes in use plus well-known ones and normalises their spelling.
- An EPUB opened from the Dump opens in the e-book reader, and the page reader no longer tries to unpack e-books.
- The e-book reader's tap zones turn pages correctly on every page of a chapter.

## 0.80 (2026-11-18)

### Fixes
- Book publisher names no longer carry the place of publication, a second publisher or a distributor; existing names are cleaned once with undo, and unclear names are listed for review.

## 0.79 (2026-11-18)

### Features
- Books can belong to a universe that groups cycles and standalone books of different authors, with a filter, links on book pages and AI proposals.
- An EPUB's language is detected from its text when its metadata is ambiguous or wrong.
- Books named with a cycle of an author already in the library join that cycle; two formats of one book in the Dump share one name and folder, including files from Anna's Archive.
- Author fields from Anna's Archive names and PDF metadata are read as separate people, without translators; the Dump's empty cycle field explains itself.

### Fixes
- Book authors are parsed the same way everywhere (one entry per person, given name first, without life years, roles or translators), with a one-time pass and undo.
- Book publisher names are normalised (no legal forms, addresses or contact data), with similar names listed for one-click merging.
- Names written "Given Family" are never turned round, all formats of a Dump book get the same author and file name, and the language check of short EPUBs was improved.

## 0.78 (2026-11-17)

### Fixes
- Long titles wrap on phones instead of being cut, in tiles, tables and Dump cards.
- Dump proposals follow the newest naming rules, and "Refresh Dump proposals" in Admin re-proposes them on request while keeping your choices.

## 0.77 (2026-11-17)

### Features
- New library kind "Magazines" with its own Dump folder, filing by title, year and issue number, specials, multi-format issues, missing-issue coverage and magazine-specific pages; magazine-looking files elsewhere in the Dump are proposed as magazines.
- Book file names on disk follow the cleaned names ("Title" or "Cycle NN - Title") during folder tidy-up, with progress, covers and highlights kept and an undo per book.
- A book's edition can be edited and locked; book pages use book labels and roles instead of comic ones.
- Less noise in job toasts, a compact Dump on phones, and a "Run again" for the book names pass.

### Fixes
- Job results are translated in the Polish UI.
- Books named after a shop's web address get a real title from their own metadata, another format, the ISBN catalogue or the AI.
- Store suffixes and edition words are moved out of book titles into the edition field, and volumes of a cycle become one series with volume numbers.
- A one-time background job renames existing books and cycles, never touching names you set, with undo per book.
- Author names written "Given Family" are filed correctly, and a series name no longer repeats its year.

## 0.76 (2026-11-17)

### Features
- Book types: a new type can be added straight from every book-type picker.
- The order of the book type list is the AI's preference when several types fit a book.
- "Check the types of Dump books" asks the AI again for the type of every book waiting in the Dump, as a resumable job; types picked by hand are never changed.
- Series cover of your choice: any item's cover can be set as the series cover, with a reset to the automatic cover.

## 0.75 (2026-11-16)

### Features
- New library kind "Videos" for training courses: a course is a folder, its subfolders are chapters and its videos are lessons, with subtitles and attachments recognised and lesson lengths read from file headers.
- Course page with an HTML5 player (remembered position per lesson, speed, subtitles, keyboard shortcuts, phone layout), watched ticks, M3U playlists and "Open in VLC" for formats the browser cannot play.
- Course attachments open safely in the browser (HTML sandboxed without scripts), ZIPs can be browsed without unpacking, and files can be uploaded or moved by drag and drop.
- Video library page, Home shelves, search, Dump intake (one top-level folder is one course), trash, editing and links to books.

## 0.74 (2026-11-16)

### Features
- Books: AZW3 is a format of its own next to EPUB, MOBI and PDF.
- A simpler Admin → Settings with a Basic view, one choice for automatic filling of new items, folded advanced groups, changed-setting badges and a settings search; a new Tools tab gathers every one-off action.
- AI descriptions can follow each publication's language; ISBN lookups also fill books waiting in the Dump.
- Quality versions of one format are labelled High, Medium or Low by file size; duplicates can be kept as quality versions even from the Dump, and ignored groups can be decided again.
- Many interface fixes from an audit: lists that failed to load say so with "Try again", dialogs close when the item changes, tags of large libraries are searchable on the server, correct Polish plural forms, and offline progress is sent as soon as the server answers.

### Fixes
- Safer file handling: emptied folders are removed without losing files arriving at that moment, files moved behind the app's back keep their data, and a disconnected share no longer makes files be forgotten.
- Performance: Dump proposals are refreshed only for changed files, fewer log lines, faster series lists, cached sizes, and running jobs pause and resume across a restart; the container health check reports real problems.
- Audiobooks: many fixes to folder detection, trash and accept, narrator and author parsing, listening positions, offline copies and the player.
- Security: trusted proxy list for forwarded headers, a brake on wrong passwords, registration closed after the first account, safe archive extraction (no symbolic links, size limits), request size limits, masked links in logs, pinned base images and strict security headers.
- Books named the Anna's Archive way are read in full (authors, publisher, year, ISBN), also when the name was cut.
- E-books show an estimated page count from their text length instead of a chapter count, and duplicates of e-books are compared by text length.

## 0.73 (2026-11-16)

### Features
- New library kind "Audiobooks" with its own Dump folder: an audiobook is a folder of tracks or a single M4B/MP3 file, with author, title, narrator and chapters read from folders and tags.
- Audiobook page with a built-in player (skip, speed, chapters, sleep timer, lock-screen controls) and a remembered position; audiobooks appear in the sidebar, on Home and in search.
- "Open in player" gives an M3U playlist with signed, seekable stream links for external players; "Download to device" stores an audiobook for offline listening.
- Books and audiobooks can be linked (by title and author, by AI suggestion or by hand); audiobooks can be edited and moved to the trash.

## 0.72 (2026-11-16)

### Features
- Dump: a series folder may hold a `Covers` subfolder (variant covers, linked to volumes by file name) and an `Attachments` subfolder (extras filed as specials of the series).

## 0.71 (2026-11-14)

### Features
- Series page: a "Covers / Table" switch; the sortable table lists every item with its file type, size and pages, and admins can move an item to the trash from its row.

## 0.70 (2026-11-09)

### Features
- A setting to postpone the follow-up jobs after a Dump accept to the night or a manual "Run them now".
- Reading apps: device keys can be limited to EPUB, MOBI and AZW3, and short home-network-only device passwords are available for OPDS and sync.
- CrossPoint Sync on the same address as KOReader Sync: progress, bookmarks, clippings, reading stats and book metadata.
- Books libraries are filed by author ("{author}/{series}" or "{author}/{title}"), editable in the naming settings.

### Fixes
- An omnibus is no longer filed as a TPB, and only files of the same format are offered as versions of one book; an "Omnibus Part" name is read as a volume.
- OPDS and sync addresses answer properly to typos and unknown paths; KOReader Sync answers "no progress yet" like the reference server.
- Browsing no longer reads from the collection disks.

## 0.69 (2026-11-06)

### Fixes
- Story arcs no longer carry ComicVine's quoted series name in front of them; stored arcs are renamed once with undo.

## 0.68 (2026-11-06)

### Features
- A tag's page lets admins remove the tag from selected comics, or add it to comics and whole series at once.
- Tag suggestions can be accepted or dismissed in bulk.

### Fixes
- The web search switch in the AI settings keeps its normal size on phones.

## 0.67 (2026-11-06)

### Features
- Tidy series names offers to rename or merge series that carry the word "Omnibus" in their name, with undo.

### Fixes
- Dump: "Omnibus" is treated as a format, not part of a series name, on every proposal path; titles that merely contain the letters stay.

## 0.66 (2026-11-06)

### Features
- Books: the same book in the same format with another size is linked as a quality version instead of being offered as a duplicate, with an "Unlink" that is remembered.
- Dump: such a book joins the library book as another quality version on accept by default.

### Fixes
- Dump: an AI split into runs keeps the frame's own series name and gives each run its start year.
- A run made only of collected editions starts in the year of its first edition; the years of the collected issues are shown as information.
- Duplicates: two different books with the same number in one series are no longer offered as copies.
- Series holding one volume number twice as different books are listed among series with mixed runs.

## 0.65 (2026-11-06)

### Fixes
- Dump: new files got no proposal after the previous release; fixed, with a test.

## 0.64 (2026-11-06)

### Features
- Dump: when a file meets a library issue of the same name and number, both covers are shown side by side with sizes, pages and a cover similarity label.
- "Series with mixed runs" lists series that look like several runs, with reasons and a "Fix with AI" (single or all) that can be undone.
- The AI run check also looks at single issues and never changes anything when its answer contradicts clear evidence.
- Dump: a book already in the library in another format is proposed exactly as the library shows it and becomes another format of that book on accept.

### Fixes
- Dump: "The same issue is already in the library" with "Replace" appears only for an issue of the same run; otherwise a note suggests a different run.
- Dump: years the AI gave to only part of a frame no longer split it into runs; the frame asks for a start year instead.

## 0.63 (2026-11-06)

### Features
- Series page "AI Assist" applies a split into runs in one click, with a summary line, a list of every change and a one-step Undo.

## 0.62 (2026-11-06)

### Features
- Tags can be renamed (merging into an existing name, with undo) and deleted in bulk.
- A duplicate-tags proposal can be thrown away whole: its tags are deleted and ignored from then on.

## 0.61 (2026-11-05)

### Features
- Comics: series can be marked read or unread in bulk from the series view, optionally only for the chosen format.

## 0.60 (2026-11-05)

### Features
- Comics: with a format chosen, the reading status filter counts only comics of that format.

## 0.59 (2026-11-05)

### Features
- Books can hold up to 3 quality versions of the same format, each with an automatically measured quality label (scan, digital, retail, OCR, resolution) or your own.
- The book page lists the versions with "Read this version" and "Set as default"; OPDS, Send to Kindle / Kobo and full-text search use the default.
- Versions can be added from the book page, the Dump or the Duplicates page, and are never trashed by duplicate cleanup.

## 0.58 (2026-11-05)

### Features
- Comics: the format filter also works in the series view and offers story arcs.

## 0.57 (2026-11-05)

### Fixes
- Phone: no page is wider than the screen any more; long names and addresses wrap and the jobs panel fits.
- Styles for shelves, "My reading" and "Search inside books" from the previous release now apply.

## 0.56 (2026-11-05)

### Features
- Books: authors are people, not just names: different spellings and initials of one author are joined, ambiguous pairs are offered for a one-click merge, and an author page shows spellings and a note (yours or written by the AI).
- Book cycles with owned and missing volumes, the next unread volume and a total you can set; the Dump card of a book has Author, Title, Cycle, Volume and ISBN fields.
- Series named after a publisher's collection line followed by a character name are normalised to one series per character, with renames and merges proposed in Tidy series names.
- Send to Kindle by e-mail (with an e-mail server set up in Admin), "Download for Kobo" as KEPUB via kepubify, and import of KOReader and Kindle highlights and notes.
- Per-user book shelves and reading statuses, a "My reading" page with a yearly goal and statistics, and full-text search inside EPUB and PDF books.
- Metadata by ISBN from Open Library, Google Books and the Polish National Library, filling only empty fields; book duplicates detected by ISBN or title and author, with other editions shown apart.

### Fixes
- A series named only after a collection line no longer collects several characters' books.
- Dump frame AI: clearer "Nothing to change", every AI change ticked by default, and frames of more than 60 files asked in batches within one job.

## 0.55 (2026-11-05)

### Features
- Dump: a file going to Books has a "Book type" field on its card and frame, kept through proposal passes and applied on accept; the frame AI may propose a type.

### Fixes
- Books keep their type when a better format of the book takes its place.

## 0.54 (2026-11-05)

### Features
- Comics: "Series start (newest/oldest)" sorts by the year the series began.

## 0.53 (2026-11-04)

### Features
- Book types from your own list, shown, editable and filterable; the AI picks a type only from the list and never changes yours.
- The AI adds up to 5 genre and subject tags to books, reusing existing tags and never adding deleted ones.
- Tag cleanup proposals group tags made from file names into merges, proper tags or deletions, with an optional AI opinion on uncertain ones; such tags no longer come in from file metadata.
- Series descriptions in bulk from ComicVine's cache or the AI, within daily limits.

### Fixes
- Pages too large for WebP are scaled down, and RAR archives fall back to unrar (also under its Debian package name) with better error messages; affected files are read again.
- PDFs stored with one page get their page count checked again.
- Background AI work steps aside for your own AI requests.

## 0.52 (2026-11-04)

### Features
- One name per series: different spellings of one series are shown under one name, chosen from your own names, a built-in title dictionary, ComicVine and spelling rules; non-English names keep their own spelling.
- The Dump names its frames that way automatically, never over a name you typed.
- "Tidy series names" lists library series with another spelling of their name for renaming, and proposes merges of duplicates.
- Abbreviated title words are treated as the full word, and collection-line names with a volume number and subtitle are split into series, volume and title.

### Fixes
- Your own AI requests no longer wait behind automatic AI work.
- A single issue no longer starts its own series next to the collected-edition series of its run.
- Tidy series names: merges open the kept series with Undo, the list reloads, and Dump files get the new name at once.

## 0.51 (2026-11-04)

### Features
- "Pause background work for 1 h" in the jobs panel holds automatic work while your own jobs keep running; paused jobs continue where they stopped, also after a restart.
- Duplicates: "Keep the best, trash the rest" for every group on the page, with a preview and a restorable trash job.
- Books can be CBZ, CBR, CB7 or CBT files, read page by page and named like books.
- Dump: "AI" on a frame applies the answer at once (with Undo), listing files that could not take it.

## 0.50 — 2026-11-04

### Features
- The AI checks series runs with a web search before a Dump frame becomes a series (far-apart years, unnumbered books, no common writer) and proposes a one-click split; library series can be checked later or on demand.
- Reading plans for a character or an event besides universes, with candidates from tags, series and story arcs, an AI search for tie-ins and reading order, and recalculation when new comics arrive.
- Web search shares for the run checks, with a minimum share kept for your own requests.

### Fixes
- Series names lose leading, trailing and double spaces everywhere; stored names are tidied once.

## 0.49 — 2026-11-04

### Features
- A library's series grid has "Select" for admins, and two or more selected series can be merged in one dialog.

### Fixes
- The Trash page could show a cover of an older, deleted item; covers now have versioned addresses everywhere.

## 0.48 — 2026-11-04

### Features
- Files dropped onto a series ask how they join it (issue, TPB, omnibus, special or manga volume) with editable numbers and years, kept against later rescans.
- A special can be turned into a regular issue, TPB or omnibus in one step.
- "Run manually" gains "Dump proposals" and "Find tag suggestions".
- The admin panel has a grouped side menu instead of a long row of tabs, with fewer, merged sections.

### Fixes
- Turning a special back into a regular comic says what it became and keeps it in its series and numbering.
- The "Series to finish" shelf no longer counts specials as issues.

## 0.47 — 2026-11-04

### Features
- Every question to the AI starts with a short sentence of context about cataloguing published works.

### Fixes
- A comic refused by an AI provider's content filter is asked again without the cover, then sent to the next provider, without counting as a provider failure.

## 0.46 — 2026-11-04

### Features
- New comics and manga are filled by the AI first (with web search), and ComicVine is asked only for what is still missing; one global "Use ComicVine automatically" switch and an "AI first / ComicVine first" choice.
- Settings regrouped with a plain-language summary, per-provider "Send the cover image", adjustable web search shares, greyed settings with the reason, and registration control moved to Users.
- Merge series in two steps (which series stays, what joins it), with a search by series name or creator.
- Dump search by file name, series, publisher or title, ignoring case and diacritics, with quick filters.
- Series coverage map shows overlapping copies per issue number, and "Recalculate coverage" reads collected issues from the indicia page (OCR), then the AI, then ComicVine.

### Fixes
- Safer files: covers, previews, cache pages and backups are written atomically, interrupted moves are cleaned up, stray trash files are listed, and concurrent deletes or uploads can no longer collide.
- Trash restores bring back a series exactly as it was, and file-moving actions wait for running move jobs.
- Series locks follow one clear rule, so merged or joined series are never split or moved automatically; runs are split only as previewed.
- AI web search works with Anthropic providers, the daily web search budget can no longer be overrun, and locked values survive AI fills.
- Security and API hardening: non-admins no longer see the Dump, file paths, job details or the API description; invalid ids and sizes get a 400 answer.
- Faster Dump re-proposals after accepts, more log lines for file moves, and many smaller fixes to start years, story arcs and Dump frames.

## 0.45 — 2026-11-03

### Features
- "Merge into…" merges several series at once, each with its own Undo, and "Join runs" gathers one run of collected editions spread over several series.
- Series are labelled the same way everywhere they are picked: name, start year, id, item count, main author and ComicVine volume.
- The AI is asked to answer Dump publishers with names the library already uses; web search in the AI fill runs only for important empty fields.
- AI providers: an optional "Reasoning effort", and AI usage counts a price per web search and failed search calls.
- ComicVine: an overall hourly request limit and requests spaced apart; bulk deletes and trash moves start at once instead of waiting behind long background jobs.

### Fixes
- ComicVine: a key ComicVine refuses pauses every request with a growing back-off that survives a restart, and an invalid key is not asked again until it is changed; requests are spread over the hour with a 10-minute budget.
- The AI fills new comics alone while ComicVine is paused, marking them as filled without ComicVine.
- Trash, conversion and file replacement wait for jobs that move files and verify the file is unchanged before swapping; emptying the trash never deletes a comic being restored.
- One run of collected editions accepted together stays one series, and rescans, matches and restores keep comics in their current series.
- KOReader sync and OPDS only serve what a device's feeds offer and send correct UTC times; tabs opened before an update reload themselves instead of showing a blank page.
- Many performance fixes for large Dumps (fewer database queries, cached grouping, "not modified" polling) and clearer job lane status in Diagnostics.

## 0.44 — 2026-11-03

### Features
- Series runs for collected editions: TPBs and omnibuses of one name that repeat a volume number with another year and title become separate series, in the Dump and on accept.
- Dump: a "Start year" field decides the run a frame goes to.
- Dump "AI for the whole frame" can split a frame into several series runs (with optional web search) and undo the split.
- Series page: "Split by runs" previews and moves mixed runs of collected editions or single issues into series of their own.

### Fixes
- Run split previews show one run per entry in year order, and a series merge keeps the target's start year.
- Single issues no longer join a run that started much later or earlier, or one that already holds their number from another year.

## 0.43 — 2026-11-03

### Features
- Dump series without a publisher get one in the background from the library, the ComicVine cache or the AI, shown with an "AI" mark.
- AI web search when the AI does not know: per-provider switch with a test, used only for important empty fields, with the source pages shown and a daily limit.
- "Move to trash (N)" for selected comics, as a background job for large selections.
- Best version: among files of one book the best gets a "Best" badge and worse ones a "Lower quality" mark, by pages, sharpness, source and size.

### Fixes
- The job queue runs the most urgent work first, and background jobs step aside between files when something more urgent waits.
- Reading plan maps scroll inside a box that fits the screen and can be dragged with a mouse.

## 0.42 — 2026-11-03

### Features
- Dump: "Trash all" on a frame and "Trash selected", with a confirmation and a short Undo window.
- Series page "Merge into…" moves every comic of a series into another series of the same library, with Undo.

### Fixes
- Dump: a frame's buttons act only on the ticked files when some are ticked.
- Dump: after an accept, trash or edit only the affected series are regrouped, so the list updates quickly.
- ComicVine no longer replaces the volume number of a collected book with "1" when it keeps that book as a one-book series.

## 0.41 — 2026-11-03

### Features
- Diagnostics lists languages detected by OCR with "Detect again" per language; languages set by hand or from the file are never touched.

### Fixes
- Duplicates: an identical copy can be removed even when its recorded language differs.
- Language detection no longer mistakes English comics with little text for Japanese.
- The Dump page no longer stalls while new files are analysed; it shows the recent grouping and regroups in the background.

## 0.40 — 2026-11-03

### Fixes
- Files that could not be read because of a temporary server problem (full disk, too many open files, no memory) are no longer marked broken and are read again at the next scan.
- Jobs, watcher changes and per-comic results are retried when the database is briefly busy instead of being lost or failing the whole job.
- Large archives are read before the database is written, so long reads no longer lock the database for other work.

## 0.39 — 2026-11-02

### Features
- Unreadable files are listed in Diagnostics and the sidebar with the reason, the failed step and actions ("Try again", "Replace with a file", "Move to trash"), and are not read again and again until they change.
- Dump pages hold a fixed number of frames instead of a fixed number of files.
- Jobs show their running time, an estimated time left and when a waiting job is expected to start.

### Fixes
- Solid and old RAR archives are read with unrar as a fallback.
- Pages taller than WebP allows are scaled down instead of making a file unreadable, and files with silently skipped pages are reported.
- A ComicInfo.xml stored under an image name is read as metadata, and comics with JPEG XL pages are supported.

## 0.38 — 2026-11-02

### Features
- Dump "AI for the whole frame": "Edit" turns the AI proposal into editable fields before accepting.
- Merged tags stay merged on every way a tag can be added.
- The number of tags per AI call for duplicate tag detection is a setting.

## 0.37 — 2026-11-02

### Features
- Dump "AI for the whole frame" asks the AI once for all files of a frame and shows its proposal next to the current values, to accept for all or ticked files or reject.
- Library search "Ask AI" turns a natural-language sentence into filters shown as editable chips; the plain search keeps working without AI.
- "Find duplicate tags with AI" groups tags that mean the same for review, merge or reject, with Undo per merge.

## 0.36 — 2026-11-02

### Features
- Reader: past 80% of a comic, the next one is prepared in the background so it opens without waiting.

### Fixes
- Home opens much faster thanks to a per-user cache, and library lists load only what their cards show.
- Sidebar counts come from one light request, and cover sizes for comparisons are read in the background.
- Finished jobs refresh only what they changed, assets are compressed and cached, and rarely used pages load on first use.
- OPDS page turns and uploads no longer freeze the app while the database or disk is busy.

## 0.35 — 2026-11-02

### Features
- Author pages: every author's name links to a page with their works in all libraries, matching different spellings of the same name.
- Search lists matching authors first.
- Tags are deleted without confirmation by default, with a setting to ask first.

## 0.34 — 2026-11-02

### Features
- Duplicates: groups and files are ordered by size, copies already in a library are marked, and ticking every copy of a file asks first.

### Fixes
- The Dump page refresh is much faster on a large Dump: the grouping is kept between refreshes and files are looked up in a few queries.

## 0.33 — 2026-11-01

### Fixes
- The Dump analysis job handles new files first and shows its progress right away; large Dump series ask for their runs once.

## 0.32 — 2026-11-01

### Fixes
- The Dump page never holds the database for long: it proposes only the newest files itself and leaves the rest to the analysis job.
- Dump proposals find files of the same series through an indexed key, much faster on large Dumps, and files without a proposal always get one.
- Scanning changed files saves each file on its own, so large folders no longer block other work; tag deletes and bulk edits write sidecars after the database.
- Dump ZIPs that cannot be unpacked are marked with the reason instead of being retried endlessly.
- Smaller fixes to book scanning, the "Books outside Books" check, dropped specials and ISBNs in series names.

## 0.31 — 2026-11-01

### Features
- ISBNs are read from the files themselves (EPUB, MOBI, FB2, PDF metadata and pages, ComicInfo.xml, indicia OCR), checksum-verified and stored as ISBN-13 with alternates and source.
- The ISBN is shown, editable and locked once edited, kept in the sidecar, searchable and included in OPDS entries; an Admin task reads ISBNs of older files.
- The AI may only pick an ISBN found in the file, never invent one.
- ZIP files in the Dump are unpacked automatically into a folder, with checks for passwords, damage, unsafe paths, size and free space, and the ZIP goes to the trash.

## 0.30 — 2026-11-01

### Fixes
- Book and series pages, the jobs panel and the cover viewer fit phone screens without squeezing names or widening the page.
- An ISBN in a book's file name is no longer part of its title and series; it is kept as the book's ISBN.

## 0.29 — 2026-11-01

### Features
- Specials and variant covers can be dropped onto a series page: specials stay out of the issue numbering, and variant covers are shown as a gallery and can be linked to an issue.
- Books: dropped files can be added as another format or an attachment of a book, with at most 3 formats per book.
- Metadata source per format: single issues go to ComicVine first, collected editions and manga volumes to the AI first, each switchable.
- Books are filled from the file name and the AI (author, title, series, number and more), never over your edits; author names written surname first are reordered when clear.
- Books series pages drop ComicVine controls, book cards list every format and attachment count, and OPDS offers books as EPUB only.

### Fixes
- The other format of a book no longer waits for ComicVine forever.

## 0.28 — 2026-11-01

### Features
- Every book lives in the Books library: evident books are proposed for Books in the Dump, and a Diagnostics action moves books filed elsewhere by older versions.
- Books and Artbooks have a single format, Book; comic formats are refused there.
- New "Story Arc" format for comics, set only by the file name or by hand, with a companion text file listing its issues.
- Books never go to ComicVine, and Statistics shows every library kind with reading and recent additions.

### Fixes
- Statistics count files of all libraries correctly, and an EPUB with its PDF edition always goes to Books.

## 0.27 — 2026-11-01

### Fixes
- Dump frame edits change exactly the files the frame shows, and a new file follows only its own frame.
- Replacing and converting files record the new file at once and roll back fully if interrupted; leftover staged files are listed for review.
- Queued Dump changes, ComicInfo.xml writes and AI answers are dropped if their file changed meanwhile; interrupted destructive jobs wait for a checked retry.
- Long non-Latin names are shortened to fit the file system limit, moved books get a proper comic format, and the app refuses to run a second instance on the same data.

## 0.26 — 2026-11-01

### Features
- Reading plans can be recalculated by the AI from what the library holds now, showing what changed; reading progress is never touched.

### Fixes
- File moves never overwrite a file, even when two moves happen at once, and undoing a failed move is safe.
- Trash: a trashed Dump file cannot be accepted, multi-file trash moves are saved per file, double trash requests are handled, and the trash folder setting is validated.
- Duplicates: single-group removal uses the same protective checks as bulk delete.
- The application log records every trash, restore, delete, replace and Dump accept; dialogs fit phone screens.

## 0.25 — 2026-10-31

### Fixes
- Dump edits and trash no longer fail while long jobs run: jobs lock the Dump only to save results, and your changes are queued and saved in order when needed.

## 0.24 — 2026-10-31

### Features
- Admins can delete a tag from the Tags page; deleted tags are not brought back by scans, ComicVine or the AI unless allowed again.
- Duplicates: "Select all" ticks every copy but the best, and "Delete selected" trashes them in one go after a confirmation.
- The Dump list is paged, and finished series show "New" when new volumes arrive.

### Fixes
- The Dump list is fast during large copies and no longer blocks the database.
- Scans and the folder watcher skip files still being copied.
- The collected-issues job retries when the database is busy.

## 0.23 — 2026-10-31

### Fixes
- Changing a comic's series name in the editor moves it out of a series that was renamed by hand.

## 0.22 — 2026-10-31

### Features
- AI providers have a priority order, and work moves to the next provider when one fails (connection, key, rate limit, server error or repeated bad answers).
- AI usage and cost: every AI call is counted with its tokens per provider and model, with prices typed per provider or read from the public Azure price list.

## 0.21 — 2026-10-31

### Features
- AI providers can be switched off without removing them.

## 0.20 — 2026-10-31

### Fixes
- Dump: single issues are no longer proposed as collected editions just because the library already has a series of that name made of them; a file's own format evidence now wins.

## 0.19 — 2026-10-31

### Fixes
- Dump: files are grouped by their proposed series, library and language instead of by masked file names, so volumes with different subtitles or tags join their series, while different runs and languages stay apart.

## 0.18 — 2026-10-31

### Fixes
- Long series names wrap in text fields and the reader's top bar instead of needing sideways scrolling.

## 0.17 — 2026-10-31

### Fixes
- Accepting from the Dump no longer fails with "database is locked" while the AI writes a description.
- Follow-up jobs after a burst of accepts are queued again when queueing fails.

## 0.16 — 2026-10-30

### Features
- Library folder cleanup: a preview and removal of junk files from macOS and Windows, leftover working files and empty folders, optionally daily.
- A new device key shows the OPDS and KOReader Sync settings to enter, with copy buttons and steps.

### Fixes
- More job names are translated in the Polish UI.

## 0.15 — 2026-10-30

### Features
- Tidy up folders: a preview of library files whose folder no longer matches the folder template, then a job that moves them with their sidecars.
- E-book names in the Anna's Archive style give the title, author and year; bracketed tags are removed, "_" written for ":" is restored, and names with mis-encoded Polish letters are repaired.

### Fixes
- Partial copies left by a restart during a ComicInfo.xml write or CBZ conversion are removed at the next start.
- Trashing or moving the last file of a folder no longer leaves the empty folder behind.
- File names with "_" for an apostrophe or a colon give proper series names, and ComicVine series names are tidied.

## 0.14 — 2026-10-30

### Features
- Publisher, series and universe fields offer a pick list of existing values while still allowing new ones.
- A device key can be limited to EPUB books for e-paper readers using OPDS.
- Reading progress sync with e-paper readers through the KOReader Sync API.
- ComicInfo.xml is no longer written into Dump files by default; "Write ComicInfo.xml now" writes it on request.

## 0.13 — 2026-10-30

### Features
- Merge publishers: several names of one publisher become one, files move into its folder, and the other names are remembered as aliases.

## 0.12 — 2026-10-30

### Features
- New comics combine ComicVine and the AI: ComicVine lists candidate series, the AI picks the right one or none, and writes the description from ComicVine's facts.
- AI work runs beside other background work instead of holding it up.

### Fixes
- The original file date is no longer guessed for files the app rewrote after import.

## 0.11 — 2026-10-30

### Features
- New comics get their data from the file name first, then the AI; ComicVine runs only on request by default.
- "Fill in new comics with AI" fills empty fields of new comics and manga, never changing your edits or unsure answers.
- "Description from AI" is the first choice on comic and series pages.

## 0.10 — 2026-10-30

### Features
- Duplicates and Dump comparisons show each file's original date and mark the newer one.
- Libraries open sorted by release date, newest first.

### Fixes
- A collected edition is no longer matched to a single issue of a series from another decade.
- Two collected-edition lines matched to one ComicVine series with the same volume number become separate series.

## 0.09 — 2026-10-30

### Features
- The largest upload is a setting (20 GB by default), and uploads that would leave too little free disk space are refused.

### Fixes
- A file over the limit is refused before it is sent.

## 0.08 — 2026-10-30

### Fixes
- An unnumbered collected edition with the same name as one in a series but from another year becomes a series of its own.
- A download site's name outside brackets is no longer part of the series name and folder.

## 0.07 — 2026-10-30

### Features
- A series can hold the same volume in several languages, with a language filter, and "Next" skips volumes already read in another language.
- Clearer volume labels in the editor and on series cards.
- "Accept" in the Dump waits 5 seconds with an Undo before anything is moved; the Dump says when a file joins a collection already in the library.
- Admin → Version history shows what changed in each version.
- Missing volumes appear as grey placeholders on the series page, with a search link.
- Reading plans: the AI draws a reading order for a universe as a map of covers with eras, side paths and missing books.

### Fixes
- An omnibus joins the series of its TPBs after a ComicVine match.
- An accepted Dump file moves exactly where it was accepted, even if later edits or a backup restore happen meanwhile.
- Job lanes survive failures outside a job, and Dump trash and edits can no longer race with an accept.

## 0.06 — 2026-10-29

### Features
- Accepting files in the Dump is instant: accepts run beside other background work, and failed moves come back with the reason.
- A burst of accepts starts the follow-up work only once.

## 0.05 — 2026-10-29

### Features
- A "Now reading" API with a cover endpoint for dashboards, e-paper screens or Home Assistant, using a device key and never waking the disks.
- "Download to browser" works for EPUB and PDF books, including offline reading.
- Dump recognises a comic already in the library even when the library copy changed, by original checksum or identical pages, and offers keep, replace or both.
- Duplicates gain a "Same pages" group, and the comic page shows the original checksum when the file changed.

### Fixes
- A ComicInfo.xml written under the app's old name is recognised as its own.
- The EPUB reader shows the book's own title with its series below.

## 0.04 — 2026-10-29

### Features
- RealComics is renamed RealLibrary, with a new library kind "Books" for EPUB, PDF, MOBI/AZW/AZW3 and FB2 (metadata and cover from the file), more e-book formats (KEPUB, PRC/PDB, FB2.ZIP, DJVU, DOCX, ODT, HTML, TXT, RTF) and an EPUB reader in the browser.
- One book, several files: other formats and attachments of a book are shown as one book, linked automatically or by hand.
- Dump: files of one series that differ only by number are shown as one frame and settle together; uploads say what kind of file they are; manga volumes become their own format.
- Libraries can be switched off and reordered, each kind has its own sidebar icon, and the app keeps under ComicVine's hourly limit with an automatic pause.
- The comic editor edits everything the page shows, including creators and library; tags show a compact front line with universe, main characters and writer; coverage of collected editions can be edited.
- More AI help: longer descriptions, per-field AI buttons, AI corrections of review proposals, and writer and artist fills; uploads are for administrators only and password changes sign out other devices.

### Fixes
- Safer file handling: interrupted rescans resume, the trash never reuses a known name, accepts and moves onto taken paths get a new name, renamed files are re-attached, and files cannot be moved into a library that cannot hold them.
- ComicVine matching keeps new volumes with the edition their series is linked to, manga volumes find their own entries, and a comic's description is no longer copied from its series.
- CBR files are read with bsdtar in one pass, archive jobs wait for files still being copied, and many smaller scan, upload, backup and HTTPS port fixes.
- Books: covers, attachments, the folder watcher and "Replace file" work properly for e-books; library counts count a book once.
- Text-only local AI models work without the cover, and manga series list volumes in one numbering.

## 0.03 — 2026-10-27

- Manga read right to left again, also while waiting in the Dump; a direction set by hand is kept.
- The series page names the author under the title, and manga take their author from ComicVine.
- New manga volumes are tracked weekly through ComicVine and shown on a "New volumes" shelf.
- "Allow spoilers" shows a few inside pages as a small gallery on comic and series pages.
- Covers and page previews can live on their own disk, and moving them runs as a safe, resumable job.
- Local AI server addresses without a path work, and several ComicVine, ChatGPT sign-in and download fixes.

## 0.02 — 2026-10-27

- Several AI providers at once (local OpenAI-compatible server, Anthropic, OpenAI, experimental ChatGPT subscription sign-in), "AI assist" for reviewing suggested metadata, AI descriptions, and bulk fills reviewed in Admin → Updates before they are saved.
- Reading: "Download to browser" for offline reading with queued progress, an OPDS 1.2 catalog with page streaming and per-device keys, reading lists from ComicVine story arcs, new Home shelves, and a reader cache on a separate disk with a size limit.
- Library tools: series runs told apart by start year and writer, bulk edit, series editing, tags with defaults from series names and suggestions, a series coverage map, artbooks as a new library type, and automatic language detection.
- Files: CBR/CB7/CBT to CBZ conversion verified page by page, optional ComicInfo.xml writing, file replacement with a better version, checksums to block identical imports, restore keeping the same id, and a cleanup of missing files and the database.
- Administration: Diagnostics with health checks, disk access counts and a live log viewer, HTTPS with own or self-signed certificates, password reset over the command line, configurable Dump and trash locations, a new icon and safe job retries.
- Minimally destructive by default, plus many fixes from a first audit: no silent failures, protected manual edits, safer moves and conversions, fewer disk reads, and better handling on phones.

## 0.01 — 2026-10-26

First release.

### Library and organizing
- Multiple libraries, each switched to comics or manga (manga reads right to left).
- Dump inbox: the app proposes publisher, series, number, format and destination folder, and files move into the library only after the user accepts the proposal.
- Destination `{publisher}/{series}/`; files keep their original names, template renaming is opt-in.
- Upload from the browser into the Dump; supported files: CBZ/ZIP, CBR/RAR (incl. RAR5), CB7/7Z, CBT/TAR, PDF, EPUB (basic).
- Series grouping by normalized name, reading order and format detection (issue, one-shot, TPB, omnibus; manga chapter and volume).

### Metadata
- Files first: ComicInfo.xml and file and folder names, then ComicVine (tags, description, creators), with automatic and manual matching.
- A sidecar file next to every comic restores metadata after a database loss; hand-edited fields are locked against scans and ComicVine.
- Collected issues of TPBs and omnibuses read from the indicia page (PDF text or OCR).
- Covers extracted from the file, any page selectable as the cover; ComicVine check for new issues and gaps; configurable "Search on …" links.

### Reading
- Tablet reader: single page, double page, vertical scroll, swipe, tap zones, zoom, fullscreen, right to left, screen kept awake, installable as a PWA.
- Per-user progress, continue reading, next up, read/unread for comics and series, sorting and filters.

### Maintenance
- Duplicate detection with a decision per group, and a trash with restore and delayed permanent deletion.
- Backups of the database and settings, manual and automatic, with restore.
- Folder watching (inotify, or polling for network shares) and manual "Scan for changes"; hard-drive friendly scans and a reader cache on SSD.
- Files moved outside the app are re-attached by hash and keep their progress.

### App
- Accounts (the first one is admin) and an admin panel for ComicVine, users, libraries, naming, search links, backups, jobs and system info.
- Light and dark theme; English UI with a Polish translation; the version number in the footer.
- Docker image and docker-compose with an example environment file.
