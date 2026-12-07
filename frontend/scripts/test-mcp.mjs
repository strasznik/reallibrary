// 1.7: checks src/mcp.ts (the set-up text of an AI client's key). Run: node scripts/test-mcp.mjs
import assert from "node:assert/strict";
import { claudeCommand, CODEX_ENV, codexCommands, mcpJson, mcpUrl } from "../src/mcp.ts";

const key = "rc_mcp_AbC-12_x";
// the instance's own origin, whatever it is; a trailing slash is not doubled
assert.equal(mcpUrl("https://library.example:8443"), "https://library.example:8443/mcp");
assert.equal(mcpUrl("http://library.example:9000/"), "http://library.example:9000/mcp");

assert.equal(claudeCommand("https://library.example", key),
  `claude mcp add --transport http reallibrary https://library.example/mcp --header "Authorization: Bearer ${key}"`);

const codex = codexCommands("https://library.example", key).split("\n");
assert.equal(codex[0], `codex mcp add reallibrary --url https://library.example/mcp --bearer-token-env-var ${CODEX_ENV}`);
assert.equal(codex[1], `export ${CODEX_ENV}=${key}`);
assert.ok(!codex[0].includes(key)); // the key stays out of Codex's config file

const json = JSON.parse(mcpJson("http://library.example:9000", key));
assert.deepEqual(json, { mcpServers: { reallibrary: { url: "http://library.example:9000/mcp",
  headers: { Authorization: `Bearer ${key}` } } } });

console.log("mcp: ok");
