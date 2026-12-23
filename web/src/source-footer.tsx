import { ExternalLink } from "lucide-react";
import type { Detail } from "./api";
import { CloudAttribution } from "./cloud-notes";
import { sourceUrl } from "./source-url";

export const sourceKinds = {
  official: "公式発表",
  report: "報道記事",
  model_card: "モデルカード",
  release_record: "公開記録",
  research: "研究論文",
} as const;

const paper = /^https:\/\/arxiv\.org\/abs\/[0-9]{4}\.[0-9]{5}v[1-9][0-9]{0,2}$/;

export function SourceFooter({ sources, sample, daily }: {
  sources: Detail["sources"] | []; sample?: boolean; daily: boolean;
}) {
  return (
    <footer className="source" aria-labelledby="source-heading">
      <h2 id="source-heading">出典</h2>
      {sample ? (
        <p>表示確認用の架空記事です。実在する出典はありません。</p>
      ) : (
        <>
          <ul>
            {sources.map((s, index) => {
              const arxiv = paper.test(s.url);
              const url = daily || arxiv ? sourceUrl(s.url) : null;
              const record = s.kind === "release_record";
              const label = s.kind ? sourceKinds[s.kind] : arxiv ? "研究論文" : "種別未確認";
              return (
                <li key={index}>
                  <div>
                    <strong><bdi>{s.issuer}</bdi></strong>（{label}）
                    {s.published ? <time dateTime={s.published}>{s.published} 公開</time> : <span>公開日未確認</span>}
                  </div>
                  {url && (
                    <a target="_blank" href={url.href} rel="noopener noreferrer" referrerPolicy="no-referrer">
                      <span>{arxiv ? "arXiv で原文を読む"
                        : record ? `公開記録を開く（${url.hostname}）`
                        : <><bdi>{s.issuer}</bdi> を開く（{url.hostname}）</>}</span>
                      <ExternalLink size={15} className="shrink-0" aria-hidden />
                    </a>
                  )}
                </li>
              );
            })}
          </ul>
          <CloudAttribution urls={sources.map(s => s.url)} />
        </>
      )}
    </footer>
  );
}
