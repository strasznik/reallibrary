// the addresses of an item's file and pages name the version of the file (src/fileAddress.ts)
import assert from "node:assert/strict";
import { test } from "node:test";
import { fileUrl, pageUrl, thumbUrl } from "../src/fileAddress.ts";

test("a replaced file has other addresses, for the file, its pages and its thumbnails", () => {
  const before = { id: 7, file_version: "1700000000-1200" };
  const after = { id: 7, file_version: "1700000000-3400" }; // the same date, another size
  for (const url of [(c) => fileUrl(c), (c) => pageUrl(c, 3, 1800), (c) => thumbUrl(c, 3, 300)]) {
    assert.notEqual(url(before), url(after));
    assert.equal(url(before), url({ ...before }));
  }
  assert.equal(pageUrl(before, 3, 1800), "/api/comics/7/pages/3?w=1800&v=1700000000-1200");
});

test("details stored by an older version do not know the file's version", () => {
  assert.equal(fileUrl({ id: 7 }), "/api/comics/7/file?v=");
});
