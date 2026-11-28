// 0.46: checks chunk() in src/chunkReload.ts. Run: node scripts/test-chunk-reload.mjs (Node 24 strips the types).
import assert from "node:assert/strict";
import { chunk } from "../src/chunkReload.ts";

const settled = (p, ms = 50) =>
  Promise.race([p.then(() => "resolved", () => "rejected"), new Promise((r) => setTimeout(() => r("pending"), ms))]);

// a module: passed through
const mod = { default: "Page" };
assert.equal(await chunk(Promise.resolve(mod)), mod);
// Vite resolved with undefined (its preload error was cancelled because the tab reloads): never settles, so neither
// React's lazy() nor a `.then((m) => m.Page)` sees undefined and logs a TypeError
assert.equal(await settled(chunk(Promise.resolve(undefined))), "pending");
assert.equal(await settled(chunk(Promise.resolve(undefined)).then((m) => m.Page)), "pending");
// a real failure still reaches the error boundary
assert.equal(await settled(chunk(Promise.reject(new Error("Failed to fetch dynamically imported module")))), "rejected");
console.log("chunk reload: ok");
