// checks src/readingOrder.ts (the order by first publication: neighbours, steps, dates as text).
// Run: node scripts/test-reading-order.mjs (Node 24 runs the TypeScript module directly: its types are stripped.)
import assert from "node:assert/strict";
import { editionYear, inOrder, isEstimate, neighbours, orderLink, otherWriters, publishedText, step, yearsText } from "../src/readingOrder.ts";

const items = (...ids) => ids.map((id) => ({ id }));
const order = { blocks: [{ items: items(1, 2) }, { items: items(3) }], undated: items(4, 5) };

assert.deepEqual(inOrder(order).map((i) => i.id), [1, 2, 3, 4, 5]);
assert.deepEqual([neighbours(order, 3).before.id, neighbours(order, 3).after.id], [2, 4]);
assert.deepEqual(neighbours(order, 1).before, null);
assert.deepEqual(neighbours(order, 99), { before: null, after: null });

// inside a block a step goes over the neighbour; at its edge it goes into the next block
assert.deepEqual(step(order, 2, "up"), { anchor: 1, side: "before" });
assert.deepEqual(step(order, 1, "down"), { anchor: 2, side: "after" });
assert.deepEqual(step(order, 3, "up"), { anchor: 2, side: "after" });
assert.deepEqual(step(order, 2, "down"), { anchor: 3, side: "before" });
assert.deepEqual(step(order, 4, "up"), { anchor: 3, side: "after" });
assert.equal(step(order, 1, "up"), null);
assert.equal(step(order, 5, "down"), null);
assert.equal(step(order, 99, "up"), null);
assert.deepEqual(step({ blocks: [], undated: items(7, 8) }, 8, "up"), { anchor: 7, side: "before" });

assert.equal(yearsText(1998, 2001), "1998–2001");
assert.equal(yearsText(1998, 1998), "1998");
assert.equal(yearsText(null, null), null);

assert.equal(publishedText({ first: [1998, 4], last: [1999, 1] }, "en"), "Apr 1998 – Jan 1999");
assert.equal(publishedText({ first: [1998, 4], last: [1998, 4] }, "en"), "Apr 1998");
assert.equal(publishedText({ first: [1998, null], last: [1999, null] }, "en"), "1998–1999");
assert.equal(publishedText({ first: [1998, null], last: null }, "en"), "1998");
assert.equal(publishedText({ first: null, last: null }, "en"), null);
assert.ok(isEstimate({ source: "estimate" }) && isEstimate({ source: "neighbours" }) && !isEstimate({ source: "contents" }));

// the book's own year only where it says something else
assert.equal(editionYear({ year: 2024, first: [1998, 4], last: [1999, 1] }), 2024);
assert.equal(editionYear({ year: 1999, first: [1998, 4], last: [1999, 1] }), null);
assert.equal(editionYear({ year: 2024, first: null, last: null }), 2024);
assert.equal(editionYear({ year: null, first: null, last: null }), null);

assert.deepEqual(otherWriters({ writers: ["Bob Other"] }, ["Ann Writer"]), ["Bob Other"]);
assert.deepEqual(otherWriters({ writers: ["Bob Other", "Ann Writer"] }, ["Ann Writer"]), []);
assert.equal(orderLink("Lantern & Zed", "comic"), "/plans/order?name=Lantern+%26+Zed&kind=comic");
