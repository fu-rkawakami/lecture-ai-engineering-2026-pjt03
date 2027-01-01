import type { AdminSettingsSnapshot } from "./insights-model";

const JST_OFFSET_MS = 9 * 3600_000;
const JST_ISO_RE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?\+09:00$/;

export const isValidJstDateTime = (value: string): boolean => {
  const match = JST_ISO_RE.exec(value);
  if (!match) return false;
  const [, year, month, day, hour, minute, second] = match;
  const ms = Date.parse(value);
  if (!Number.isFinite(ms)) return false;
  const roundTrip = new Date(ms + JST_OFFSET_MS).toISOString();
  return roundTrip.slice(0, 19) === `${year}-${month}-${day}T${hour}:${minute}:${second}`;
};

export function parseSettingsSnapshot(value: unknown): AdminSettingsSnapshot | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const obj = value as Record<string, unknown>;
  const { until, limit_micro_usd: limitMicroUsd, enabled, live } = obj;
  // Older servers still send the deadline and the schedule flag. Never guess a missing one.
  if (until !== undefined && (typeof until !== "string" || !isValidJstDateTime(until))) return null;
  if (typeof limitMicroUsd !== "number" || !Number.isInteger(limitMicroUsd) || limitMicroUsd < 0) {
    return null;
  }
  if (typeof enabled !== "boolean" || (live !== undefined && typeof live !== "boolean")) return null;
  return {
    ...(until !== undefined && { until }),
    limit_micro_usd: limitMicroUsd,
    enabled,
    ...(live !== undefined && { live }),
  };
}

export function formatSettingsUntilJst(until: string): string {
  const match = JST_ISO_RE.exec(until);
  if (!match) return until;
  const [, year, month, day, hour, minute, second] = match;
  return `${year}-${month}-${day} ${hour}:${minute}:${second} JST`;
}
