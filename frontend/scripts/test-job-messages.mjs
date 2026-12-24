// 0.74: checks src/jobMessages.ts. Run: node scripts/test-job-messages.mjs
import assert from "node:assert/strict";
import { pl } from "../src/locales/pl.ts";
import { JOB_MESSAGE_PATTERNS, jobMessage } from "../src/jobMessages.ts";
import { pickForm } from "../src/plural.ts";
import { serverPattern } from "../src/serverMessages.ts";

const fill = (text, params) => (params ? text.replace(/\{(\w+)\}/g, (m, k) => (params[k] != null ? String(params[k]) : m)) : text);
// as i18n.t: an entry with plural forms read with a number {n} picks its form
const tPl = (text, params) => {
  let out = pl[text] ?? text;
  if (typeof params?.n === "number" && out.includes("|")) out = pickForm(out, params.n);
  return fill(out, params);
};
const en = (text, params) => fill(text, params);

// every pattern has its Polish, with the same placeholders
for (const p of JOB_MESSAGE_PATTERNS) {
  assert.ok(p in pl, `no Polish for "${p}"`);
  // every plural form holds the same placeholders
  for (const form of pl[p].split("|"))
    assert.deepEqual([...new Set([...form.matchAll(/\{\w+\}/g)].map(String))].sort(), [...new Set([...p.matchAll(/\{\w+\}/g)].map(String))].sort(), p);
}
// the messages of user-started jobs (backend/app/jobs.py)
assert.equal(jobMessage("Files: 50, new/changed: 9, missing: 0, errors: 1", tPl), "Pliki: 50, nowe lub zmienione: 9, brakujące: 0, błędy: 1");
assert.equal(jobMessage("Processed: 3, missing: 0", tPl), "Przetworzone: 3, brakujące: 0");
assert.equal(jobMessage("Processed: 3, missing: 0. Database busy; 2 paths queued again", tPl), "Przetworzone: 3, brakujące: 0. Baza zajęta; ścieżki ponownie w kolejce: 2");
assert.equal(jobMessage("Proposals: 812", tPl), "Propozycje: 812");
assert.equal(jobMessage("Moved 4", tPl), "Przeniesione: 4");
assert.equal(jobMessage("Moved 4, errors: 1", tPl), "Przeniesione: 4, błędy: 1");
assert.equal(jobMessage("New duplicate groups: 0", tPl), "Nowe grupy duplikatów: 0");
assert.equal(jobMessage("New tag suggestions: 0", tPl), "Nowe propozycje tagów: 0");
assert.equal(jobMessage("Found 3 of 10 books, filled 2", tPl), "Znalezione książki: 3 z 10, uzupełnione: 2");
assert.equal(jobMessage("Filled 5 of 7 (2 with ComicVine facts), AI unsure about 1, 1 failed", tPl),
  "Uzupełnione: 5 z 7 (z danymi z ComicVine: 2), AI niepewne: 1, nieudane: 1");
assert.equal(jobMessage("Filled 1 of 1, ComicVine after the AI: 1 of 2 matched", tPl), "Uzupełnione: 1 z 1, ComicVine po AI: dopasowane 1 z 2");
assert.equal(jobMessage("Built previews for 17 comics", tPl), "Zbudowane podglądy, komiksy: 17");
assert.equal(jobMessage("Read the page size of 17 comic(s)", tPl), "Odczytany rozmiar stron, komiksy: 17");
// 0.77: the skipped libraries are translated too; a part nobody knows stays as it is; English stays English
assert.equal(jobMessage("Files: 2, new/changed: 0, missing: 0, errors: 0. Skipped (the disk is not there or the folder is empty): Manga", tPl),
  "Pliki: 2, nowe lub zmienione: 0, brakujące: 0, błędy: 0. Pominięte (brak dysku albo pusty folder): Manga");
assert.equal(jobMessage("Built previews for 17 comics. Left for later, the disk of the library is not there: Manga", tPl),
  "Zbudowane podglądy, komiksy: 17. Zostawione na później, nie ma dysku biblioteki: Manga");
assert.equal(jobMessage("Files: 2, new/changed: 0, missing: 0, errors: 0. Zqx unknown tail", tPl),
  "Pliki: 2, nowe lub zmienione: 0, brakujące: 0, błędy: 0. Zqx unknown tail");
assert.equal(jobMessage("Files: 50, new/changed: 9, missing: 0, errors: 1", en), "Files: 50, new/changed: 9, missing: 0, errors: 1");
assert.equal(jobMessage("Something else entirely", tPl), "Something else entirely");
// a whole known text (no numbers) still goes through t()
const known = Object.keys(pl).find((k) => k === "Nothing to fill in.");
if (known) assert.equal(jobMessage(known, tPl), pl[known]);
// 0.77: results that came through in English, the scan's copies, text parts, nested pieces
assert.equal(jobMessage("Files: 69, new/changed: 0, missing: 0, errors: 0. 3 file(s) still being copied", tPl),
  "Pliki: 69, nowe lub zmienione: 0, brakujące: 0, błędy: 0. 3 pliki jeszcze się kopiują");
assert.equal(jobMessage("Files: 9, new/changed: 1, missing: 0, errors: 0. 1 file(s) still being copied", tPl),
  "Pliki: 9, nowe lub zmienione: 1, brakujące: 0, błędy: 0. 1 plik jeszcze się kopiuje");
assert.equal(jobMessage("Files: 9, new/changed: 1, missing: 0, errors: 0. 12 file(s) still being copied", tPl),
  "Pliki: 9, nowe lub zmienione: 1, brakujące: 0, błędy: 0. 12 plików jeszcze się kopiuje");
// audiobooks, courses and podcasts are whole folders: added ones and ones still being copied, per kind
assert.equal(jobMessage("Files: 3, new/changed: 0, missing: 0, errors: 0. Audiobooks new/changed: 2. 1 audiobook(s) still being copied", tPl),
  "Pliki: 3, nowe lub zmienione: 0, brakujące: 0, błędy: 0. Audiobooki nowe lub zmienione: 2. 1 audiobook jeszcze się kopiuje");
assert.equal(jobMessage("Files: 0, new/changed: 0, missing: 0, errors: 0. 2 video course(s) still being copied. 5 podcast(s) still being copied", tPl),
  "Pliki: 0, nowe lub zmienione: 0, brakujące: 0, błędy: 0. 2 kursy wideo jeszcze się kopiują. 5 podcastów jeszcze się kopiuje");
assert.equal(jobMessage("Detected 0 of 0", tPl), "Wykryte: 0 z 0");
assert.equal(jobMessage("Book names: 4 books asked, 2 got a name from the AI (1 in the Dump, 1 renamed in the library), 1 failed", tPl),
  "Nazwy książek: zapytano o książki: 4, nazwa od AI: 2 (w Dumpie: 1, przemianowane w bibliotece: 1), nieudane: 1");
assert.equal(jobMessage("Dump book types: 3 books asked, 2 got a type from the AI, 1 without a fitting type", tPl),
  "Typy książek w Dumpie: zapytano o książki: 3, typ od AI: 2, bez pasującego typu: 1");
assert.equal(jobMessage("Run check of Dump frames: 2 one run, 1 several runs, 0 unsure (of 3)", tPl),
  "Sprawdzenie runów ramek w Dumpie: jeden run: 2, kilka runów: 1, niepewne: 0 (z 3)");
// a text part is translated when it is a known sentence; the ComicVine switch text has its own entry
const off = "ComicVine is not used automatically (Admin → Technical settings: “Use ComicVine automatically”)";
assert.equal(jobMessage(`Not run: ${off}`, tPl), `Nie uruchomiono: ${pl[off]}`);
// a stop message holding pieces translated already (they are put back inside it)
assert.equal(jobMessage("Stopped after 3 AI errors in a row: timeout (filled 2, 1 failed)", tPl),
  "Zatrzymano po 3 błędach AI z rzędu: timeout (uzupełnione: 2, nieudane: 1)");
assert.equal(jobMessage("Sent to Kindle: Zorvex (1.5 MB)", tPl), "Wysłane na Kindle: Zorvex (1.5 MB)");
assert.equal(jobMessage("Paused for another AI job; continues after it. 2 filled", tPl).startsWith("Wstrzymane na rzecz innego zadania AI"), true);
// the failed items of the Dump ZIP job, reasons joined with "; ": each part translated
assert.equal(jobMessage("The ZIP is password-protected; Not enough free space on the disk to unpack it (10 GB always stay free)", tPl),
  "ZIP jest zabezpieczony hasłem; Za mało miejsca na dysku, by go rozpakować (10 GB zawsze zostaje wolne)");
assert.equal(jobMessage("The ZIP is password-protected; zq unknown reason", tPl), "ZIP jest zabezpieczony hasłem; zq unknown reason");
assert.equal(jobMessage("Unpacked: 2, not unpacked: 1", en), "Unpacked: 2, not unpacked: 1");
// the publisher names pass also counts the unclear names (a place only, a series name)
assert.equal(jobMessage("Publisher names: 3 names made one on 4 books and 1 Dump proposals, 0 merges, 1 locked names and 2 unclear names to review in Admin -> Tools -> Publisher names", tPl),
  "Nazwy wydawców: ujednolicone nazwy: 3, w książkach: 4, w propozycjach Dumpa: 1, scalenia do zatwierdzenia: 0, zablokowane nazwy: 1, niejasne nazwy do przejrzenia w Admin → Narzędzia → Nazwy wydawców: 2");
// 0.90: "Stop" on a media-lane job, and the best-source subtitle count
assert.equal(jobMessage("Stopped by you (Video thumbnails: 2 made, 0 failed (placeholder kept), 1 course(s))", tPl),
  "Zatrzymane przez Ciebie (Miniatury filmów: zrobione 2, nieudane 0 (została zastępcza okładka), kursy: 1)");
assert.ok(jobMessage("Subtitles: 1 extracted from the files, 1 made by Whisper, 0 skipped (they have subtitles), 0 kept (your own files), 0 without speech, 0 failed; 1 from YouTube (the author's subtitles)", tPl)
  .endsWith("; 1 z YouTube (napisy autora)"));
// places of the admin panel: today's names, also in results stored when they were called otherwise
assert.equal(jobMessage("Found writers for 3 of 9 — review them in Admin → Gaps after updates", tPl),
  "Znalezieni scenarzyści: 3 z 9 — przejrzyj ich w Admin → Braki po aktualizacji");
assert.equal(jobMessage("Found writers for 3 of 9 — review them in Admin → Updates", en),
  "Found writers for 3 of 9 — review them in Admin → Gaps after updates");
assert.equal(jobMessage("Found 2 groups of duplicate tags in 90 tags (1 AI calls) — review them in Admin → Updates", tPl),
  "Grupy zduplikowanych tagów: 2 (sprawdzone tagi: 90, zapytania do AI: 1) — przejrzyj je w Admin → Narzędzia");
assert.equal(jobMessage("Not run: series descriptions are stopped (Admin → Jobs → Series descriptions)", tPl),
  "Nie uruchomiono: opisy serii są zatrzymane (Admin → Narzędzia → Opisy serii)");
// a reason that is a server message with a name or a code in it, alone, inside a result and in a list of failed items
const reasonText = (text) => serverPattern(text, tPl) ?? tPl(text);
assert.equal(jobMessage("Stopped: Anthropic error 500", tPl, reasonText), "Zatrzymano: Błąd Anthropic 500");
assert.equal(jobMessage("The file is missing: /library/Zorvex 1.cbz; Corrupt ZIP archive: File is not a zip file", tPl, reasonText),
  "Brakuje pliku: /library/Zorvex 1.cbz; Uszkodzone archiwum ZIP: File is not a zip file");
console.log("job messages: ok");
