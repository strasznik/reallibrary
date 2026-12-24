// Checks src/portions.ts (long lists drawn in portions). Run: node scripts/test-portions.mjs
import assert from "node:assert/strict";
import { createDrawn, firstOf, joinPages, pagesNear } from "../src/portions.ts";

{
  const drawn = createDrawn(2);
  assert.equal(drawn.get("a", 200), 200);
  drawn.set("a", 400);
  drawn.set("b", 600);
  drawn.set("a", 800);
  assert.equal(drawn.get("a", 200), 800); // back at the list: as much as before
  drawn.set("c", 400);
  assert.equal(drawn.get("b", 200), 200); // only the last places are kept
  assert.equal(drawn.get("a", 200), 800);
}
{
  const parts = [["Runs", [1, 2, 3]], ["Lines", [4, 5]], ["Books", [6]]];
  assert.deepEqual(firstOf(parts, 200), parts);
  assert.equal(firstOf(parts, 200)[0][1], parts[0][1]); // the same list, not a copy
  assert.deepEqual(firstOf(parts, 4), [["Runs", [1, 2, 3]], ["Lines", [4]]]);
  assert.deepEqual(firstOf(parts, 3), [["Runs", [1, 2, 3]]]);
  assert.deepEqual(firstOf([["", []]], 200), [["", []]]);
}
{
  const of = (...ids) => ids.map((id) => ({ id }));
  assert.deepEqual(joinPages([of(1, 2), of(3, 4)]), { items: of(1, 2, 3, 4), starts: [0, 2] });
  // 1 was taken away and the first page read again: 3 moved up, the second page is still the old one
  assert.deepEqual(joinPages([of(2, 3), of(3, 4)]), { items: of(2, 3, 4), starts: [0, 2] });
  assert.deepEqual(joinPages([of(1, 2), undefined]), { items: of(1, 2), starts: [0, 2] });
  assert.deepEqual(joinPages([]), { items: [], starts: [] });
}
{
  const pages = [{ top: -9000, bottom: -5000 }, { top: -5000, bottom: -700 }, { top: -700, bottom: 3300 }, { top: 3300, bottom: 7000 }];
  assert.deepEqual(pagesNear(pages, 900, 800), [1, 2]);
  assert.deepEqual(pagesNear(pages, 900, 0), [2]); // a page much taller than the screen counts too
  assert.deepEqual(pagesNear(pages, 3000, 800), [1, 2, 3]);
}
console.log("portions: ok");
