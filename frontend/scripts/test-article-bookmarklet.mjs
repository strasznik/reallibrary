// Saved articles: checks src/articleBookmarklet.ts (the bookmarklet and its popup's message check).
// Run: node scripts/test-article-bookmarklet.mjs
import assert from "node:assert/strict";
import vm from "node:vm";
import { ARTICLE, MAX_HTML_CHARS, READY, acceptMessage, bookmarklet, isWebAddress, rowDate, saveOutcome, siteOf } from "../src/articleBookmarklet.ts";

// one javascript: URL, no newline, the program percent-encoded
const origin = "https://library.example.org";
const link = bookmarklet(origin + "/");
assert.ok(link.startsWith("javascript:"));
assert.ok(!/[\n\r\s]/.test(link), "no whitespace or newline in the URL");
const code = decodeURIComponent(link.slice("javascript:".length));
assert.ok(code.includes(`var o=${JSON.stringify(origin)}`), "the origin, without a trailing slash, as a JSON string");
assert.ok(!code.includes('"*"'), "never the wildcard target origin");
assert.ok(/w\.postMessage\(\{type:"reallibrary-article",url:u,title:ti,html:h\},o\)/.test(code), "the page goes to the origin only");
assert.ok(code.includes("e.source!==w||e.origin!==o"), "answers only the window it opened, from the instance's origin");

// an origin that tries to break out of the string stays one string
const evil = 'https://x.example"+alert(1)+"';
const evilCode = decodeURIComponent(bookmarklet(evil).slice("javascript:".length));
assert.ok(evilCode.includes(`var o=${JSON.stringify(evil)}`));
new vm.Script(evilCode); // it still parses as one program

// run it against a fake page: the popup is opened at the instance, the page sent once, to the origin only
const listeners = new Map();
const sent = [];
const popup = { postMessage: (data, target) => sent.push({ data, target }) };
let opened = null;
const ctx = {
  location: { href: "https://news.example.com/a?b=1" },
  document: { title: "A “title”", documentElement: { outerHTML: "<html>page</html>" } },
  window: {
    open: (url, name, features) => {
      opened = { url, name, features };
      return popup;
    },
    addEventListener: (type, fn) => listeners.set(type, fn),
    removeEventListener: (type) => listeners.delete(type),
  },
  setTimeout: () => 0,
  alert: () => {
    throw new Error("no alert expected");
  },
  encodeURIComponent,
};
vm.runInNewContext(code, ctx);
assert.equal(opened.url, `${origin}/save-article?url=${encodeURIComponent("https://news.example.com/a?b=1")}&title=${encodeURIComponent("A “title”")}`);
assert.equal(opened.name, "reallibrary-save");
const onMessage = listeners.get("message");
onMessage({ source: {}, origin, data: { type: READY } }); // another window
onMessage({ source: popup, origin: "https://evil.example", data: { type: READY } }); // another origin
assert.equal(sent.length, 0);
onMessage({ source: popup, origin, data: { type: READY } });
assert.deepEqual(JSON.parse(JSON.stringify(sent)), [{ data: { type: ARTICLE, url: "https://news.example.com/a?b=1", title: "A “title”", html: "<html>page</html>" }, target: origin }]);
assert.ok(!listeners.has("message"), "the listener goes after sending");

// a blocked window: the message, nothing sent
let alerted = "";
vm.runInNewContext(decodeURIComponent(bookmarklet(origin, "Allow pop-ups").slice(11)), {
  ...ctx, window: { ...ctx.window, open: () => null }, alert: (m) => (alerted = m),
});
assert.equal(alerted, "Allow pop-ups");

// the popup's check
const opener = {};
const ok = acceptMessage({ source: opener, origin: "https://news.example.com", data: { type: ARTICLE, url: "https://news.example.com/a", title: "T", html: "<p>x</p>" } }, opener);
assert.deepEqual(ok, { url: "https://news.example.com/a", title: "T", html: "<p>x</p>", origin: "https://news.example.com" });
assert.equal(acceptMessage({ source: {}, origin: "x", data: { type: ARTICLE, url: "https://a.example" } }, opener), null);
assert.equal(acceptMessage({ source: opener, origin: "x", data: { type: ARTICLE, url: "https://a.example" } }, null), null);
assert.equal(acceptMessage({ source: opener, origin: "x", data: { type: "other", url: "https://a.example" } }, opener), null);
assert.equal(acceptMessage({ source: opener, origin: "x", data: { type: ARTICLE, url: "javascript:alert(1)" } }, opener), null);
assert.equal(acceptMessage({ source: opener, origin: "x", data: "text" }, opener), null);
const huge = acceptMessage({ source: opener, origin: "x", data: { type: ARTICLE, url: "https://a.example", html: "x".repeat(MAX_HTML_CHARS + 1), title: 5 } }, opener);
assert.equal(huge.html, "", "too long: the server fetches the address instead");
assert.equal(huge.title, "");

assert.equal(isWebAddress("http://a.example"), true);
assert.equal(isWebAddress("file:///etc/passwd"), false);
assert.equal(siteOf("https://www.Example.org/x"), "example.org");
assert.equal(siteOf("nonsense"), "");
assert.equal(rowDate({ saved_at: "s", published_at: null }, "published"), "s");
assert.equal(rowDate({ saved_at: "s", published_at: "p" }, "published"), "p");
assert.equal(rowDate({ saved_at: "s", published_at: "p" }, "saved"), "s");

// the page the server took is not saved yet: only the end of the job says so
assert.deepEqual([undefined, null, "queued", "running"].map(saveOutcome), Array(4).fill("saving"));
assert.equal(saveOutcome("done"), "saved");
assert.deepEqual(["failed", "stopped", "interrupted"].map(saveOutcome), Array(3).fill("failed"));

console.log("article bookmarklet: ok");
