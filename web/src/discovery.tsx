"use client";

import { useEffect, useState } from "react";
import { ExternalLink } from "lucide-react";
import { PrimaryRegistration, type Register } from "./discovery-primary";
import { DiscoveryRules, type FeedRule } from "./discovery-rules";
import { sourceUrl } from "./source-url";
import { Button } from "./ui/button";
import styles from "./discovery.module.css";

type Route = {
  dated_count?: number;
  last_outcome?: { day: string; status: string; count: number | null; dated_count?: number };
  id: string;
  status: string;
  observed_at: number | null;
  data_through: string;
  count: number;
  held: number;
  reason: string;
};

type Candidate = {
  id: string;
  title: string;
  routes: string[];
  verified: boolean;
  reviewable: boolean;
  automatic?: boolean;
  cited?: boolean;
  priority?: number;
  publisher_reference?: string;
  publisher_hint?: string;
  hub_publisher?: string;
  publisher_source?: "catalog" | "web_search" | "durability";
  url: string | null;
  reason: string;
  attribution: string;
};

export type DiscoveryReport = {
  day: string;
  enabled: boolean;
  window_open: boolean;
  next_at: string | null;
  can_register: boolean;
  hidden_search?: number;
  progress?: {
    day: string;
    merged: number | null;
    fresh: number | null;
    evidence: number | null;
    drafted: number | null;
    reasons: Record<string, number>;
  };
  rules?: FeedRule[];
  rules_until?: string;
  draft_until?: string;
  can_draft?: boolean;
  routes: Route[];
  total: number;
  items: Candidate[];
};

export const names = new Map([
  ["web_search", "OpenAI Web Search"],
  ["durability", "The Durability Curve"],
  ["hf_hub", "Hugging Face Hub"],
  ["arxiv", "arXiv"],
]);

export const states = new Map([
  ["DISABLED", "無効"],
  ["PENDING", "取得待ち"],
  ["DONE", "取得済み"],
  ["EMPTY", "該当なし"],
  ["PARTIAL", "一部取得"],
  ["HELD", "保留"],
]);

const reasons = new Map([
  ["INCOMPLETE_MAX_OUTPUT_TOKENS", "検索の出力が上限に達しました。"],
  ["INCOMPLETE_MAX_TOOL_CALLS", "検索ツールの呼び出しが上限に達しました。"],
  ["INCOMPLETE_CONTENT_FILTER", "検索がコンテンツフィルターで中断されました。"],
  ["RESPONSE_INCOMPLETE", "検索の応答が完了しませんでした。"],
  ["RESPONSE_ERROR", "検索サービスからエラーが返されました。"],
  ["MODEL_MISMATCH", "検索モデルが設定と一致しません。"],
  ["USAGE_INVALID", "検索の利用量を検証できません。"],
  ["CACHE_USAGE", "検索で想定外のキャッシュ利用がありました。"],
  ["AUTO_LIMIT", "本日の自動照合の取得先上限に達しました。"],
  ["EMPTY_RESPONSE_UNKNOWN", "検索サービスから空の応答が届きました。利用量は未確定です。"],
  ["OUTPUT_SHAPE", "検索の出力形式を確認できません。"],
  ["UNEXPECTED_OUTPUT", "検索に未対応の出力が含まれています。"],
  ["CALL_INCOMPLETE", "検索ツールの処理が完了しませんでした。"],
  ["ACTION_MISMATCH", "検索に未対応の操作が含まれています。"],
  ["NO_SEARCH", "検索を実行した記録がありません。"],
  ["USAGE_UNKNOWN", "利用量や操作の内訳が未確定です。"],
  ["COST_OVERRUN", "操作数（定時検索は10回分）・トークン数・予約額のいずれかが上限を超え、該当サービスを停止しました。日額超過とは限りません。未精算額と停止状況を確認し、停止中なら手動で再開してください。"],
  ["AUTO_FAILED", "RSSを照合できませんでした。"],
  ["AUTO_UNMATCHED", "RSSから一致する発表を特定できませんでした。"],
  ["AUTO_AMBIGUOUS", "複数の許可範囲に該当します。個別に確認してください。"],
  ["REVIEW_OVERLAP", "同日・同名の原稿があります。対象サービスと提供段階が異なる発表かを確認してください。"],
  ["AUTO_DUPLICATE", "登録済みまたは対象外の発表です。"],
  ["AWAITING_VERIFICATION", "出典を登録しました。資料の照合を待っています。"],
  ["VERIFIED_DRAFT", "出典を確認しました。原稿作成が許可されています。"],
  ["DRAFT_HELD", "原稿の作成を保留しました。"],
  ["DRAFT_EXCLUDED", "記事の作成対象から外れました。"],
  ["DRAFT_LIMIT", "今回の原稿作成数の上限に達しました。"],
  ["DRAFT_REVIEW", "原稿を作成しました。「原稿」で内容を確認してください。"],
  ["EVIDENCE_REQUIRED", "一次資料の確認が必要です。"],
  ["EVIDENCE_CHANGED", "確認時から資料が変わりました。"],
  ["INVALID_PRIMARY", "出典から根拠を読み取れませんでした。"],
  ["PERMISSION_DENIED", "取得・利用の許可がありません。"],
  ["PERMISSION_CHANGED", "利用許可の再確認が必要です。"],
  ["PURPOSE_DENIED", "通常配信の対象外です。"],
  ["INTERVAL", "次の取得可能時刻まで待機中です。"],
  ["OUTSIDE_WINDOW", "掲載対象の期間外です。"],
  ["FETCH_REFUSED", "取得先が接続を拒否しました。"],
  ["ROUTE_BLOCKED", "取得を停止しています。"],
  ["BUDGET_BLOCKED", "予算を確保できません。"],
  ["BILLING_BLOCKED", "支払い条件を確認してください。"],
  ["INVALID_RESPONSE", "応答の形式を確認できません。"],
  ["UNCONFIRMED", "取得結果が確定していません。"],
  ["OUTCOME_UNKNOWN", "実行結果の照合が必要です。"],
  ["TEMPORARY_FAILURE", "一時的に取得できませんでした。"],
]);

const stamp = new Intl.DateTimeFormat("ja-JP", {
  timeZone: "Asia/Tokyo",
  month: "numeric",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

export function reason(code: string) {
  return reasons.get(code) ?? (code ? "確認が必要です（" + code + "）。" : "一次資料の確認が必要です。");
}

function PublisherReference({ item }: { item: Candidate }) {
  if (!item.publisher_reference || item.verified || item.routes.length !== 1 ||
      item.routes[0] !== "hf_hub" || item.reason !== "EVIDENCE_REQUIRED") return null;
  const url = sourceUrl(item.publisher_reference);
  const source = item.publisher_source ?? (item.publisher_hint ? "durability" : "catalog");
  const label = {
    catalog: "確認済みの対応表",
    web_search: "Web検索の引用とモデル名が一致",
    durability: "The Durability Curveの発表候補と一致",
  }[source];
  if (!url) return null;
  return <div>
    <a href={url.href} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">
      提供元の資料を見る <ExternalLink size={14} aria-hidden />
    </a>
    <small>{label} · 発表日・利用条件は未確認</small>
  </div>;
}

function SourceLink({ item }: { item: Candidate }) {
  if (!item.url) return null;
  const hinted = !item.verified && item.routes.length === 1 &&
    (item.routes[0] === "durability" || (item.routes[0] === "web_search" && item.cited === true))
    && item.publisher_hint && item.reason === "EVIDENCE_REQUIRED";
  const modelCard = item.hub_publisher && !item.verified && item.reason === "EVIDENCE_REQUIRED"
    && item.routes.length === 1 && item.routes[0] === "hf_hub"
    && item.url === "https://huggingface.co/" + item.title
    && /^[a-z0-9_-]+\/[a-z0-9][a-z0-9._-]*$/i.test(item.title);
  const url = (item.verified || item.cited === true || hinted || modelCard) && sourceUrl(item.url);
  if (url) {
    return (
      <a href={url.href} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">
        {hinted && item.publisher_hint + "の公式発表候補 · "}
        {modelCard ? item.hub_publisher + "のモデルカードを見る" : url.hostname} <ExternalLink size={14} aria-hidden />
      </a>
    );
  }
  return <span className={styles.raw}>未確認のURL　<bdi>{item.url}</bdi></span>;
}

function Progress({ data }: { data: NonNullable<DiscoveryReport["progress"]> }) {
  const stops = Object.entries(data.reasons);
  return (
    <section className={styles.progress} aria-label="原稿作成の内訳">
      <h3>{data.day} 配信分　原稿作成の内訳</h3>
      <dl>
        {([["統合後", data.merged], ["鮮度確認", data.fresh], ["根拠確保", data.evidence],
          ["承認待ち到達", data.drafted]] as const).map(([label, count]) => (
          <div key={label}><dt>{label}</dt><dd>{count == null ? "未計測" : count + "件"}</dd></div>
        ))}
      </dl>
      {stops.length > 0 && <ul>{stops.map(([why, count]) =>
        <li key={why}>{why} {count}件</li>)}</ul>}
      <p className={styles.muted}>初回の選定終了時点の集計です。承認・却下した原稿も到達件数に含みます。</p>
    </section>
  );
}

function routeVolume(id: string, count: number | null, dated?: number) {
  if (count === null) return "保留・件数未確定";
  if (id !== "durability") return "候補 " + count + "件";
  return "全期間 " + count + "件" + (dated === undefined ? "" : "　直近 " + dated + "件");
}

function normalizeQuery(value: string) {
  return value.normalize("NFKC").toLowerCase().trim();
}

function Candidates({ report, register }: { report: DiscoveryReport; register: Register }) {
  const [selected, setSelected] = useState<Candidate[]>([]);
  const reviewable = (item: Candidate) =>
    report.can_register === true && item.reviewable === true && !item.verified &&
    item.reason !== "AWAITING_VERIFICATION" && !item.routes.includes("arxiv");
  const [filter, setFilter] = useState("");
  const [limit, setLimit] = useState(10);
  const [query, setQuery] = useState("");
  const keyword = normalizeQuery(query);
  const visible = report.items.filter((item) => item.verified || !item.routes.includes("web_search") ||
    (item.cited === true && item.url && sourceUrl(item.url)));
  const hidden = (report.hidden_search ?? 0) + report.items.length - visible.length;
  const shown = visible.filter((item) =>
    (!filter || item.routes.includes(filter)) &&
    (!keyword || normalizeQuery(item.title).includes(keyword) || normalizeQuery(item.url ?? "").includes(keyword))
  );
  const curve = report.routes.find((route) => route.id === "durability");

  return (
    <>
      {!report.enabled && <p className={styles.muted}>追加経路は無効です。情報源の台帳を更新しても取得は始まりません。</p>}
      {report.enabled && <p className={styles.muted}>
        {report.next_at ? "次回の定時取得　" + stamp.format(new Date(report.next_at)) + "（日本時間）" : "次回の定時取得予定はありません。"}
      </p>}
      <dl className={styles.routes}>
        {report.routes.map((route) => {
          const enabled = route.status !== "DISABLED";
          const last = route.last_outcome;
          const measured = ["DONE", "EMPTY", "PARTIAL"].includes(route.status);
          return (
            <div key={route.id}>
              <dt>{names.get(route.id) ?? route.id}</dt>
              {route.id !== "arxiv" && <dd data-measured={enabled}><strong>{enabled ? "有効" : "無効"}</strong></dd>}
              {enabled && (report.window_open || measured) && (
                <dd>{states.get(route.status) ?? "状態不明"}
                  {measured && <span>　{routeVolume(route.id, route.count, route.dated_count)}　保留 {route.held}件</span>}
                </dd>
              )}
              {enabled && route.id !== "arxiv" && (last ? (
                <dd>前回（{last.day.slice(5).replace("-", "/")} 配信分）<br />
                  <span>{routeVolume(route.id, last.count, last.dated_count)}</span>
                  {last.status === "PARTIAL" && "（一部取得）"}
                </dd>
              ) : <dd>前回の記録なし</dd>)}
              {route.id === "arxiv" && !report.window_open && !measured && <dd>受付時間外</dd>}
              {route.observed_at != null && <dd>取得 {stamp.format(route.observed_at)} JST</dd>}
              {route.data_through && <dd>基準日 {route.data_through}</dd>}
              {route.reason && <dd>{reason(route.reason)}</dd>}
            </div>
          );
        })}
      </dl>
      {curve && (curve.dated_count !== undefined || curve.last_outcome?.dated_count !== undefined) && (
        <p className={styles.muted}>The Durability Curveの「直近」は配信日とその前3日間の公開記録です。掲載時には別途、公開から72時間以内かを確認します。</p>
      )}
      <p className={styles.muted}>候補数には重複や出典を確認中の情報も含まれます。掲載には原稿の照合と承認が必要です。</p>
      {report.progress && <Progress data={report.progress} />}
      {hidden > 0 && <p className={styles.muted}>引用リンクを確認できない検索候補 {hidden}件は非表示です。</p>}
      {report.draft_until && (
        <p className={styles.muted}>
          {report.can_draft ? "論文と一緒に選定する製品発表は、" + stamp.format(new Date(report.draft_until)) + "（日本時間）までに原稿作成を許可してください。" : "今回の選定は締め切りました。以降は資料の照合のみ受け付けます。"}
        </p>
      )}
      {!visible.length ? (
        <p>{report.enabled && !report.window_open ? "候補の受付時間外です。取得設定は維持されています。" : "表示できる候補はありません。"}</p>
      ) : (
        <>
          <div className={styles.heading}>
            <h3>ニュース候補 <span>全{report.total}件</span></h3>
            <select
              aria-label="発見経路で絞り込む"
              value={filter}
              onChange={(e) => { setFilter(e.target.value); setLimit(10); }}
            >
              <option value="">すべての経路</option>
              {report.routes.map(({ id }) => <option key={id} value={id}>{names.get(id) ?? id}</option>)}
            </select>
          </div>
          <div className={styles.search}>
            <input
              type="search"
              aria-label="候補名・URLで検索"
              placeholder="候補名・URLで検索"
              maxLength={160}
              value={query}
              onChange={(e) => { setQuery(e.target.value); setLimit(10); }}
            />
            <span role="status">{shown.length}件が該当</span>
            {(filter || query) && (
              <Button variant="outline" type="button"
                onClick={() => { setQuery(""); setFilter(""); setLimit(10); }}>
                絞り込みを解除
              </Button>
            )}
          </div>
          <p className={styles.muted}>
            検索の引用リンクから発表元を確認できます。リンクがあっても記事化には出典の確認が必要です。
            {report.total > visible.length && "絞り込みの対象は表示可能な" + visible.length + "件です。"}
          </p>
          {visible.some((i) => i.priority) && (
            <p className={styles.muted}>同じ番号は同一発表の可能性があります。内容を確認して個別に登録するか、上の「出典の継続許可」で対象範囲を指定してください。</p>
          )}
          {visible.some(reviewable) && (
            <p className={styles.hint} aria-live="polite">
              同じ発表を指す候補を最大5件選ぶと、一覧の下で出典を登録できます。選択中 {selected.length}件
            </p>
          )}
          {!shown.length && <p>{keyword ? "検索条件に合う候補はありません。" : "表示範囲にこの経路の候補はありません。"}</p>}
          <ul className={styles.items}>
            {shown.slice(0, limit).map((item) => (
              <li key={item.id}>
                <div>
                  {item.priority && <strong className={styles.priority}>確認候補 {item.priority}　発表日未確認</strong>}
                  <small>{item.routes.map((r) => names.get(r) ?? r).join("　·　")}</small>
                  <h4><bdi>{item.title}</bdi></h4>
                  <SourceLink item={item} />
                  <PublisherReference item={item} />
                  {item.cited && !item.verified && <small>記事化の根拠は未確認</small>}
                  {item.attribution && <small>{item.attribution}</small>}
                </div>
                <div className={styles.status}>
                  <strong>{item.automatic && "自動照合 · "}{item.verified ? "出典確認済み" : item.reason === "AWAITING_VERIFICATION" ? "照合待ち" : "保留"}</strong>
                  {(!item.verified || item.reason) && <span>{reason(item.reason)}</span>}
                  {reviewable(item) && (
                    <label className={styles.pick}>
                      <input
                        type="checkbox"
                        aria-label={item.title + "を選択"}
                        checked={selected.includes(item)}
                        disabled={!selected.includes(item) && selected.length >= 5}
                        onChange={(e) => setSelected(e.target.checked ? [...selected, item] : selected.filter((i) => i !== item))}
                      />
                      発表に紐付ける
                    </label>
                  )}
                </div>
              </li>
            ))}
          </ul>
          {shown.length > limit &&
            <Button variant="outline" type="button" onClick={() => setLimit(limit + 10)}>
              あと{Math.min(10, shown.length - limit)}件を表示
            </Button>}
        </>
      )}
      {selected.length > 0 && report.can_register === true && (
        <PrimaryRegistration
          key={selected.map((item) => item.id).join(":")}
          day={report.day}
          canDraft={report.can_draft === true}
          selected={selected}
          register={register}
        />
      )}
      {curve?.data_through && (
        <p className={styles.muted}>
          <a href="https://durabilitycurve.com/chart/" target="_blank" rel="noopener noreferrer">The Durability Curve</a>
          （{curve.data_through}時点、
          <a href="https://creativecommons.org/licenses/by/4.0/" target="_blank" rel="noopener noreferrer">CC BY 4.0</a>）
          の公開記録を抽出・集計し、他の経路と統合しています。
        </p>
      )}
    </>
  );
}

export function Discovery({ load, register, manage }: { load: () => Promise<DiscoveryReport>; register: Register; manage: Register }) {
  const [report, setReport] = useState<DiscoveryReport | null>();
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let current = true;
    setReport(undefined);
    load().then(
      (data) => { if (current) setReport(data); },
      () => { if (current) setReport(null); },
    );
    return () => { current = false; };
  }, [load, retry]);

  return (
    <section className={styles.panel} aria-label="ニュースの発見経路">
      <div className={styles.heading}>
        <h2>ニュースの発見経路</h2>
        {report?.day && <span>配信日　{report.day}</span>}
      </div>
      {report?.rules_until && <DiscoveryRules rules={report.rules ?? []} until={report.rules_until} manage={manage} />}
      {report === undefined ? <p role="status">取得記録を確認しています…</p> : report === null ? (
        <>
          <p role="alert">取得記録を読み込めませんでした。</p>
          <Button variant="outline" type="button" onClick={() => setRetry(retry + 1)}>再読み込み</Button>
        </>
      ) : <Candidates report={report} register={register} />}
    </section>
  );
}
