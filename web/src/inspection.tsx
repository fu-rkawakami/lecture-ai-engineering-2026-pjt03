"use client";

import { duration, useReviewClock } from "./review";
import { Button } from "./ui/button";
import styles from "./operations.module.css";

export type Inspection = {
  day: string;
  status: "waiting" | "empty" | "pending" | "done" | "closed";
  excluded: number;
  deferred: number;
  item: {
    id: string;
    version: number;
    title: string;
    url: string;
    reason: string;
    priority: boolean;
  } | null;
  result: {
    mistaken: boolean;
    seconds: number;
  } | null;
  totals: {
    targets: number;
    checked: number;
    mistaken: number;
    seconds: number;
  };
};

type Props = {
  early: boolean;
  data: Inspection;
  send: (path: string, payload: object, confirmText: string) => Promise<void>;
  busy: boolean;
};

type PendingProps = {
  day: string;
  item: NonNullable<Inspection["item"]>;
  send: Props["send"];
  busy: boolean;
};

function safeArxivUrl(raw: string): string | null {
  try {
    const parsed = new URL(raw);
    if (parsed.protocol !== "https:") return null;
    if (parsed.hostname !== "arxiv.org") return null;
    if (parsed.username || parsed.password || parsed.port) return null;
    if (!/^\/abs\/[A-Za-z0-9._-]+(?:\/[A-Za-z0-9._-]+)?$/.test(parsed.pathname)) return null;
    if (parsed.pathname.includes("..")) return null;
    return `https://arxiv.org${parsed.pathname}`;
  } catch {
    return null;
  }
}

function PendingInspection({ day, item, send, busy }: PendingProps) {
  const timer = useReviewClock(true);
  const paperUrl = safeArxivUrl(item.url);

  function submit(mistaken: boolean) {
    const confirmText = mistaken
      ? `${day}（JST）の除外点検を「誤除外」として記録します。記録後は再判定できず、自動再採用も行われません。よろしいですか？`
      : `${day}（JST）の除外点検を「除外は妥当」として記録します。記録後は再判定できません。よろしいですか？`;
    void send(
      "inspection",
      {
        day,
        id: item.id,
        version: item.version,
        mistaken,
        seconds: timer.read(),
      },
      confirmText,
    );
  }

  return (
    <details className={styles.story} name="active-draft" onToggle={timer.onToggle}>
      <summary className="wrap-anywhere">
        <span>{item.priority ? "優先点検" : "抽出点検"}</span>{item.title}
      </summary>
      <p className="wrap-anywhere"><b>AIの除外理由</b>　{item.reason}</p>
      {paperUrl && <Button asChild variant="outline"><a href={paperUrl} target="_blank" rel="noopener noreferrer">arXiv で要旨を確認（新しいタブ）</a></Button>}
      <div className={styles.decision}>
        <b>この論文を講義と関連付けて紹介できますか？</b>
        <p>紹介できる場合は「誤除外」を選びます。点検結果は集計のみに使います。</p>
        <div className="flex flex-wrap gap-3">
          <Button type="button" variant="outline" disabled={busy} onClick={() => submit(false)}>除外は妥当</Button>
          <Button type="button" variant="outline" disabled={busy} onClick={() => submit(true)}>誤除外</Button>
        </div>
        <small>画面内の作業時間　{duration(timer.elapsed)}{timer.paused && "　停止中"}（別タブの閲覧は除く）</small>
      </div>
    </details>
  );
}

export function ExclusionCheck({ data, send, busy, early }: Props) {
  const { day, status, item, totals, result } = data;
  return (
    <section aria-label="除外点検">
      <h2>除外点検</h2>
      {status === "closed" ? (
        <p>先行運転の除外点検は終了しました。集計結果は「運転実績」から保存できます。</p>
      ) : status === "waiting" ? (
        <p>{day} 配信分の選定結果はまだ確定していません。</p>
      ) : (
        <div className="my-3 flex flex-wrap gap-x-5 gap-y-1">
          <span>{day} 配信分</span>
          <span>AIの対象外判定 <b>{data.excluded}件</b></span>
          <span>原稿数の上限で見送り <b>{data.deferred}件</b></span>
        </div>
      )}
      {status === "empty" && <p>点検対象はありません。</p>}
      {status === "pending" && item && <>
        <p>配信日の{early ? "14:30" : "18:00"}（日本時間）になる前に点検してください。</p>
        <PendingInspection key={day + item.id + item.version} day={day} item={item} send={send} busy={busy} />
      </>}
      {status === "done" && result && (
        <p className="wrap-anywhere"><b>点検済み　{result.mistaken ? "誤除外" : "除外は妥当"}　{duration(result.seconds)}</b><br />{item?.title}</p>
      )}
      <div className={styles.note}>
        <div className="flex flex-wrap gap-x-4 gap-y-1">
          <span>累計　点検済み {totals.checked} / 対象 {totals.targets}件</span>
          {totals.checked > 0 && <>
            <span>誤除外 {totals.mistaken}件</span>
            <span>作業時間 {duration(totals.seconds)}</span>
          </>}
        </div>
      </div>
    </section>
  );
}
