import type { Draft } from "./review-model";
import { isValidJstDateTime } from "./settings-snapshot.ts";

export type ReviewClock = { wall: number; monotonic: number };

// Charge the whole GET to the remaining lifetime. Include time asleep on
// systems where performance.now() pauses, and never rely on the virtual day.
export function reviewNow(serverNow: string, start: ReviewClock, now: ReviewClock) {
  if (typeof serverNow !== "string" || !isValidJstDateTime(serverNow)) return NaN;
  const elapsed = Math.max(now.wall - start.wall, now.monotonic - start.monotonic);
  return Date.parse(serverNow) + Math.ceil(elapsed);
}

export function reviewTimeLeft(item: Draft, now: number) {
  if (!item || !Object.hasOwn(item, "owner_review_until")) return Infinity;
  const until = item.owner_review_until;
  if (!Number.isFinite(now) || typeof until !== "string" || until.length !== 25 ||
      !isValidJstDateTime(until) || item.state !== "READY" || item.approval_closed !== true ||
      item.editable !== false || item.returnable !== false || item.release_granted || item.fact_replay) return 0;
  return Date.parse(until) - now;
}
