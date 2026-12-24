// Checks src/convertPick.ts (which files "Convert to CBZ" means). Run: node scripts/test-convert-pick.mjs
import assert from "node:assert/strict";
import { chosen, EVERYTHING, isPicked, known, NOTHING, request, toggle } from "../src/convertPick.ts";

const files = [{ id: 1, size: 10 }, { id: 2, size: 20 }, { id: 5, size: 30 }];
const all = { count: 3, size: 60, newest: 5 };

// ticked one by one
{
  let p = toggle(toggle(NOTHING, files[0]), files[2]);
  assert.deepEqual(files.map((f) => isPicked(p, f.id)), [true, false, true]);
  assert.deepEqual(chosen(p, all), { count: 2, size: 40 });
  assert.deepEqual(request(p, all), { comic_ids: [1, 5] });
  p = toggle(p, files[0]);
  assert.deepEqual(request(p, all), { comic_ids: [5] });
  assert.deepEqual(chosen(NOTHING, all), { count: 0, size: 0 });
}

// all of them without the list, then one taken out: the ids of the others are never sent
{
  assert.deepEqual(chosen(EVERYTHING, all), { count: 3, size: 60 });
  assert.deepEqual(request(EVERYTHING, all), { every: true, without: [], up_to: 5 });
  const p = toggle(EVERYTHING, files[1]);
  assert.deepEqual(files.map((f) => isPicked(p, f.id)), [true, false, true]);
  assert.deepEqual(chosen(p, all), { count: 2, size: 40 });
  assert.deepEqual(request(p, all), { every: true, without: [2], up_to: 5 });
}

// a file that left the list (converted in another window) is not counted any more
{
  const p = toggle(toggle(NOTHING, files[0]), files[1]);
  assert.deepEqual(request(known(p, files.slice(1)), all), { comic_ids: [2] });
  assert.equal(known(p, files), p); // nothing changed: the same object, no new render
}
console.log("convert pick: ok");
