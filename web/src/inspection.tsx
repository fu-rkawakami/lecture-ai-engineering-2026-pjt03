"use client";

import { useState } from "react";
import { duration, useReviewClock } from "./review";
import { Button } from "./ui/button";
import styles from "./operations.module.css";

type Paper = {
  id: string;
  version: number;
  title: string;
  url: string;
  reason: string;
  priority: boolean;
};

type Entry = {
  day: string;
  item: Paper;
  result: { mistaken: boolean; seconds: number } | null;
};

export type Inspection = {
  day: string;
  entries: Entry[];
  selection_alert: "failed" | "overdue" | null;
};

type Props = {
  data: Inspection;
  send: (path: string, payload: object, confirmText: string) => Promise<void>;
  busy: boolean;
};

type PendingProps = {
  day: string;
  item: Paper;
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

function PaperDetails({item}: {item: Paper}) {
  const url = safeArxivUrl(item.url);
  return (
    <>
      <p className="wrap-anywhere"><b>AIが見送った理由</b>　{item.reason}</p>
      {url && <Button asChild variant="outline"><a href={url} target="_blank" rel="noopener noreferrer">arXiv で要旨を確認（新しいタブ）</a></Button>}
    </>
  );
}

const verdict = (mistaken: boolean) => mistaken ? "紹介する価値があった" : "見送りでよい";

function PendingInspection({ day, item, send, busy }: PendingProps) {
  const timer = useReviewClock(true);

  function submit(mistaken: boolean) {
    const confirmText = `${day} 配信分「${item.title}」を「${verdict(mistaken)}」として記録しますか？ 記録後は変更できません。原稿の作成や掲載は行いません。`;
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
        <span>{day} 配信分</span>{item.title}
      </summary>
      <PaperDetails item={item} />
      <div className={styles.decision}>
        <b>この論文を講義と関連付けて紹介できますか？</b>
        <div className="flex flex-wrap gap-3">
          <Button type="button" variant="outline" disabled={busy} onClick={() => submit(false)}>{verdict(false)}</Button>
          <Button type="button" variant="outline" disabled={busy} onClick={() => submit(true)}>{verdict(true)}</Button>
        </div>
        <small>画面内の作業時間　{duration(timer.elapsed)}{timer.paused && "　停止中"}（別タブの閲覧は除く）</small>
      </div>
    </details>
  );
}

export function ExclusionCheck({ data, send, busy }: Props) {
  const [done, setDone] = useState(false);
  const pending = data.entries.filter(entry => !entry.result);
  const checked = data.entries.filter(entry => entry.result);
  const rows = done ? checked : pending;
  return (
    <section aria-label="AIが見送った論文の確認" className={styles.queue}>
      <h2>AIが見送った論文の確認</h2>
      <p>講義との関連が薄いとAIが判断した論文から、配信日ごとに最大1件を抽出します。判定は評価にのみ使います。</p>
      <div className={styles.inspectionFilters} role="group" aria-label="点検状況">
        <Button type="button" variant="outline" aria-pressed={!done} onClick={() => setDone(false)}>
          未点検 {pending.length}件
        </Button>
        <Button type="button" variant="outline" aria-pressed={done} onClick={() => setDone(true)}>
          点検済み {checked.length}件
        </Button>
      </div>
      {!rows.length && <p>{done ? "点検済みの論文はありません。" : "未点検の論文はありません。"}</p>}
      {rows.map(({day, item, result}) => result ? (
        <details key={day} className={styles.story}>
          <summary className="wrap-anywhere"><span>{day} 配信分</span>{item.title}</summary>
          <p><b>{verdict(result.mistaken)}</b>　作業時間 {duration(result.seconds)}</p>
          <PaperDetails item={item} />
        </details>
      ) : (
        <PendingInspection key={day + item.id + item.version} day={day} item={item} send={send} busy={busy} />
      ))}
      {done && checked.length > 0 && (
        <p className={styles.note}>
          紹介する価値があった論文 {checked.filter(entry => entry.result?.mistaken).length}件
          　／　作業時間の合計 {duration(checked.reduce((sum, entry) => sum + (entry.result?.seconds ?? 0), 0))}
        </p>
      )}
    </section>
  );
}
