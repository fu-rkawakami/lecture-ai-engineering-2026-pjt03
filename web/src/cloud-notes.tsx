export const cloudNotes = {
  feed: "https://docs.cloud.google.com/feeds/gemini-enterprise-agent-platform-release-notes.xml",
  prefix: "https://docs.cloud.google.com/gemini-enterprise-agent-platform/",
  basis: "https://docs.cloud.google.com/gemini-enterprise-agent-platform/release-notes",
  draft_basis: "https://developers.google.com/terms/site-policies",
  issuer: "Google Cloud",
  product: "Gemini",
  hub_org: "",
};

export function CloudAttribution({ urls }: { urls: string[] }) {
  if (!urls.includes(cloudNotes.basis)) return null;
  return (
    <p className="text-sm wrap-anywhere">
      Google Cloud「Gemini platform release notes」を日本語で要約・編集（
      <a className="text-accent underline" href="https://creativecommons.org/licenses/by/4.0/"
        target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">CC BY 4.0</a>）
    </p>
  );
}
