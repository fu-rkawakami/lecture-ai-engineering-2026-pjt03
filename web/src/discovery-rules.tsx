"use client";

import { useId, useState, type FormEvent } from "react";
import type { Register } from "./discovery-primary";
import { cloudNotes } from "./cloud-notes";
import { sourceUrl } from "./source-url";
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
  page?: boolean;
  unversioned?: boolean;
};

export function DiscoveryRules({ rules, until, manage }: {
  rules: FeedRule[];
  until: string;
  manage: Register;
}) {
  const id = useId();
  const [error, setError] = useState("");
  const [page, setPage] = useState(false);
  const [unversioned, setUnversioned] = useState(false);
  const [hubOrg, setHubOrg] = useState("");
  const [feedUrl, setFeedUrl] = useState("");
  const isAtom = feedUrl.trim() === cloudNotes.feed;
  const lockHubOrg = page || unversioned || isAtom;
  const sourceType = isAtom ? "公式Atom" : page ? "公式ページ" : "公式RSS";
  function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const read = (name: string) => String(form.get(name) ?? "").trim();
    const feed = read("feed");
    const prefix = read("prefix");
    const product = read("product");
    const directory = sourceUrl(prefix);
    if (!directory || directory.search || directory.hash || sourceUrl(feed)?.origin !== directory.origin ||
        !/^\/(?:[A-Za-z0-9_-]+\/)+$/.test(directory.pathname)) {
      setError(page
        ? "公式ページと同じサイトのディレクトリを、末尾の / まで入力してください。"
        : "公式RSSと同じサイトのディレクトリを、末尾の / まで入力してください。");
      return;
    }
    if (isAtom && (page || unversioned || Object.entries(cloudNotes).some(([key, value]) => read(key) !== value))) {
      setError("Google Cloud の公式Atomは、登録例と同じ対象範囲・発表元・製品名・根拠を指定し、2つのオプションを外してください。");
      return;
    }
    if (page && !feed.startsWith(prefix)) {
      setError("公式ページのURLは対象ディレクトリで始まる必要があります。");
      return;
    }
    if (unversioned && (!/^[A-Za-z0-9][A-Za-z0-9 -]*$/.test(product) || product.length > 60)) {
      setError("バージョンなしの製品名は半角英数字・スペース・ハイフンで60文字以内にしてください。");
      return;
    }
    setError("");
    const productLabel = unversioned ? product + "（バージョンなし）" : product;
    void manage({
      action: "add", feed, prefix, issuer: read("issuer"), product,
      hub_org: lockHubOrg ? "" : read("hub_org"), interval: Number(read("interval")), basis: read("basis"),
      draft_basis: read("draft_basis"), until: read("until"), confirmed: form.has("confirmed"),
      ...(page ? { page: true } : {}),
      ...(unversioned ? { unversioned: true } : {}),
    }, productLabel + " の" + sourceType + "を " + read("until") + " まで自動照合し、一致した発表の原稿作成を許可しますか？");
  }
  const url = { type: "url", required: true, pattern: "https://.+", maxLength: 1024 };
  const ruleGuide = page && unversioned
    ? "1つの公式ページにつき1製品です。見出しが「Rain」「Introducing Rain」「Announcing Rain」などバージョンなしの製品名で、候補のリンクが指定した公式ページのURLと一致する場合に照合します。Hugging Face指定は無効になります。"
    : page
      ? "1つの公式ページにつき1製品です。見出しが「Rain 1.0」「Introducing Rain 1.0」「Announcing Rain 1.0」の形式で、候補のリンクが指定した公式ページのURLと一致する場合に照合します。Hugging Face指定は無効になります。"
      : unversioned
        ? "1つのRSSにつき1製品です。見出しが「Rain」「Introducing Rain」「Announcing Rain」などバージョンなしの製品名で、候補のリンクと発表URLが一致する場合に照合します。Hugging Face指定は無効になります。"
        : "1つのRSSにつき1製品です。見出しが「Rain 1.0」「Introducing Rain 1.0」「Announcing Rain 1.0」の形式で、候補のリンクと発表URLが一致する場合に照合します。Hugging Faceは指定した組織の「Rain-1.0」のような完全一致だけが対象です。";
  return (
    <details className={styles.registration}>
      <summary style={{ cursor: "pointer" }}>公式RSSの継続許可（{rules.length}/18件）</summary>
      <p className={styles.muted}>候補と公式発表が一致した場合に、毎回の出典登録を省けます。掲載には原稿ごとの承認が必要です。自動照合はGoogle Cloud専用枠を含め1日最大5か所です。超過時は日ごとに順番を変えます。</p>
      {rules.map(rule => (
        <div key={rule.id} className={styles.permission}>
          <strong>{rule.issuer} · {rule.product}</strong>{rule.unversioned ? "（バージョンなし）" : ""}　{rule.until} まで
          <p>{rule.feed === cloudNotes.feed ? "公式Atom" : rule.page ? "公式ページ" : "公式RSS"}　{rule.feed}（最短 {rule.interval} 秒間隔）</p>
          <p>対象範囲　{rule.prefix}</p>
          {rule.hub_org && <p>Hugging Face 組織名　{rule.hub_org}</p>}
          <p>取得の根拠　{rule.basis}</p><p>原稿作成の根拠　{rule.draft_basis}</p>
          <Button type="button" variant="outline" onClick={() => void manage(
            { action: "remove", id: rule.id },
            rule.product + " の継続許可を取り消しますか？ この許可で作成した原稿の利用と記事の掲載も停止します。",
          )}>継続許可を取り消す</Button>
        </div>
      ))}
      {rules.length < 18 && <form onSubmit={add} aria-label="公式RSSの継続許可を登録" autoComplete="off">
        <p className={styles.muted}>{isAtom ? "この公式Atomでは、対象のGeminiの一般提供・プレビュー発表を確認します。" : ruleGuide + " 末尾の「 | 発表元名」は登録名と一致する場合のみ照合します。"}</p>
        <details open={isAtom}>
          <summary>Google Cloud 公式Atomの登録例（任意）</summary>
          <p>自動では登録されません。次の値を入力し、公式ページの直接指定とバージョンなしの指定は外してください。Hugging Faceの組織名は空欄にします。</p>
          <ul>
            <li>公式Atom　{cloudNotes.feed}</li>
            <li>対象ディレクトリ　{cloudNotes.prefix}</li>
            <li>発表元　{cloudNotes.issuer}　製品名　{cloudNotes.product}</li>
            <li>取得・AI入力の根拠　{cloudNotes.basis}</li>
            <li>原稿作成・保管・掲載の根拠　{cloudNotes.draft_basis}</li>
          </ul>
        </details>
        <label className={styles.confirm} htmlFor={`${id}-page`}>
          <input id={`${id}-page`} type="checkbox" name="page" checked={page} onChange={e => setPage(e.target.checked)} />
          RSSではなく公式ページを直接指定する
        </label>
        <label className={styles.confirm} htmlFor={`${id}-unversioned`}>
          <input id={`${id}-unversioned`} type="checkbox" name="unversioned" checked={unversioned} onChange={e => setUnversioned(e.target.checked)} />
          数値バージョンなしの製品として照合する
        </label>
        <label>{isAtom ? "公式AtomのURL" : page ? "公式ページのURL" : "公式RSSのURL（RSS 2.0）または上記の公式Atom"}<input name="feed" {...url} value={feedUrl} onChange={e => setFeedUrl(e.target.value)} /></label>
        <label>公式発表の対象ディレクトリ<input name="prefix" {...url} placeholder="https://lab.example.org/news/" /></label>
        <div className={styles.pair}>
          <label>発表元<input name="issuer" required maxLength={120} /></label>
          <label>
            {unversioned ? "製品名（半角英数字・スペース・ハイフン）" : "製品名（半角英数字とハイフン）"}
            <input name="product" required maxLength={60} pattern={unversioned ? "[A-Za-z0-9][A-Za-z0-9\\-]*(?: [A-Za-z0-9][A-Za-z0-9\\-]*)*" : "[A-Za-z0-9][A-Za-z0-9\\-]*"} />
          </label>
          <label>Hugging Faceの公式組織名（任意）<input name="hub_org" maxLength={64} disabled={lockHubOrg} value={lockHubOrg ? "" : hubOrg} onChange={e => setHubOrg(e.target.value)} /></label>
          <label>最短取得間隔（秒）<input name="interval" type="number" min={1} max={86400} required /></label>
        </div>
        <label>取得・AI入力の根拠URL<input name="basis" {...url} /></label>
        <label>原稿作成・保管・掲載の根拠URL<input name="draft_basis" {...url} /></label>
        <label>有効期限（日本時間、最長 {until}）<input name="until" type="date" max={until} required /></label>
        <label className={styles.confirm} htmlFor={id}>
          <input id={id} type="checkbox" name="confirmed" required />
          この範囲で今後も{sourceType}の取得、メタデータとハッシュの保存、OpenAI・Geminiへの入力、配信日7時15分までの根拠の非公開保管、原稿作成と承認後の掲載が許可されることを確認しました。
        </label>
        {error && <p role="alert">{error}</p>}
        <Button type="submit">継続許可を登録する</Button>
      </form>}
    </details>
  );
}
