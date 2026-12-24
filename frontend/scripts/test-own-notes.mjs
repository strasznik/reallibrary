// checks src/ownNotes.ts (the user's own notes: relative links, levels, drafts).
// Run: node scripts/test-own-notes.mjs
import assert from "node:assert/strict";

const o = await import("../src/ownNotes.ts");

// the folder names come from the server (the install language); these checks use a Polish install's names, and the
// English ones where it matters that only this install's folders count
const dirs = { images: "Obrazy", files: "Pliki" };
const en = { images: "Images", files: "Files" };

// levels: query strings and keys
assert.equal(o.levelQuery({ kind: "series", id: 3 }), "");
assert.equal(o.levelQuery({ kind: "video", id: 1, chapter: "" }), "?chapter=");
assert.equal(o.levelQuery({ kind: "video", id: 1, chapter: "01 Intro" }), "?chapter=01+Intro");
assert.equal(o.levelQuery({ kind: "video", id: 1, lesson: "a/b.mp4", chapter: "a" }), "?lesson=a%2Fb.mp4");
assert.equal(o.levelQuery({ kind: "comic", id: 2 }, { name: "x.png", image: "true" }), "?name=x.png&image=true");
assert.notEqual(o.levelKey({ kind: "video", id: 1, chapter: "" }), o.levelKey({ kind: "video", id: 1 }));

// the level's address
const base = o.levelBase("/api/own/video/1/file/", "Lekcje/01 Intro/02 Hello");
assert.equal(base, "/api/own/video/1/file/Lekcje/01%20Intro/02%20Hello/");
assert.equal(o.levelBase("/api/own/series/4/file/", ""), "/api/own/series/4/file/");

// relative links and pictures point at the app while editing, and come back relative when saved
const stored = "# T\n\n![shot](Obrazy/2026-11-19-101010-abc123.png)\n\n[pdf](Pliki/a%20b.pdf) [web](https://example.com) [top](#x)";
const shown = o.toEditor(stored, base, dirs);
assert.match(shown, /!\[shot\]\(\/api\/own\/video\/1\/file\/Lekcje\/01%20Intro\/02%20Hello\/Obrazy\/2026-11-19-101010-abc123\.png\)/);
assert.match(shown, /\[pdf\]\(\/api\/own\/video\/1\/file\/Lekcje\/01%20Intro\/02%20Hello\/Pliki\/a%20b\.pdf\)/);
assert.match(shown, /\[web\]\(https:\/\/example\.com\)/);
assert.match(shown, /\[top\]\(#x\)/);
assert.equal(o.fromEditor(shown, base), stored);
// a hand-written "<Obrazy/a b.png>" is read, and saved encoded (still relative)
assert.equal(o.fromEditor(o.toEditor("![x](<Obrazy/a b.png>)", base, dirs), base), "![x](Obrazy/a%20b.png)");
// another level's address is left alone
assert.equal(o.fromEditor("![x](/api/own/video/1/file/Obrazy/y.png)", base), "![x](/api/own/video/1/file/Obrazy/y.png)");
assert.equal(o.isRelative("mailto:a@b.c"), false);
assert.equal(o.isRelative("/api/x"), false);
assert.equal(o.isRelative("Obrazy/x.png"), true);

// drafts kept in the browser: applied when written over the version still there, else a conflict to decide
assert.deepEqual(o.pickStart("a", "v1", null), { text: "a", state: "clean" });
assert.deepEqual(o.pickStart("a", "v1", { text: "a", base: "v0", at: 1 }), { text: "a", state: "clean" });
assert.deepEqual(o.pickStart("a", "v1", { text: "b", base: "v1", at: 1 }), { text: "b", state: "apply" });
assert.deepEqual(o.pickStart("a", "v2", { text: "b", base: "v1", at: 1 }), { text: "b", state: "conflict" });

// pasted pictures
assert.equal(o.imageExt({ type: "image/png", name: "image.png" }), ".png");
assert.equal(o.imageExt({ type: "", name: "Shot.JPEG" }), ".jpeg");
assert.equal(o.imageExt({ type: "image/svg+xml", name: "x.svg" }), null);

for (const s of ["saved", "dirty", "saving", "error", "conflict", "offline"]) assert.ok(o.saveLabel(s));

// 0.90: code is never rewritten, and only the note's own files (Obrazy/, Pliki/) point at the app
const code = "```js\nhandlers[name](event, data)\n```\n\nInline `f](a, b)` and [q](a?b=1) [rel](notes.md) ![p](Obrazy/x.png)";
const codeShown = o.toEditor(code, base, dirs);
assert.ok(codeShown.includes("handlers[name](event, data)"));
assert.ok(codeShown.includes("`f](a, b)`"));
assert.ok(codeShown.includes("[q](a?b=1)") && codeShown.includes("[rel](notes.md)"));
assert.ok(codeShown.includes(`![p](${base}Obrazy/x.png)`));
assert.equal(o.fromEditor(codeShown, base), code);
// the editor's own Markdown of code holding the base is left alone too
const inCode = "`" + base + "Obrazy/x.png`\n\n~~~\n[a](" + base + "Pliki/a.pdf)\n~~~\n";
assert.equal(o.fromEditor(inCode, base), inCode);
// an unclosed fence or backtick: the rest is still prose for an unclosed backtick, code for an unclosed fence
assert.equal(o.toEditor("a ` b ![x](Obrazy/y.png)", base, dirs), `a \` b ![x](${base}Obrazy/y.png)`);
assert.equal(o.toEditor("```\n![x](Obrazy/y.png)", base, dirs), "```\n![x](Obrazy/y.png)");
assert.equal(o.isOwnFile("./Pliki/a.pdf", dirs), true);
assert.equal(o.isOwnFile("Plikiz/a.pdf", dirs), false);
// an English install: its own folders only (a "Pliki/" link there is an ordinary relative link)
assert.equal(o.isOwnFile("Images/a.png", en), true);
assert.equal(o.isOwnFile("./Files/a.pdf", en), true);
assert.equal(o.isOwnFile("Pliki/a.pdf", en), false);
assert.equal(o.toEditor("![x](Images/y.png) [p](Pliki/a.pdf)", base, en), `![x](${base}Images/y.png) [p](Pliki/a.pdf)`);

// 0.90: the editor keeps a note when its own Markdown says the same in another spelling
const same = [
  ["* a\n* b\n\n+ c", "- a\n- b\n\n- c"],
  ["| a | b |\n|:--|--:|\n| 1 | 2 |", "\n| a   | b   |\n| :--- | ---: |\n| 1   | 2   |\n"],
  ["Title\n=====\n\nSub\n---", "# Title\n\n## Sub"],
  ["snake_case and a_b_c", "snake\\_case and a\\_b\\_c"],
  ["__b__ _i_", "**b** *i*"],
  ["***\n\n___", "---\n\n---"],
  ["1) a\n1) b", "1. a\n2. b"],
  ["<https://e.com> https://f.com", "[https://e.com](https://e.com) [https://f.com](https://f.com)"],
  ["line\\\nbreak", "line  \nbreak"],
  ["Para\n* list", "Para\n\n- list"],
  ["## Head ##", "## Head"],
];
for (const [a, b] of same) assert.ok(o.sameNote(a, b), `same: ${JSON.stringify(a)}`);
const lost = [
  ["Text[^1]\n\n[^1]: footnote", "Text[^1](footnote)"],
  ["<b>raw</b> html", "&lt;b&gt;raw&lt;/b&gt; html"],
  ["- [ ] todo", "- todo"],
  ["| a |\n|---|\n| 1 |", "| a |\n| 1 |"],
];
for (const [a, b] of lost) assert.ok(!o.sameNote(a, b), `lost: ${JSON.stringify(a)}`);

// ... and through the editor's real extensions: tables and task lists are kept, footnotes and HTML are not
{
  const { getSchema } = await import("@tiptap/core");
  const { MarkdownManager } = await import("@tiptap/markdown");
  const { noteExtensions } = await import("../src/noteExtensions.ts");
  const exts = noteExtensions();
  const schema = getSchema(exts);
  const mm = new MarkdownManager({ extensions: exts });
  const round = (md) => mm.serialize(schema.nodeFromJSON(mm.parse(md)).toJSON());
  for (const md of ["| a | b |\n|---|---|\n| 1 | 2 |", "- [ ] todo\n- [x] done", "# T\n\n* a\n* b\n\nsnake_case",
    `![p](${base}Obrazy/x.png) [w](https://e.com/a?b=1&c=2)`, "```js\nhandlers[name](event, data)\n```"]) {
    assert.ok(o.sameNote(md, round(md)), `kept: ${JSON.stringify(md)} -> ${JSON.stringify(round(md))}`);
  }
  for (const md of ["Text[^1]\n\n[^1]: footnote", "<div>raw</div>"]) {
    assert.ok(!o.sameNote(md, round(md)), `warned: ${JSON.stringify(md)}`);
  }
}

// 0.90: "Open link" opens web addresses and the app's own files only
assert.equal(o.openableLink("https://e.com/x"), "https://e.com/x");
assert.equal(o.openableLink("HTTP://e.com"), "HTTP://e.com");
for (const kind of ["comic", "series", "video", "article", "watch_later"]) {
  const own = `/api/own/${kind}/3/file/Pliki/a.pdf`;
  assert.equal(o.openableLink(own), own);
}
for (const bad of ["javascript:alert(1)", "data:text/html,x", "/api/admin", "file:///etc/passwd", "", null]) {
  assert.equal(o.openableLink(bad), null, String(bad));
}

// 0.90: pictures of "Obrazy" the note no longer shows
const pics = [{ path: "Lekcje/01/Obrazy/a.png" }, { path: "Lekcje/01/Obrazy/b c.png" }, { path: "Lekcje/01/Obrazy/d.png" }];
const noteText = "![](Obrazy/a.png) ![x](Obrazy/b%20c.png)\n\n`![](Obrazy/d.png)`";
assert.deepEqual(o.unusedImages(noteText, pics, "Lekcje/01", dirs).map((p) => p.path), ["Lekcje/01/Obrazy/d.png"]);
assert.deepEqual(o.unusedImages("![](./Obrazy/a.png)", [{ path: "Obrazy/a.png" }], "", dirs).length, 0);
assert.deepEqual(o.unusedImages("![](Images/a.png)", [{ path: "Images/a.png" }, { path: "Images/b.png" }], "", en)
  .map((p) => p.path), ["Images/b.png"]);

// 0.90: the "My notes" page: links and the pasted address of an orphan's new home
assert.equal(o.notesLink({ kind: "series", entity_id: 3, orphan: false }), "/series/3");
assert.equal(o.notesLink({ kind: "comic", entity_id: 4, orphan: false }), "/comic/4");
assert.equal(o.notesLink({ kind: "video", entity_id: 5, orphan: false }), "/video/5");
assert.equal(o.notesLink({ kind: "orphan-series", entity_id: -1, orphan: true }), null);
assert.equal(o.orphanTarget("https://lib.example/series/123"), 123);
assert.equal(o.orphanTarget("/comic/45?tab=x"), 45);
assert.equal(o.orphanTarget(" 77 "), 77);
for (const bad of ["", "abc", "/series/", "0", "/series/12/edit"]) assert.equal(o.orphanTarget(bad), null, bad);

// 0.90: drafts after a save, keepalive size
assert.equal(o.draftAfterSave("a", "a", "v2"), null);
assert.deepEqual(o.draftAfterSave("ab", "a", "v2", 5), { text: "ab", base: "v2", at: 5 });
assert.equal(o.keepaliveFits("x".repeat(o.KEEPALIVE_MAX)), true);
assert.equal(o.keepaliveFits("ż".repeat(o.KEEPALIVE_MAX / 2 + 1)), false);

console.log("own notes: ok");
