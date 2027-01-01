export type FreshnessHours = 72 | 168;

// A virtual issue date does not identify the policy, and drafts can have different limits.
export function freshnessHours(hours: unknown): FreshnessHours | undefined {
  return hours === 72 || hours === 168 ? hours : undefined;
}

export const freshnessLabel = (hours: FreshnessHours) => hours === 168 ? "7日（168時間）" : "72時間";
