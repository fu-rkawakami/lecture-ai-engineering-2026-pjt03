"use client";

import { useState } from "react";
import { SourceType, type ProductKind } from "./source-type";
import { sourceKinds } from "./source-footer";
import { sourceUrl } from "./source-url";
import { freshnessDays } from "./freshness";
import { SourcePreview } from "./source-preview";
import { Button } from "./ui/button";
import styles from "./discovery.module.css";

export type Register = (data: object, confirmation: string) => Promise<void>;

const https = { type: "url", pattern: "https://.+", maxLength: 1024 };

export function PrimaryRegistration({ day, selected, register, canDraft }: {
  canDraft: boolean;
  day: string;
  selected: { id: string; title: string; url: string | null; cited?: boolean }[];
  register: Register;
}) {
  const [kind, setKind] = useState<ProductKind>("official");
  const [draft, setDraft] = useState(false);
  const [product, setProduct] = useState("");
  const [release, setRelease] = useState("");
  const [announced, setAnnounced] = useState("");
  const earliest = new Date(day);
  earliest.setUTCDate(earliest.getUTCDate() - freshnessDays(day) - 1);
  return (
    <form
      className={styles.registration}
      aria-label="出典の登録"
      autoComplete="off"
      onSubmit={(event) => {
        event.preventDefault();
        if (selected.length < 1 || selected.length > 5) return;
        const form = new FormData(event.currentTarget);
        const read = (key: string) => String(form.get(key) ?? "").trim();
        const allowDraft = canDraft && draft && form.has("draft");
        const scope = allowDraft ? "原稿作成も許可します。" : "原稿作成は許可しません。";
        void register({
          day,
          ids: selected.map((item) => item.id),
          official: read("official"),
          feed: read("feed"),
          issuer: read("issuer"),
          ...(kind === "official" ? {} : { source_kind: kind, source_name: read("source_name") }),
          product: read("product"),
          release: read("release"),
          change: read("change"),
          date: read("date"),
          basis: read("basis"),
          interval: Number(read("interval")),
          confirmed: form.has("confirmed"),
          ...(allowDraft ? { draft: true, draft_basis: read("draft_basis") } : {}),
        }, "選択した" + selected.length + "件を、同じ出典（" + sourceKinds[kind] + "）に紐付けて登録しますか？ " + scope + "登録時に外部への通信は行いません。");
      }}
    >
      <h3>出典を登録</h3>
      <p className={styles.muted}>絞り込みで非表示の候補も含め、以下の{selected.length}件を同じ発表として扱います。</p>
      <ul>{selected.map((item) => {
        const citation = item.cited && item.url && sourceUrl(item.url);
        return <li key={item.id}><bdi>{item.title}</bdi>
          {citation && <a href={citation.href} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">（{citation.hostname}）</a>}
        </li>;
      })}</ul>
      <SourceType kind={kind} change={setKind} />
      <label>原文のURL
        <input name="official" {...https} required placeholder="https://" />
      </label>
      <p className={styles.muted}>検索結果や一覧のリンクだけでは登録できません。報道記事なども、利用条件と本文を確認したうえで指定してください。</p>
      <details>
        <summary>照合できる資料の形式</summary>
        <p>見出しに製品名と版があり、公開日が一致する資料を選びます。モデル一覧や検索結果は、出典を探す手がかりに使います。</p>
        <p>RSSはRSS 2.0で、記事URLが一致し、説明文がテキストまたは段落・改行・強調・リンクだけの簡易HTMLの場合に対応します。リンク先は取得しません。HTMLは記事・見出し・日時が各1つで、スタイル指定のない簡易なページに限ります。</p>
        <p>モデルのライセンスと、発表文の取得・保存・AIへの送信・掲載の条件をそれぞれ確認してください。</p>
      </details>
      <label>RSSのURL（任意）
        <input name="feed" {...https} placeholder="空欄の場合は原文のページを照合" />
      </label>
      <div className={styles.pair}>
        <label>製品の提供元<input name="issuer" required maxLength={120} /></label>
        <label>製品名<input name="product" onChange={(e) => setProduct(e.target.value)} required maxLength={120} /></label>
        <label>発表した版<input name="release" onChange={(e) => setRelease(e.target.value)} required maxLength={120} /></label>
        <label>資料の公開日
          <input type="date" name="date" onChange={(e) => setAnnounced(e.target.value)} required min={earliest.toISOString().slice(0, 10)} max={day} />
        </label>
      </div>
      <SourcePreview day={day} product={product.trim()} release={release.trim()} announced={announced} />
      <label>変更内容<input name="change" required maxLength={120} /></label>
      <label>利用許可の根拠URL<input name="basis" {...https} required placeholder="https://" /></label>
      <label>最短取得間隔（秒）<input type="number" name="interval" min={1} max={86400} step={1} required /></label>
      <label className={styles.confirm}>
        <input type="checkbox" name="confirmed" required />
        選択した候補が同じ提供元・製品・版の資料に対応し、除外対象と重ならないことを確認しました。
        資料の取得、メタデータと照合用ハッシュの保存、外部AIへの入力が許可されていることを確認しました。
      </label>
      <p className={styles.muted}>
        資料の照合・原稿の承認は配信日 {day} の午前6時45分（日本時間）までです。
        登録時には取得もAIへの送信も行いません。
      </p>
      <div className={styles.permission}>
        <label className={styles.confirm}>
          <input type="checkbox" name="draft" disabled={!canDraft} checked={canDraft && draft} onChange={(e) => setDraft(e.target.checked)} />
          <strong>原稿作成も許可する（任意）</strong>
        </label>
        <p className={styles.muted}>
          未選択の場合は資料の照合までです。次のすべてが許可されている場合のみ選択してください。
        </p>
        <ul>
          <li>選択した出典の資料をOpenAI・Geminiに送り、記事を作成する。</li>
          <li>照合用の資料を非公開で保管し、配信日の午前7時15分（繰り越し時は最長で翌日同時刻、日本時間）までに利用を終了する。</li>
          <li>運営が承認した記事を、通常配信と追加経路の許可期限のうち早い方まで掲載する。</li>
        </ul>
        {canDraft && draft && (
          <label>原稿作成・保管・掲載を許可するライセンスのURL
            <input name="draft_basis" {...https} required placeholder="https://" />
          </label>
        )}
      </div>
      <Button type="submit">出典を登録する</Button>
    </form>
  );
}
