// Only render links for server-verified sources. Network checks belong to the collector.
export function sourceUrl(value: string): URL | null {
  if (!/^https:\/\/[^\s\\]+$/i.test(value)) return null;
  try {
    const url = new URL(value);
    if (url.username || url.password || url.port) return null;
    const labels = url.hostname.split(".");
    if (labels.length < 2 || !labels.every((s) => /^[a-z0-9-]+$/.test(s))) return null;
    if (/^(?:\d+|local|localhost|internal|lan)$/.test(labels[labels.length - 1])) return null;
    return url;
  } catch {
    return null;
  }
}
