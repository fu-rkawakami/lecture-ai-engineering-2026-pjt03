"use client";
import { useState } from "react";
import ui from "./insights.module.css";

type Key = "received" | "published" | "seconds" | "cost";

const METRICS: { key: Key; label: string; fmt: (v: number) => string; full: (v: number) => string }[] = [
  { key: "received", label: "収集件数", fmt: (v) => (v >= 1e4 ? `${Math.round(v / 1e3)}k` : `${v}`), full: (v) => `${v.toLocaleString("ja-JP")}件` },
  { key: "published", label: "掲載件数", fmt: (v) => (v >= 1e4 ? `${Math.round(v / 1e3)}k` : `${v}`), full: (v) => `${v.toLocaleString("ja-JP")}件` },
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

export function Trend({ days }: { days: { day: string; received: number | null; published: number | null; seconds: number | null; cost: number | null }[] }) {
  const [key, setKey] = useState<Key>("received");
  const [hover, setHover] = useState<number | null>(null);
  const metric = METRICS.find((m) => m.key === key) ?? METRICS[0];
  const list = days.slice(-7);
  const max = list.reduce((a, d) => Math.max(a, d[key] ?? 0), 0);

  return (
    <section aria-label="7日推移">
      <div role="group" aria-label="表示指標" className={ui.switches}>
        {METRICS.map(m => (
          <button key={m.key} type="button" aria-pressed={key === m.key} onClick={() => setKey(m.key)}>
            {m.label}
          </button>
        ))}
      </div>
      <ol aria-label={metric.label + "の7日推移"} className={ui.plot}>
        {list.map((d,i) => {
          const v = d[key];
          const h = v === null ? 0 : v === 0 ? 1 : Math.max(3, v / max * 100);
          const desc = d.day + " " + metric.label + " " + (v === null ? "未測定" : metric.full(v));
          return (
            <li key={d.day}>
              <button type="button" aria-label={desc} aria-pressed={hover === i}
                onClick={() => setHover(i)} onFocus={() => setHover(i)} onMouseEnter={() => setHover(i)}>
                <span>{v === null ? "—" : v === 0 ? "0" : metric.fmt(v)}</span>
                <span className={ui.bar}><i style={{height:h+"%"}} /></span>
                <time dateTime={d.day}>{md(d.day)}</time>
              </button>
            </li>
          );
        })}
      </ol>
      <p className={ui.note} aria-live="polite">
        {hover === null ? "日付を選ぶと詳しい値を表示します。" :
          list[hover].day + "　" + metric.label + "　" +
          (list[hover][key] === null ? "未測定" : metric.full(list[hover][key]!))}
      </p>
    </section>
  );
}
