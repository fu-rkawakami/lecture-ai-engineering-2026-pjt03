"use client";

import { useEffect, useRef, useState, type SyntheticEvent } from "react";
import type { Draft } from "./review-model";
import ui from "./review.module.css";

export const prompts: Record<string, string> = {
  actor: "実施主体と役割",
  comparison: "比較条件と優劣の範囲",
  cause: "因果関係と他の要因",
};

export const duration = (total: number) =>
  Math.floor(total / 60) + "分" + String(total % 60).padStart(2, "0") + "秒";

// One open draft at a time (details[name]). Keep the clock in memory until an
// explicit decision or edit. No activity log, article text or timer goes to disk.
// When liveDisplay is false, callers read time via read() (elapsed/paused stay initial).
export function useReviewClock(enabled: boolean, liveDisplay = true) {
  const [opened, setOpened] = useState(false);
  const measured = useRef(0);
  const flushRef = useRef<(() => void) | null>(null);
  const [elapsed, setElapsed] = useState(0);
  const [paused, setPaused] = useState(false);
  const read = () => {
    flushRef.current?.();
    return Math.min(7200, Math.floor(measured.current / 1000));
  };

  useEffect(() => {
    if (!enabled || !opened) return;
    let last = performance.now();
    let active = document.visibilityState === "visible" && document.hasFocus();
    let until = last + 60_000;
    function update() {
      const now = performance.now();
      if (active) measured.current += Math.max(0, Math.min(now, until) - last);
      last = now;
    }
    flushRef.current = update;
    function tick() {
      update();
      setElapsed(Math.min(7200, Math.floor(measured.current / 1000)));
      setPaused(!active || last >= until || Math.min(7200, Math.floor(measured.current / 1000)) === 7200);
    }
    function signal() {
      update();
      active = document.visibilityState === "visible" && document.hasFocus();
      until = last + 60_000;
      if (liveDisplay) tick();
    }
    const events = ["pointerdown", "keydown", "input", "scroll", "focus", "blur"];
    for (const name of events) window.addEventListener(name, signal, { passive: true });
    document.addEventListener("visibilitychange", signal);
    const interval = liveDisplay ? window.setInterval(tick, 500) : null;
    return () => {
      update();
      flushRef.current = null;
      for (const name of events) window.removeEventListener(name, signal);
      document.removeEventListener("visibilitychange", signal);
      if (interval !== null) window.clearInterval(interval);
    };
  }, [enabled, opened, liveDisplay]);

  function onToggle(e: SyntheticEvent<HTMLDetailsElement>) {
    if (e.target === e.currentTarget) setOpened(e.currentTarget.open);
  }
  return { onToggle, elapsed, paused, read };
}

// Compare code points, not UTF-16 units. The unchanged prefix and suffix stay visible.
export function ChangePreview({ before, after }: { before: string; after: string }) {
  if (before === after) return null;
  const a = Array.from(before);
  const b = Array.from(after);
  const common = Math.min(a.length, b.length);
  let start = 0;
  let end = 0;
  while (start < common && a[start] === b[start]) start++;
  while (start + end < common && a[a.length - end - 1] === b[b.length - end - 1]) end++;
  const prefix = a.slice(0, start).join("");
  const suffix = a.slice(a.length - end).join("");
  return (
    <dl className={ui.diff}>
      <div>
        <dt>変更前</dt>
        <dd>{prefix}<del>{a.slice(start, a.length - end).join("")}</del>{suffix}</dd>
      </div>
      <div>
        <dt>変更後</dt>
        <dd>{prefix}<mark>{b.slice(start, b.length - end).join("")}</mark>{suffix}</dd>
      </div>
    </dl>
  );
}

export function sourcesFor(item: Draft, index: number | null) {
  if (index === null) return [];
  const c = item.claims[index];
  if (!c) return [];
  return [...new Set(c.kind === "fact" ? c.evidence :
    (c.premise_ids ?? []).flatMap((id) => item.claims[id]?.evidence ?? []))];
}

export function Claims({ item, active, select, fields, idPrefix, open, onOpenChange }: {
  item: Draft;
  active: number | null;
  select: (index: number | null) => void;
  fields: Record<string, string>;
  idPrefix?: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  if (!item.claims.length) return null;
  const flagCount = item.claims.filter((_, i) =>
    (item.flags ?? []).some((flag) => flag.claim === i + 1),
  ).length;
  return (
    <details
      className={ui.claims}
      open={open}
      onToggle={(e) => {
        if (e.target === e.currentTarget) onOpenChange(e.currentTarget.open);
      }}
    >
      <summary>
        主張ごとの判定（{item.claims.length}件
        {flagCount > 0 ? `・要照合 ${flagCount}件` : ""}）
      </summary>
      <p className="text-sm text-slate-600">
        {item.facts.length
          ? "主張を選ぶと、判定理由と対応する出典が表示されます。"
          : "出典の確認期間が終了しました。"}
      </p>
      {item.claims.map((c, i) => {
        const selected = active === i;
        const flags = (item.flags ?? []).filter((flag) => flag.claim === i + 1);
        return (
          <div className={ui.claim} key={i}>
            <button
              id={idPrefix ? `${idPrefix}-claim-${i}` : undefined}
              type="button"
              aria-label={"主張 " + (i + 1)}
              aria-expanded={selected}
              onClick={() => select(selected ? null : i)}
            >
              <b>
                主張 {i + 1}　{c.field && fields[c.field]}
                {flags.length > 0 && <span>要照合</span>}
              </b>
              <span>{c.text}</span>
              <span className={ui.verdict}>
                {c.kind === "fact" ? "事実" : "考察"}・{c.verdict}　{selected ? "−" : "＋"}
              </span>
            </button>
            {selected && (
              <div className={ui.details}>
                <p className={ui.reason}>{c.reason}</p>
                {flags.map(({ code }) => <b key={code}>{prompts[code] ?? code}を確認</b>)}
                {c.premise_ids?.map((n) => (
                  <blockquote key={n}><b>前提の主張 {n + 1}</b>{item.claims[n]?.text}</blockquote>
                ))}
                {sourcesFor(item, i).map((n) => item.facts[n] && (
                  <blockquote key={n}><b>出典 {n + 1}</b>{item.facts[n]}</blockquote>
                ))}
              </div>
            )}
          </div>
        );
      })}
    </details>
  );
}

const actions: Record<string, string> = {
  approve: "記事承認", approve_both: "記事・設問承認", approve_question: "設問承認",
  rewrite: "差し戻し", ai_rewrite: "AI改稿", assess: "事実確認", reject: "却下", hide: "取り下げ", edit_article: "原稿修正", edit_question: "設問修正",
};
const result: Record<string, string> = { correct: "誤りなし", error: "誤りあり", unknown: "未判定" };
const displayTime = new Intl.DateTimeFormat("ja-JP", {
  timeZone: "Asia/Tokyo", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit",
});

export function History({ item, fields }: { item: Draft; fields: Record<string,string> }) {
  if (!item.history?.length) return null;
  return (
    <details>
      <summary>判断の履歴（{item.history.length}件）</summary>
      <div className={ui.history}>
        {item.history.map((h) => (
          <div key={`${h.version}:${h.action}:${h.at}`}>
            <time dateTime={h.at}>{displayTime.format(new Date(h.at))}</time>
            <b>v{h.edition ?? h.version}　{actions[h.action] ?? h.action}</b>
            {h.fields.length > 0 && <span>{h.fields.map((key) => fields[key] ?? key).join("・")}</span>}
            <span>{result[h.human] ?? "未判定"}　{h.seconds === null ? "未計測" : duration(h.seconds)}</span>
          </div>
        ))}
      </div>
    </details>
  );
}
