"use client";
import { useState } from "react";
import { classifyTrendCell } from "./insights-eval";
import {
  hasMetricData,
  initialTrendMetric,
  type AdminDay,
  type TrendMetricKey,
} from "./insights-model";
import ui from "./insights.module.css";

type Key = TrendMetricKey;

type TrendDay = Pick<
  AdminDay,
  "day" | "monitor" | "visible" | "features" | "received" | "published" | "publication_integrity" | "seconds" | "cost"
> & { zero_reason?: string | null };

const count = (v: number) => `${v.toLocaleString("ja-JP")}件`;
const shortCount = (v: number) => (v >= 1e4 ? `${Math.round(v / 1e3)}k` : `${v}`);

const METRICS: { key: Key; label: string; fmt: (v: number) => string; full: (v: number) => string }[] = [
  { key: "visible", label: "現在公開中", fmt: shortCount, full: count },
  { key: "published", label: "朝の掲載", fmt: shortCount, full: count },
  { key: "received", label: "選定前の素材", fmt: shortCount, full: count },
  {
    key: "seconds",
    label: "確認時間",
    fmt: (v) => (v < 10 && !Number.isInteger(v) ? `${v.toFixed(1)}s` : v < 60 ? `${Math.round(v)}s` : v < 3600 ? `${(v / 60).toFixed(v < 600 ? 1 : 0)}m` : `${(v / 3600).toFixed(1)}h`),
    full: (v) => `${v.toLocaleString("ja-JP")}秒`,
  },
  {
    key: "cost",
    label: "推論費用",
    fmt: (v) => {
      const d = v / 1e6;
      return d >= 10 ? `$${Math.round(d)}` : d >= 1 ? `$${d.toFixed(1)}` : d >= 0.01 ? `$${d.toFixed(2)}` : d >= 0.001 ? `$${d.toFixed(3)}` : "<.001";
    },
    full: (v) => (v === 0 ? "$0" : `$${(v / 1e6).toFixed(6).replace(/\.?0+$/, "")}`),
  },
];

const md = (s: string) => {
  const [, m, d] = s.split("-");
  return m && d ? `${Number(m)}/${Number(d)}` : s;
};

const missingDetail = (key: Key, kind: "before" | "waiting" | "missing" | "unconfirmed" | "unmeasured") => {
  if (kind === "unconfirmed") return "未確定";
  if (kind === "before") return "掲載前";
  if (kind === "waiting") return "結果待ち";
  if (kind === "missing") return "欠測（記録なし）";
  return key === "visible" ? "配信・追加なし" : "未測定";
};

const breakdown = (d: TrendDay, key: Key) => {
  if (key === "visible") {
    if (d.visible == null) return d.published == null ? "" : `朝の掲載 ${count(d.published)}`;
    const regular = Math.max(0, d.visible - d.features);
    if (d.visible === 0 && d.features === 0 && (d.published == null || d.published === 0)) return "";
    const parts = [`通常 ${count(regular)}`, `手動追加 ${count(d.features)}`];
    if (d.published != null && d.published !== regular) parts.push(`朝の掲載 ${count(d.published)}`);
    return parts.join("・");
  }
  if (key === "published") {
    if (d.visible == null || (d.published === 0 && d.visible === 0 && d.features === 0)) return "";
    return d.features > 0
      ? `現在公開中 ${count(d.visible)}・うち手動追加 ${count(d.features)}`
      : `現在公開中 ${count(d.visible)}`;
  }
  return "";
};

export function Trend({
  days,
  sharedDaily,
  referenceNowMs,
  operationStartDay = null,
}: {
  days: readonly TrendDay[];
  sharedDaily?: boolean;
  referenceNowMs?: number | null;
  operationStartDay?: string | null;
}) {
  const [chosenKey, setChosenKey] = useState<Key | null>(null);
  const [hover, setHover] = useState<number | null>(null);
  const list = days.slice(-7);
  const key: Key = chosenKey ?? initialTrendMetric(list);
  const metric = METRICS.find((m) => m.key === key) ?? METRICS[0];
  const compact = !!sharedDaily && list.length < 7;
  const refMs = referenceNowMs ?? null;
  const cellOf = (d: TrendDay) => classifyTrendCell(d, key, refMs, operationStartDay);
  // An unconfirmed count is a record, too.
  const hasValues = hasMetricData(list, key) || list.some(d => cellOf(d).kind === "unconfirmed");
  const max = list.reduce((a, d) => Math.max(a, d[key] ?? 0), 0);
  const selected = hover !== null && hover < list.length ? list[hover] : null;
  const isPub = key === "visible" || key === "published";
  const selectedCell = selected ? cellOf(selected) : null;
  const selectedDetail = selected ? breakdown(selected, key) : "";
  const zeroNotes = isPub && selected === null
    ? list.filter((d) => d.zero_reason && !d[key] && cellOf(d).kind !== "unconfirmed")
    : [];

  return (
    <section aria-label={compact ? "配信日の推移" : "7日推移"}>
      <div role="group" aria-label="表示指標" className={ui.switches}>
        {METRICS.map(m => (
          <button key={m.key} type="button" aria-pressed={key === m.key} onClick={() => { setChosenKey(m.key); setHover(null); }}>
            {m.label}
          </button>
        ))}
      </div>
      {hasValues && (
        <ol aria-label={compact ? metric.label + "の推移" : metric.label + "の7日推移"} className={ui.plot}>
          {list.map((d,i) => {
            const cell = cellOf(d);
            const v = cell.kind === "value" ? cell.value : null;
            const h = v == null ? 0 : v === 0 ? 1 : max > 0 ? Math.max(3, v / max * 100) : 1;
            const cellLabel = cell.kind === "value"
              ? (v === 0 ? "0" : metric.fmt(v!))
              : cell.label;
            const descText = cell.kind === "value"
              ? metric.full(cell.value)
              : missingDetail(key, cell.kind);
            const desc = d.day + " " + metric.label + " " + descText;
            return (
              <li key={d.day}>
                <button type="button" aria-label={desc} aria-pressed={hover === i} data-cell={cell.kind}
                  onClick={() => setHover(i)} onFocus={() => setHover(i)} onMouseEnter={() => setHover(i)}>
                  <span className={ui.plotLabel}>{cellLabel}</span>
                  <span className={ui.bar}><i style={{height:h+"%"}} /></span>
                  <time dateTime={d.day}>{md(d.day)}</time>
                </button>
              </li>
            );
          })}
        </ol>
      )}
      <div aria-live="polite">
        {hasValues ? (
          <>
            <p className={ui.note}>
              {selected === null || selectedCell === null
                ? "日付を選ぶと詳しい値や内訳を表示します。"
                : selected.day + "　" + metric.label + "　" +
                  (selectedCell.kind === "value"
                    ? metric.full(selectedCell.value)
                    : missingDetail(key, selectedCell.kind)) +
                  (selectedDetail ? `（${selectedDetail}）` : "")}
            </p>
            {selected && isPub && selected.zero_reason && selectedCell?.kind !== "unconfirmed" && (
              <p className={ui.note}>{selected.zero_reason}</p>
            )}
            {zeroNotes.map((d) => (
              <p key={d.day} className={ui.note}>
                {md(d.day)}（0件）：{d.zero_reason}
              </p>
            ))}
          </>
        ) : (
          <p className={ui.note}>{metric.label}の記録はまだありません。</p>
        )}
      </div>
    </section>
  );
}
