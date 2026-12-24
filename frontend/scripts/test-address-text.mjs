// Checks src/addressText.ts (a search box and its ?q=). Run: node scripts/test-address-text.mjs
import assert from "node:assert/strict";
import { mock } from "node:test";
import { createAddressText } from "../src/addressText.ts";

mock.timers.enable({ apis: ["setTimeout"] });
const wait = (ms) => mock.timers.tick(ms);

{
  // a letter typed while the page still draws the last text stays in the box
  const written = [];
  const box = createAddressText("", { write: (x) => written.push(x), delay: 350 });
  box.typed("star");
  wait(350);
  box.typed("star ");
  assert.equal(box.fromAddress("star"), undefined);
  box.typed("star w");
  wait(349);
  assert.deepEqual(written, ["star"]);
  wait(1);
  assert.deepEqual(written, ["star", "star w"]);
  // a page that lags behind by two texts, or that never drew the one between
  box.typed("star wa");
  wait(350);
  assert.equal(box.fromAddress("star w"), undefined);
  assert.equal(box.fromAddress("star wa"), undefined);
  box.typed("star war");
  wait(350);
  box.typed("star wars");
  wait(350);
  assert.equal(box.fromAddress("star wars"), undefined);
}
{
  // changed from elsewhere: into the box, and what waited is dropped
  const written = [];
  const box = createAddressText("night", { write: (x) => written.push(x), delay: 350 });
  assert.equal(box.fromAddress("night"), undefined);
  box.typed("night o");
  assert.equal(box.fromAddress(""), "");
  wait(1000);
  assert.deepEqual(written, []);
  // the same text again later is a change again
  box.typed("night");
  wait(350);
  assert.equal(box.fromAddress("night"), undefined);
  assert.equal(box.fromAddress(""), "");
  assert.equal(box.fromAddress("night"), "night");
}
{
  // trimmed for the address: the space before the next word is not a new search and stays in the box
  const written = [];
  const box = createAddressText("", { write: (x) => written.push(x), delay: 400, trim: true });
  box.typed("sample ");
  wait(400);
  assert.deepEqual(written, ["sample"]);
  assert.equal(box.fromAddress("sample"), undefined);
  box.typed("sample  ");
  wait(400);
  assert.deepEqual(written, ["sample"]);
  // the page goes away while something waits
  box.typed("sample book");
  box.stop();
  wait(1000);
  assert.deepEqual(written, ["sample"]);
}
console.log("address text: ok");
