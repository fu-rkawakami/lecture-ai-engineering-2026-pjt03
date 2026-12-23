"use client";

import { useId, useState, type FormEvent } from "react";
import type { Register } from "./discovery-primary";
import { cloudNotes } from "./cloud-notes";
import { SourceType, type ProductKind } from "./source-type";
import { sourceKinds } from "./source-footer";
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
  source_kind?: ProductKind;
  source_name?: string;
  page?: boolean;
  unversioned?: boolean;
  report_headlines?: boolean;
  discover_from_feed?: boolean;
  outlet_reviewed?: boolean;
  additional_products?: { issuer: string; product: string }[];
};

export function DiscoveryRules({ rules, until, manage }: {
  rules: FeedRule[];
  until: string;
  manage: Register;
}) {
  const id = useId();
  const [discover, setDiscover] = useState(false);
  const [kind, setKind] = useState<ProductKind>("official");
  const [error, setError] = useState("");
  const [page, setPage] = useState(false);
  const [unversioned, setUnversioned] = useState(false);
  const [hubOrg, setHubOrg] = useState("");
  const [feedUrl, setFeedUrl] = useState("");
  const isAtom = feedUrl.trim() === cloudNotes.feed;
  const [productInput, setProductInput] = useState("");
  const hasSpaces = productInput.includes(" ");
  const reportFeed = kind === "report" && !page && !isAtom;
  const lockHubOrg = page || unversioned || isAtom || (reportFeed && hasSpaces);
  const reportHeadlines = reportFeed && !unversioned && (lockHubOrg || !hubOrg.trim());
  const direct = discover && reportHeadlines;
  const allowSpaces = unversioned || reportFeed;
  const sourceType = sourceKinds[kind] + "の" + (isAtom ? "Atom" : page ? "ページ" : "RSS");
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
        ? "ページと同じサイトのディレクトリを、末尾の / まで入力してください。"
        : "RSSと同じサイトのディレクトリを、末尾の / まで入力してください。");
      return;
    }
    if (isAtom && (kind !== "official" || page || unversioned || Object.entries(cloudNotes).some(([key, value]) => read(key) !== value))) {
      setError("Google Cloud の公式Atomは、出典の種類を公式発表にし、登録例と同じ対象範囲・発表元・製品名・根拠を指定し、2つのオプションを外してください。");
      return;
    }
    if (page && !feed.startsWith(prefix)) {
      setError("ページのURLは対象ディレクトリで始まる必要があります。");
      return;
    }
    if (unversioned && (!/^[A-Za-z0-9][A-Za-z0-9 -]*$/.test(product) || product.length > 60)) {
      setError("バージョンなしの製品名は半角英数字・スペース・ハイフンで60文字以内にしてください。");
      return;
    }
    const extra = direct ? read("extra").split(/\r?\n/).filter(row => row.trim()).map(row => {
      const [issuer, product, other] = row.split("|").map(part => part.trim());
      return { issuer, product: other === undefined ? product : "" };
    }) : [];
    const targets = [{ issuer: read("issuer"), product }, ...extra];
    if (direct && (targets.length > 18 || targets.some(t => !t.issuer || t.issuer.length > 120 ||
      !t.product || t.product.length > 60 || !/^[A-Za-z0-9][A-Za-z0-9-]*(?: [A-Za-z0-9][A-Za-z0-9-]*)*$/.test(t.product))
      || new Set(targets.map(t => JSON.stringify(t).toLowerCase())).size !== targets.length)) {
      setError("対象は重複のない18製品までです。追加分は1行ずつ「提供元 | 製品名」の形式で入力してください。");
      return;
    }
    setError("");
    const productLabel = unversioned ? product + "（バージョンなし）" : product;
    void manage({
      action: "add", feed, prefix, issuer: read("issuer"),
          ...(kind === "official" ? {} : { source_kind: kind, source_name: read("source_name") }), product,
      hub_org: lockHubOrg ? "" : read("hub_org"), interval: Number(read("interval")), basis: read("basis"),
      draft_basis: read("draft_basis"), until: read("until"), confirmed: form.has("confirmed"),
      ...(page ? { page: true } : {}),
      ...(unversioned ? { unversioned: true } : {}),
      ...(reportHeadlines ? { report_headlines: true } : {}),
      ...(direct ? { discover_from_feed: true, outlet_reviewed: form.has("outlet_reviewed"), additional_products: extra } : {}),
    }, direct ? read("source_name") + " の報道RSSから「" + targets.map(t => t.issuer + " " + t.product).join("、") +
      "」を " + read("until") + " まで直接収集し、原稿作成を許可しますか？ 掲載には承認が必要です。" : productLabel + " の" + sourceType + (reportHeadlines ? "（説明付きの見出しを含む）" : "") + "を " + read("until") + " まで自動照合し、一致した発表の原稿作成を許可しますか？");
  }
  const url = { type: "url", required: true, pattern: "https://.+", maxLength: 1024 };
  const ruleGuide = reportHeadlines
    ? "報道RSSでは「Rain Cloud」のような製品名を登録できます。「Lab、Rain Cloud 3を発表」など、提供元・製品名・数値の版がそろった日英の見出しも、候補と記事のURLが一致すれば照合します。比較や予告などは個別に確認してください。"
    : page && unversioned
    ? "1つのページにつき1製品です。見出しが「Rain」「Introducing Rain」「Announcing Rain」などバージョンなしの製品名で、候補のリンクが指定したページのURLと一致する場合に照合します。Hugging Face指定は無効になります。"
    : page
      ? "1つのページにつき1製品です。見出しが「Rain 1.0」「Introducing Rain 1.0」「Announcing Rain 1.0」の形式で、候補のリンクが指定したページのURLと一致する場合に照合します。Hugging Face指定は無効になります。"
      : unversioned
        ? "1つのRSSにつき1製品です。見出しが「Rain」「Introducing Rain」「Announcing Rain」などバージョンなしの製品名で、候補のリンクと発表URLが一致する場合に照合します。Hugging Face指定は無効になります。"
        : "1つのRSSにつき1製品です。見出しが「Rain 1.0」「Introducing Rain 1.0」「Announcing Rain 1.0」の形式で、候補のリンクと発表URLが一致する場合に照合します。Hugging Faceは指定した組織の「Rain-1.0」のような完全一致だけが対象です。";
  return (
    <details className={styles.registration}>
      <summary style={{ cursor: "pointer" }}>出典の継続許可（{rules.length}/18件）</summary>
      <p className={styles.muted}>候補と資料が一致した場合に、毎回の出典登録を省けます。掲載には原稿ごとの承認が必要です。自動照合はGoogle Cloud専用枠を含め1日最大5か所です。超過時は日ごとに順番を変えます。</p>
      {rules.map(rule => (
        <div key={rule.id} className={styles.permission}>
          <strong>{rule.issuer} · {rule.product}</strong>{rule.unversioned ? "（バージョンなし）" : ""}　{rule.until} まで
          <p>出典　<bdi>{rule.source_name ?? rule.issuer}</bdi>（{sourceKinds[rule.source_kind ?? "official"]}）{rule.report_headlines && " · 説明付き見出しも照合"}</p>
          <p>{rule.feed === cloudNotes.feed ? "公式Atom" : rule.page ? "ページ" : "RSS"}　{rule.feed}（最短 {rule.interval} 秒間隔）</p>
          <p>対象範囲　{rule.prefix}</p>
          {rule.discover_from_feed && <p>このRSSから直接、新着を収集</p>}
          {rule.additional_products?.map(pair => <p key={JSON.stringify(pair)}>追加対象　{pair.issuer} · {pair.product}</p>)}
          {rule.hub_org && <p>Hugging Face 組織名　{rule.hub_org}</p>}
          <p>取得の根拠　{rule.basis}</p><p>原稿作成の根拠　{rule.draft_basis}</p>
          <Button type="button" variant="outline" onClick={() => void manage(
            { action: "remove", id: rule.id },
            rule.product + " の継続許可を取り消しますか？ この許可で作成した原稿の利用と記事の掲載も停止します。",
          )}>継続許可を取り消す</Button>
        </div>
      ))}
      {rules.length < 18 && <form onSubmit={add} aria-label="出典の継続許可を登録" autoComplete="off">
        <SourceType kind={kind} change={value => { setKind(value); setDiscover(false); }} />
        <p className={styles.muted}>{isAtom ? "この公式Atomでは、対象のGeminiの一般提供・プレビュー発表を確認します。" : ruleGuide + " 末尾の「 | 出典名」は登録名と一致する場合のみ照合します。"}</p>
        {kind === "model_card" && <details>
          <summary>Hugging Faceのモデルカードを直接指定する場合</summary>
          <p>ページを直接指定し、バージョンなしの指定は外します。対象ディレクトリは https://huggingface.co/組織名/、組織名の入力欄は空にします。</p>
          <p>取得先は対象ディレクトリの下の「モデルID/raw/40桁のコミットID/README.md」です。登録企業の版付きモデルで、見出し・公開日・仕様が確認でき、取得・原稿化の許可がそろったものだけを使います。</p>
        </details>}
        <details open={isAtom}>
          <summary>Google Cloud 公式Atomの登録例（任意）</summary>
          <p>自動では登録されません。次の値を入力し、ページの直接指定とバージョンなしの指定は外してください。Hugging Faceの組織名は空欄にします。</p>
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
          RSSではなくページを直接指定する
        </label>
        <label className={styles.confirm} htmlFor={`${id}-unversioned`}>
          <input id={`${id}-unversioned`} type="checkbox" name="unversioned" checked={unversioned} onChange={e => setUnversioned(e.target.checked)} />
          数値バージョンなしの製品として照合する
        </label>
        <label>{isAtom ? "公式AtomのURL" : page ? "ページのURL" : "RSSのURL（RSS 2.0）または上記の公式Atom"}<input name="feed" {...url} value={feedUrl} onChange={e => { setFeedUrl(e.target.value); setDiscover(false); }} /></label>
        <label>対象ディレクトリ<input name="prefix" {...url} placeholder="https://lab.example.org/news/" /></label>
        <div className={styles.pair}>
          <label>製品の提供元<input name="issuer" required maxLength={120} /></label>
          <label>
            {allowSpaces ? "製品名（半角英数字・スペース・ハイフン）" : "製品名（半角英数字とハイフン）"}
            <input name="product" required maxLength={60} value={productInput} onChange={e => setProductInput(e.target.value)} pattern={allowSpaces ? "[A-Za-z0-9][A-Za-z0-9\\-]*(?: [A-Za-z0-9][A-Za-z0-9\\-]*)*" : "[A-Za-z0-9][A-Za-z0-9\\-]*"} />
          </label>
          <label>Hugging Faceの公式組織名（任意）<input name="hub_org" maxLength={64} disabled={lockHubOrg} value={lockHubOrg ? "" : hubOrg} onChange={e => setHubOrg(e.target.value)} /></label>
          <label>最短取得間隔（秒）<input name="interval" type="number" min={1} max={86400} required /></label>
        </div>
        <label>取得・AI入力の根拠URL<input name="basis" {...url} /></label>
        <label>原稿作成・保管・掲載の根拠URL<input name="draft_basis" {...url} /></label>
        {reportHeadlines && <>
          <label className={styles.confirm}>
            <input type="checkbox" checked={discover} onChange={e => setDiscover(e.target.checked)} />
            検索結果になくても、この報道RSSから新着を収集する
          </label>
          {direct && <>
            <p>RSSの見出しから提供元・製品名・数値の版を確認します。記事の出典には媒体名を表示します。</p>
            <label>追加の提供元と製品名（任意・1行に1組、上の製品を含め18組まで）
              <textarea name="extra" rows={3} maxLength={3200} placeholder="Example Labs | Rain Cloud" />
            </label>
            <label className={styles.confirm}>
              <input type="checkbox" name="outlet_reviewed" required />
              媒体の発行元と編集責任を確認し、SNS・匿名投稿を対象から除きました。
            </label>
          </>}
        </>}
        <label>有効期限（日本時間、最長 {until}）<input name="until" type="date" max={until} required /></label>
        <label className={styles.confirm} htmlFor={id}>
          <input id={id} type="checkbox" name="confirmed" required />
          この範囲で今後も{sourceType}の取得、メタデータとハッシュの保存、OpenAI・Geminiへの入力、繰り越しを含め最長で配信翌日7時15分までの根拠の非公開保管、原稿作成と承認後の掲載が許可されることを確認しました。
        </label>
        {error && <p role="alert">{error}</p>}
        <Button type="submit">継続許可を登録する</Button>
      </form>}
    </details>
  );
}
