// 0.48: checks src/adminMenu.ts (the Admin panel's grouped menu). Run: node scripts/test-admin-menu.mjs
// (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { ADMIN_GROUPS, ADMIN_REDIRECTS, adminHref, currentSection, HIDDEN_SECTIONS, MOVED_ANCHORS, movedTo, TOOL_GROUPS } from "../src/adminMenu.ts";

const paths = ADMIN_GROUPS.flatMap((g) => g.items.map((i) => i.path));
// every section in exactly one group
assert.equal(new Set(paths).size, paths.length, `a section is in two groups: ${paths}`);
assert.deepEqual(ADMIN_GROUPS.map((g) => g.label), ["Settings", "Work"]);
assert.deepEqual(ADMIN_GROUPS.map((g) => g.items.map((i) => i.path)),
  [["", "libraries", "files", "metadata", "look", "system", "users"], ["tools", "jobs", "diagnostics", "updates"]]);
for (const h of HIDDEN_SECTIONS) assert.ok(!paths.includes(h) && currentSection(`/admin/${h}`) === h);

// every address of the earlier menus still leads somewhere: a section, or a redirect to one
const OLD = ["", "updates", "history", "libraries", "naming", "search", "backups", "https", "convert", "users", "jobs",
  "system", "diagnostics", "password", "tools"];
for (const old of OLD) assert.ok(paths.includes(old) !== (old in ADMIN_REDIRECTS), `"${old}": a section or a redirect, not both`);
assert.deepEqual(ADMIN_REDIRECTS, {
  naming: { path: "libraries", hash: "#naming" },
  convert: { path: "tools", hash: "#convert" },
  history: { path: "updates", hash: "#history" },
  password: { path: "users", hash: "#password" },
  search: { path: "look", hash: "#search" },
  backups: { path: "system", hash: "#backups" },
  https: { path: "system", hash: "#https" },
});

// every menu entry has a route in AdminPage.tsx, and every route there is in the menu
const page = readFileSync(new URL("../src/pages/AdminPage.tsx", import.meta.url), "utf8");
// 0.90: the sections' code lives in pages/admin/ (one lazy chunk each); the elements anchors point at are there
const adminDir = new URL("../src/pages/admin/", import.meta.url);
const admin = [page, ...readdirSync(adminDir).filter((f) => /\.tsx?$/.test(f)).sort().map((f) => readFileSync(new URL(f, adminDir), "utf8"))].join("\n");
const routes = new Set([...page.matchAll(/<Route\s+path="([\w-]+)"/g)].map((m) => m[1]));
if (/<Route\s+index\b/.test(page)) routes.add("");
for (const p of paths) assert.ok(routes.has(p), `menu entry without a route: "${p}"`);
for (const r of routes) assert.ok(paths.includes(r) || HIDDEN_SECTIONS.includes(r), `route not in the menu: "${r}"`);
assert.match(page, /<Route path="\*" element=\{<Navigate /, "an unknown address leads to the overview");
// the redirects are routes too, and each lands on a section of the menu holding the element its hash names
assert.match(page, /Object\.entries\(ADMIN_REDIRECTS\)\.map\(/);
for (const [from, to] of Object.entries(ADMIN_REDIRECTS)) {
  assert.ok(!paths.includes(from), `"${from}" is both a section and a redirect`);
  assert.ok(paths.includes(to.path), `"${from}" redirects to "${to.path}", not a section`);
  assert.ok(admin.includes(`id="${to.hash.slice(1)}"`), `no element ${to.hash} for "${from}"`);
}

// every label is translated (the menu calls t() with a variable, so npm run i18n:check does not see them)
const pl = readFileSync(new URL("../src/locales/pl.ts", import.meta.url), "utf8");
const known = new Set([...pl.matchAll(/^\s*(?:"((?:[^"\\]|\\.)*)"|([A-Za-z_]\w*))\s*:/gm)].map((m) => m[1] ?? m[2]));
const overview = readFileSync(new URL("Overview.tsx", adminDir), "utf8");
const holds = Object.fromEntries([...overview.slice(overview.indexOf("PAGE_HOLDS")).matchAll(/^  (\w+): "([^"]+)",$/gm)].map((m) => [m[1], m[2]]));
assert.deepEqual(Object.keys(holds), ADMIN_GROUPS[0].items.map((i) => i.path).filter(Boolean)); // the Overview names every page
for (const label of [...Object.values(holds), ...ADMIN_GROUPS.map((g) => g.label), ...ADMIN_GROUPS.flatMap((g) => g.items.map((i) => i.label))])
  assert.ok(known.has(label), `no Polish for "${label}"`);

assert.equal(adminHref(""), "/admin");
assert.equal(adminHref("jobs"), "/admin/jobs");
assert.equal(currentSection("/admin"), "");
assert.equal(currentSection("/admin/"), "");
assert.equal(currentSection("/admin/jobs"), "jobs");
assert.equal(currentSection("/admin/nothing"), null);
// 0.74: Tools holds every one-off action once, in four groups in the order of real use
assert.deepEqual(TOOL_GROUPS.map((g) => g.id), ["tools-dump", "tools-tidy", "tools-fill", "tools-repair"]);
const types = TOOL_GROUPS.flatMap((g) => g.jobs.map((j) => j.type));
assert.equal(new Set(types).size, types.length, `a job is in two tool groups: ${types}`);
// the 8 buttons of "Run manually" (Jobs before 0.74) are all there, and "Refresh Dump proposals"
assert.deepEqual([...types].sort(), ["collected", "detect_language", "dump_analyze", "dump_repropose", "duplicates", "metadata", "scan", "tag_suggestions", "write_comicinfo"]);
assert.ok(!/MANUAL_JOBS/.test(admin), "Jobs no longer starts jobs (Tools does)");
const panels = TOOL_GROUPS.flatMap((g) => g.panels);
assert.equal(new Set(panels).size, panels.length);
// every panel of Tools has its element, so an anchor to it lands (the panel's own id, or a wrapper's)
const sources = [admin, ...["TidySeriesNames", "MixedRuns", "AuthorsToMerge", "BookNames", "SeriesDescriptionsPanel"].map((n) => readFileSync(new URL(`../src/components/${n}.tsx`, import.meta.url), "utf8"))].join("\n");
for (const id of [...panels, ...TOOL_GROUPS.map((g) => g.id)]) assert.ok(sources.includes(`id="${id}"`) || sources.includes(`id={g.id}`), `no element #${id}`);
for (const label of [...TOOL_GROUPS.map((g) => g.label), ...TOOL_GROUPS.flatMap((g) => g.jobs.flatMap((j) => [j.label, j.hint]))])
  assert.ok(known.has(label), `no Polish for "${label}"`);
// every moved anchor is a panel of Tools now, and the old addresses lead there
for (const [section, ids] of Object.entries(MOVED_ANCHORS)) {
  assert.ok(paths.includes(section), section);
  for (const id of ids) {
    assert.ok(panels.includes(id), `${id} moved but is no panel of Tools`);
    assert.deepEqual(movedTo(adminHref(section), `#${id}`), { path: "tools", hash: `#${id}` });
  }
}
// the addresses named by the user's brief
for (const [path, hash] of [["/admin/jobs", "#convert"], ["/admin/diagnostics", "#missing"], ["/admin/diagnostics", "#cleanup"], ["/admin/diagnostics", "#db-cleanup"], ["/admin/libraries", "#tidy-folders"], ["/admin/libraries", "#series-names"], ["/admin/jobs", "#series-descriptions"]])
  assert.deepEqual(movedTo(path, hash), { path: "tools", hash });
assert.equal(movedTo("/admin/libraries", "#naming"), null); // the templates stay in Libraries
assert.equal(movedTo("/admin/diagnostics", "#unreadable"), null); // the unreadable files stay in Diagnostics
assert.equal(movedTo("/admin", "#maintenance"), null); // the settings' own anchors are settingsRegistry.ts's
assert.equal(movedTo("/admin/diagnostics", ""), null);
console.log("admin menu: ok");
