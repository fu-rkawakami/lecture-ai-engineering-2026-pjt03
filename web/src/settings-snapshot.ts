import type { AdminSettingsSnapshot } from "./insights-model";

export function parseSettingsSnapshot(value: unknown): AdminSettingsSnapshot | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const obj = value as Record<string, unknown>;
  const { limit_micro_usd: limitMicroUsd, enabled } = obj;
  if (typeof limitMicroUsd !== "number" || !Number.isInteger(limitMicroUsd) || limitMicroUsd < 0) {
    return null;
  }
  if (typeof enabled !== "boolean") return null;
  return {
    limit_micro_usd: limitMicroUsd,
    enabled,
  };
}
