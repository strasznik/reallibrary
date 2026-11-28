// Checks src/deviceAddress.ts (the plain-http address for e-paper readers). Run: node scripts/test-device-address.mjs
import assert from "node:assert/strict";
import { plainHttpOrigin } from "../src/deviceAddress.ts";

// the server's http address wins (it knows the public http port)
assert.equal(plainHttpOrigin("https://library.example:8443", "http://library.example:8080"), "http://library.example:8080");
assert.equal(plainHttpOrigin("https://library.example", "http://library.example/"), "http://library.example");
assert.equal(plainHttpOrigin("https://[::1]:8443", "http://[::1]:8080"), "http://[::1]:8080");
// without it: http stays as it is, https only changes the scheme
assert.equal(plainHttpOrigin("http://library.example:8080"), "http://library.example:8080");
assert.equal(plainHttpOrigin("https://library.example:8443", null), "http://library.example:8443");
assert.equal(plainHttpOrigin("https://library.example", ""), "http://library.example");
// anything but a bare http origin from the server is ignored
assert.equal(plainHttpOrigin("https://library.example", "https://library.example"), "http://library.example");
assert.equal(plainHttpOrigin("https://library.example", "http://library.example/opds/"), "http://library.example");
assert.equal(plainHttpOrigin("https://library.example", "javascript:alert(1)"), "http://library.example");

console.log("device address: ok");
