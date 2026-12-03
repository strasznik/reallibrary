// checks src/whatsNew.ts ("What's new" after an update): when the dialog opens by itself, and the bold lead of each
// change note, on every line of HISTORY.md and HISTORY.pl.md.
// Run: node scripts/test-whats-new.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { headline, opensByItself, splitLead } from "../src/whatsNew.ts";

// --- when it opens by itself
assert.equal(opensByItself(undefined), false);
assert.equal(opensByItself({ user: { id: 1 }, whats_new: false }), false);
assert.equal(opensByItself({ user: null, whats_new: true }), false); // signed out (the login page footer)
assert.equal(opensByItself({ user: { id: 1 }, whats_new: true }), true);
assert.equal(opensByItself({ user: { id: 1 }, whats_new: true, tour_pending: true }), false); // the tour first
assert.equal(opensByItself({ user: { id: 1 }, whats_new: true, setup_pending: true }), false);
assert.equal(opensByItself({ user: { id: 1 } }), false); // an older server without the field

// --- the lead
assert.deepEqual(splitLead("Saved views: keep a layout under a name. They show as chips."), [
  "Saved views:",
  "keep a layout under a name. They show as chips.",
]);
// brackets, quotes and code spans are not cut inside
assert.deepEqual(splitLead('New setting "Fetch: pages" (on by default: yes): the server fetches one page and its pictures.'), [
  'New setting "Fetch: pages" (on by default: yes):',
  "the server fetches one page and its pictures.",
]);
assert.deepEqual(splitLead("Make a copy (book page; admins). The PDF is never changed, nor is anything else."), [
  "Make a copy (book page; admins).",
  "The PDF is never changed, nor is anything else.",
]);
assert.equal(splitLead("Run `a: b` first: then the rest of the line follows here.")[0], "Run `a: b` first:");
assert.equal(splitLead("Nowe ustawienie „Pobieraj: strony” (domyślnie włączone): serwer pobiera tę jedną stronę.")[0],
  "Nowe ustawienie „Pobieraj: strony” (domyślnie włączone):");
// abbreviations and version numbers do not end a sentence
assert.equal(splitLead("Proposed from the search, e.g. Night Owl. Then the rest of it follows.")[0],
  "Proposed from the search, e.g. Night Owl.");
assert.equal(splitLead("Nazwa z wyszukiwania, np. Night Owl. Potem reszta zdania i jeszcze trochę.")[0],
  "Nazwa z wyszukiwania, np. Night Owl.");
assert.equal(splitLead("Updated to 1.3 and Vite 8.4 today. Nothing else changes in this line.")[0],
  "Updated to 1.3 and Vite 8.4 today.");
// one short sentence: all lead; a long one without a place to cut: no lead
assert.deepEqual(splitLead("The audiobook page keeps a gap between the description and the chapter list."), [
  "The audiobook page keeps a gap between the description and the chapter list.",
  "",
]);
const long = "A very long sentence " + "that goes on and on ".repeat(12) + "and ends here.";
assert.deepEqual(splitLead(long), ["", long]);
// a lead that is most of the line: no cut
assert.deepEqual(splitLead("Licence: GPL-3.0-or-later."), ["Licence:", "GPL-3.0-or-later."]);

// --- every real change note: the parts give the text back, a lead is never most of a long line
for (const name of ["../../HISTORY.md", "../../HISTORY.pl.md"]) {
  const lines = readFileSync(new URL(name, import.meta.url), "utf8")
    .split("\n")
    .filter((l) => l.startsWith("- "))
    .map((l) => l.slice(2).trim());
  assert.ok(lines.length > 50, name);
  let withLead = 0;
  for (const text of lines) {
    const [lead, rest] = splitLead(text);
    assert.equal([lead, rest].filter(Boolean).join(" "), text, text.slice(0, 80));
    if (lead && rest) {
      withLead++;
      assert.ok(/[.:]$/.test(lead), lead);
      assert.ok(lead.length <= 0.8 * text.length, lead);
      // never inside brackets or quotes
      assert.equal((lead.match(/\(/g) ?? []).length, (lead.match(/\)/g) ?? []).length, lead);
      assert.equal((lead.match(/"/g) ?? []).length % 2, 0, lead);
      assert.equal((lead.match(/„/g) ?? []).length, (lead.match(/”/g) ?? []).length, lead);
    }
  }
  assert.ok(withLead > lines.length / 3, `${name}: ${withLead} of ${lines.length} lines have a lead`);
}

console.log("whats-new: ok");

// --- the headline (one bold line per note, a tap unfolds the rest)
assert.deepEqual(headline("Saved views: keep a layout under a name."), { head: "Saved views:", body: "keep a layout under a name." });
assert.deepEqual(headline("Short note without a cut"), { head: "Short note without a cut", body: "" });
{
  const long = "word ".repeat(60).trim();
  const h = headline(long);
  assert.ok(h.head.endsWith("…") && h.head.length <= 101, h.head);
  assert.equal(h.body, long);
}
console.log("headline: ok");
