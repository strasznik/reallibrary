// checks src/sessionUser.ts with the real query client. Run: node --test scripts/test-session-user.mjs
import assert from "node:assert/strict";
import { test } from "node:test";
import { QueryClient } from "@tanstack/react-query";
import { watchUser } from "../src/sessionUser.ts";

const status = (id) => ({ version: "1", user: id ? { id, username: `user${id}`, is_admin: false } : null });
const keys = (qc) => qc.getQueryCache().getAll().map((q) => q.queryKey[0]).sort();

function tab(tabs) {
  const qc = new QueryClient();
  const users = [];
  watchUser(qc, (id) => users.push(id), tabs);
  return { qc, users, says: (id) => qc.setQueryData(["auth"], status(id)) };
}

test("another account finds nothing of the one before", () => {
  const { qc, users, says } = tab();
  says(1);
  qc.setQueryData(["comic", 7], { title: "Seen by the first user" });
  qc.setQueryData(["settings"], {});
  says(2);
  assert.deepEqual(keys(qc), ["auth"]);
  assert.deepEqual(users, [1, 2]);
});

test("a sign-out, an ended session and a sign-in empty the cache too", () => {
  const { qc, users, says } = tab();
  says(1);
  qc.setQueryData(["home"], {});
  says(null);
  assert.deepEqual(keys(qc), ["auth"]);
  qc.setQueryData(["home"], {}); // the late answer to a question of the first user
  says(2);
  assert.deepEqual(keys(qc), ["auth"]);
  assert.deepEqual(users, [1, null, 2]);
});

test("the same user again changes nothing, and the first answer neither", () => {
  const { qc, users, says } = tab();
  qc.setQueryData(["comic", 7], {}); // opened from the copies of this browser before the server answered
  says(1);
  qc.setQueryData(["home"], {});
  says(1);
  assert.deepEqual(keys(qc), ["auth", "comic", "home"]);
  assert.deepEqual(users, [1]);
});

test("the setup wizard keeps its own answers while it makes the first account", () => {
  const { qc, says } = tab();
  says(null);
  qc.setQueryData(["setup-status"], {});
  says(1);
  assert.deepEqual(keys(qc), ["auth", "setup-status"]);
});

test("the user is known before the cache is emptied and before any later listener is told", () => {
  const qc = new QueryClient();
  const seen = [];
  watchUser(qc, (id) => seen.push([id, keys(qc).length]));
  qc.getQueryCache().subscribe((e) => e.type === "updated" && seen.push("later"));
  qc.setQueryData(["auth"], status(1));
  qc.setQueryData(["home"], {});
  seen.length = 0;
  qc.setQueryData(["auth"], status(2));
  assert.deepEqual(seen, [[2, 2], "later"]);
});

test("the other tabs ask again who is signed in, and a tab told so does not tell them back for nothing", async () => {
  const told = [];
  const bus = [];
  const tabs = (name) => ({ tell: () => told.push(name), onTold: (ask) => bus.push(ask) });
  const one = tab(tabs("one"));
  one.says(1);
  assert.deepEqual(told, []); // the start of a tab is no change
  one.says(2);
  assert.deepEqual(told, ["one"]);
  let asked = 0;
  one.qc.invalidateQueries = async () => void asked++;
  bus[0]();
  assert.equal(asked, 1);
  one.says(2);
  assert.deepEqual(told, ["one"]);
});
