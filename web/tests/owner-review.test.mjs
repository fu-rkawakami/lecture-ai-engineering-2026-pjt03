import assert from "node:assert/strict";
import test from "node:test";
import { reviewNow, reviewTimeLeft } from "../src/owner-review.ts";

const until = "2027-01-01T10:00:00+09:00";
const cutoff = Date.parse(until);
const paper = {
  owner_review_until: until, state: "READY", approval_closed: true, editable: false, returnable: false,
};

test("a manual paper disappears at its real cutoff including time spent waiting for the desk", () => {
  const server = "2027-01-01T09:59:59.900+09:00";
  const start = { wall: 5000, monotonic: 0 };
  assert.equal(reviewTimeLeft(paper, reviewNow(server, start, { wall: 5099, monotonic: 99 })), 1);
  // Sleep with a paused monotonic clock, or a wall clock adjusted backwards.
  for (const now of [{ wall: 5100, monotonic: 3 }, { wall: 4900, monotonic: 100 }]) {
    assert.equal(reviewTimeLeft(paper, reviewNow(server, start, now)), 0);
  }
  assert.ok(reviewTimeLeft(paper, cutoff + 1) < 0);
  assert.equal(reviewTimeLeft({}, NaN), Infinity);
});

test("reject unusable clocks, invalid deadlines and inconsistent permissions on marked papers", () => {
  const start = { wall: 0, monotonic: 0 };
  for (const invalid of [null, undefined, 0, "", "2027-01-01", "2027-02-30T12:00:00+09:00",
    "2027-01-01T12:00:00Z"]) {
    assert.equal(reviewTimeLeft(paper, reviewNow(invalid, start, start)), 0);
    assert.equal(reviewTimeLeft({ ...paper, owner_review_until: invalid }, cutoff - 1), 0);
  }
  for (const change of [{ owner_review_until: "2027-01-01T10:00:00.000+09:00" },
    { state: "APPROVED" }, { approval_closed: false }, { editable: true }, { returnable: true },
    { release_granted: true }, { fact_replay: true }]) {
    assert.equal(reviewTimeLeft({ ...paper, ...change }, cutoff - 1), 0);
  }
});
