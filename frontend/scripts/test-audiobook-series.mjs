// checks src/audiobookSeries.ts (an audiobook's series and volume). Run: node scripts/test-audiobook-series.mjs
import assert from "node:assert/strict";

const s = await import("../src/audiobookSeries.ts");

assert.equal(s.volumeText(1), "1");
assert.equal(s.volumeText(2.5), "2.5");
assert.equal(s.volumeText(null), null);
assert.equal(s.volumeText(undefined), null);

assert.equal(s.parseVolume(""), null);
assert.equal(s.parseVolume(" 3 "), 3);
assert.equal(s.parseVolume("2,5"), 2.5);
assert.equal(s.parseVolume("II"), undefined);
assert.equal(s.parseVolume("-1"), undefined);
assert.equal(s.parseVolume("12345"), undefined);

const item = { series: "Zseria", series_index: 1 };
assert.equal(s.seriesChanges(item, "Zseria", "1"), null);
assert.deepEqual(s.seriesChanges(item, " Zinna ", "1"), { series: "Zinna" });
assert.deepEqual(s.seriesChanges(item, "Zseria", ""), { series_index: null });
assert.deepEqual(s.seriesChanges(item, "", "2"), { series: "", series_index: 2 });
assert.equal(s.seriesChanges(item, "Zseria", "x"), null); // not a number: nothing sent
assert.deepEqual(s.seriesChanges({ series: null, series_index: null }, "Zseria", ""), { series: "Zseria" });

console.log("audiobook series: ok");
