// Match the collector's accepted article URLs, not a whole publisher domain.
export const geminiNotes = "https://docs.cloud.google.com/gemini-enterprise-agent-platform/release-notes";
const cloudNotes = /^https:\/\/docs\.cloud\.google\.com\/release-notes(?:#[A-Z][a-z]+_\d{2}_\d{4})?$/;
const changelog = /^https:\/\/developers\.cloudflare\.com\/changelog\/post\/[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*\/$/;
const kubernetes = /^https:\/\/kubernetes\.io\/blog\/\d{4}\/\d{2}\/\d{2}\/[a-zA-Z0-9-]+\/$/;

export function sourceCredits(urls: string[]): string[] {
  const credits = new Set<string>();
  for (const url of urls) {
    if (url === geminiNotes) credits.add("Google Cloud「Gemini platform release notes」を日本語で要約・編集");
    if (cloudNotes.test(url)) credits.add("Google Cloud「Google Cloud release notes」を日本語で要約・編集");
    if (changelog.test(url)) credits.add("Cloudflare「Changelog」を日本語で要約・編集");
    if (kubernetes.test(url)) credits.add("Kubernetes「Kubernetes Blog」を日本語で要約・編集");
    // The signed record credit already includes the editor's note, author, dataset and IDs.
    if (url === "https://durabilitycurve.com/chart/") credits.add("The Durability Curve の利用条件");
  }
  return [...credits];
}
