// ISO issue date in Japan. Historical boards use their original age limit.
export const freshnessDays = (day: string) => day >= "2026-12-24" ? 7 : 3;
export const freshnessLabel = (day: string) => freshnessDays(day) === 7 ? "7日（168時間）" : "72時間";
