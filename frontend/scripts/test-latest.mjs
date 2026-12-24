// Checks src/latest.ts (only the answer to the newest question counts). Run: node scripts/test-latest.mjs
import assert from "node:assert/strict";
import { createLatest } from "../src/latest.ts";

// two volumes opened one after the other: the first one's answer comes last
{
  const latest = createLatest();
  let shown = null;
  const load = async (answer, ms, fails = false) => {
    const current = latest.ask();
    shown = null;
    await new Promise((r) => setTimeout(r, ms));
    if (!fails && current()) shown = answer;
  };
  await Promise.all([load("issues of A", 40), load("issues of B", 5)]);
  assert.equal(shown, "issues of B");
  // the second request is refused: nothing is shown, not the list of the first
  await Promise.all([load("issues of A", 5), load("issues of B", 20, true)]);
  assert.equal(shown, null);
}

// the page went away
{
  const latest = createLatest();
  const current = latest.ask();
  assert.equal(current(), true);
  latest.forget();
  assert.equal(current(), false);
  assert.equal(latest.ask()(), true);
}
console.log("latest: ok");
