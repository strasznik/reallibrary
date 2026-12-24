// Checks src/serverMessages.ts (server messages with a path, an address or a reason inside, translated
// as a whole). Run: node scripts/test-server-messages.mjs
import assert from "node:assert/strict";
import { pl } from "../src/locales/pl.ts";
import { SERVER_MESSAGE_PATTERNS, serverPattern } from "../src/serverMessages.ts";

const fill = (text, params) => (params ? text.replace(/\{(\w+)\}/g, (m, k) => (params[k] != null ? String(params[k]) : m)) : text);
const tPl = (text, params) => fill(pl[text] ?? text, params);
const en = (text, params) => fill(text, params);
const placeholders = (s) => [...new Set([...s.matchAll(/\{\w+\}/g)].map(String))].sort();

// every pattern has its Polish, with the same placeholders
for (const p of SERVER_MESSAGE_PATTERNS) {
  assert.ok(p in pl, `no Polish for "${p}"`);
  assert.deepEqual(placeholders(pl[p]), placeholders(p), p);
}

// backend/app/services/setup.py (Finish and the folder check)
assert.equal(serverPattern("Cannot create /library/Comics: Permission denied", tPl), "Nie można utworzyć /library/Comics: Brak uprawnień");
assert.equal(serverPattern("The app cannot write to /library/Manga: check PUID/PGID or the folder's owner", tPl),
  "Aplikacja nie może zapisywać w /library/Manga: sprawdź PUID/PGID albo właściciela folderu");
assert.equal(serverPattern('Folders overlap: "Comics" (/library/Comics) and "Dump" (/library/Comics/Dump)', tPl),
  "Foldery nakładają się: „Comics” (/library/Comics) i „Dump” (/library/Comics/Dump)");
assert.equal(serverPattern('The trash folder overlaps "Books" (/library/Books)', tPl), "Folder kosza nakłada się na „Books” (/library/Books)");
assert.equal(serverPattern("Dump: use an absolute path (e.g. /library/Comics)", tPl), "Dump: podaj ścieżkę bezwzględną (np. /library/Komiksy)");
assert.equal(serverPattern("Cannot read the trash folder: [Errno 13] Permission denied: '/x'", tPl),
  "Nie można odczytać folderu kosza: [Errno 13] Permission denied: '/x'"); // an unknown reason stays as it is
// a restore, of any kind, whose files somebody deleted from the trash folder; a row that is gone
assert.equal(serverPattern("No longer in the trash: /trash/2026-01-02/Some Podcast", tPl), "Nie ma już tego w koszu: /trash/2026-01-02/Some Podcast");
assert.equal(serverPattern("File is no longer in the trash: /trash/a.cbz", tPl), "Pliku nie ma już w koszu: /trash/a.cbz");
for (const s of ["The record is gone", "The variant cover's record is gone", "Already hidden"]) assert.notEqual(tPl(s), s);
// the AI and web search tests: an address with ":" in it, a reason with ": " in it
assert.equal(serverPattern("Cannot reach http://192.0.2.5:11434/v1: [Errno 111] Connection refused", tPl),
  "Brak połączenia z http://192.0.2.5:11434/v1: [Errno 111] Connection refused");
assert.equal(serverPattern("Cannot reach SearXNG (ConnectError)", tPl), "Brak połączenia z SearXNG (ConnectError)");
assert.equal(serverPattern("SearXNG answered with HTTP 502", tPl), "SearXNG odpowiedział kodem HTTP 502");
assert.equal(serverPattern("SearXNG did not answer with JSON (is the address the SearXNG page, with the JSON format on?)", tPl),
  "SearXNG nie odpowiedział w formacie JSON (czy to adres strony SearXNG z włączonym formatem JSON?)");
assert.equal(serverPattern("Brave Search: rate limit or quota reached — try again later", tPl), "Brave Search: osiągnięto limit zapytań lub wykorzystano pulę — spróbuj później");
assert.equal(serverPattern("AI server error 500", tPl), "Błąd serwera AI 500");
// a library move: a copy that changed kind, its reason a known sentence; a stop with a known reason
assert.equal(serverPattern("Its old copy in the new folder (another kind of entry) cannot be removed: A folder this move made is not empty: it stays", tPl),
  "Jego starej kopii w nowym folderze (innego rodzaju) nie da się usunąć: Folder utworzony przez to przenoszenie nie jest pusty: zostaje");
assert.equal(serverPattern("Stopped: files the library lists lie in folders a move leaves behind; measure again to see them", tPl),
  "Zatrzymano: pliki znane bibliotece leżą w folderach, których przenoszenie nie zabiera; zmierz ponownie, by je zobaczyć");
// libraries, files, web pages and outside services
assert.equal(serverPattern('Path overlaps library "Comics" (/library/Comics)', tPl), "Ścieżka nakłada się na bibliotekę „Comics” (/library/Comics)");
assert.equal(serverPattern('The trash folder overlaps library "Books" (/library/Books)', tPl), "Folder kosza nakłada się na bibliotekę „Books” (/library/Books)");
assert.equal(serverPattern("RAR extraction failed: 01.jpg came out with 10 of 20 bytes", tPl), "Nie udało się rozpakować RAR: 01.jpg ma 10 z 20 bajtów");
assert.equal(serverPattern("RAR extraction failed: no listing to match the members by content", tPl),
  "Nie udało się rozpakować RAR: no listing to match the members by content");
assert.equal(serverPattern("The site answered HTTP 403", tPl), "Strona odpowiedziała kodem HTTP 403");
assert.equal(serverPattern("Google Books refused the request (HTTP 429)", tPl), "Google Books: zapytanie odrzucone (HTTP 429)");
assert.equal(serverPattern("http://192.0.2.5:1234/models did not return a model list", tPl), "http://192.0.2.5:1234/models nie zwrócił listy modeli");
// English stays the message itself; a message no pattern matches as a whole is left to serverText
assert.equal(serverPattern("Cannot create /library/Comics: Permission denied", en), "Cannot create /library/Comics: Permission denied");
assert.equal(serverPattern("Cannot reach http://h:1/v1: x", en), "Cannot reach http://h:1/v1: x");
assert.equal(serverPattern("Something else entirely", tPl), null);
assert.equal(serverPattern("Please Cannot create /x: y", tPl), null);
// the whole sentences the wizard shows are plain entries
assert.equal(pl["Use an absolute path (e.g. /library/Comics)"], "Podaj ścieżkę bezwzględną (np. /library/Komiksy)");
console.log("server messages: ok");
