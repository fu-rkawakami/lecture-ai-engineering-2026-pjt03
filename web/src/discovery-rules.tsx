"use client";

import { useId, useState, type FormEvent } from "react";
import type { Register } from "./discovery-primary";
import { Button } from "./ui/button";
import styles from "./discovery.module.css";

export type FeedRule = {
  id: string;
  feed: string;
  prefix: string;
  issuer: string;
  product: string;
  hub_org: string;
  interval: number;
  basis: string;
  draft_basis: string;
  until: string;
};

export function DiscoveryRules({ rules, until, manage }: {
  rules: FeedRule[];
  until: string;
  manage: Register;
}) {
  const id = useId();
  const [error, setError] = useState("");
  function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const read = (name: string) => String(form.get(name) ?? "").trim();
    const feed = read("feed");
    const prefix = read("prefix");
    if (new URL(feed).origin !== new URL(prefix).origin ||
        !/^\/(?:[A-Za-z0-9_-]+\/)+$/.test(new URL(prefix).pathname)) {
      setError("公式RSSと同じサイトのディレクトリを、末尾の / まで入力してください。");
      return;
    }
    setError("");
    void manage({
      action: "add", feed, prefix, issuer: read("issuer"), product: read("product"),
      hub_org: read("hub_org"), interval: Number(read("interval")), basis: read("basis"),
      draft_basis: read("draft_basis"), until: read("until"), confirmed: form.has("confirmed"),
    }, read("product") + " の公式RSSを " + read("until") + " まで自動照合し、一致した発表の原稿作成を許可しますか？");
  }
  const url = { type: "url", required: true, pattern: "https://.+", maxLength: 1024 };
  return (
    <details className={styles.registration}>
      <summary style={{ cursor: "pointer" }}>公式RSSの継続許可（{rules.length}/5件）</summary>
      <p className={styles.muted}>候補と公式発表が一致した場合に、毎回の出典登録を省けます。掲載には原稿ごとの承認が必要です。</p>
      {rules.map(rule => (
        <div key={rule.id} className={styles.permission}>
          <strong>{rule.issuer} · {rule.product}</strong>　{rule.until} まで
          <p>公式RSS　{rule.feed}（最短 {rule.interval} 秒間隔）</p>
          <p>対象範囲　{rule.prefix}</p>
          {rule.hub_org && <p>Hugging Face 組織名　{rule.hub_org}</p>}
          <p>取得の根拠　{rule.basis}</p><p>原稿作成の根拠　{rule.draft_basis}</p>
          <Button type="button" variant="outline" onClick={() => void manage(
            { action: "remove", id: rule.id },
            rule.product + " の継続許可を取り消しますか？ この許可で作成した原稿の利用と記事の掲載も停止します。",
          )}>継続許可を取り消す</Button>
        </div>
      ))}
      {rules.length < 5 && <form onSubmit={add} aria-label="公式RSSの継続許可を登録" autoComplete="off">
        <p className={styles.muted}>1つのRSSにつき1製品です。見出しが「Rain 1.0」「Introducing Rain 1.0」「Announcing Rain 1.0」の形式で、候補のリンクと発表URLが一致する場合に照合します。Hugging Faceは指定した組織の「Rain-1.0」のような完全一致だけが対象です。</p>
        <label>公式RSSのURL（RSS 2.0）<input name="feed" {...url} /></label>
        <label>公式発表の対象ディレクトリ<input name="prefix" {...url} placeholder="https://lab.example.org/news/" /></label>
        <div className={styles.pair}>
          <label>発表元<input name="issuer" required maxLength={120} /></label>
          <label>製品名（半角英数字とハイフン）<input name="product" required maxLength={60} pattern="[A-Za-z0-9][A-Za-z0-9\-]*" /></label>
          <label>Hugging Faceの公式組織名（任意）<input name="hub_org" maxLength={64} /></label>
          <label>最短取得間隔（秒）<input name="interval" type="number" min={1} max={86400} required /></label>
        </div>
        <label>取得・AI入力の根拠URL<input name="basis" {...url} /></label>
        <label>原稿作成・保管・掲載の根拠URL<input name="draft_basis" {...url} /></label>
        <label>有効期限（日本時間、最長 {until}）<input name="until" type="date" max={until} required /></label>
        <label className={styles.confirm} htmlFor={id}>
          <input id={id} type="checkbox" name="confirmed" required />
          この範囲で今後も公式RSSの取得、メタデータとハッシュの保存、OpenAI・Geminiへの入力、配信日7時15分までの根拠の非公開保管、原稿作成と承認後の掲載が許可されることを確認しました。
        </label>
        {error && <p role="alert">{error}</p>}
        <Button type="submit">継続許可を登録する</Button>
      </form>}
    </details>
  );
}
