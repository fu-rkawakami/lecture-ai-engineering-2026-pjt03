"use client";

import { freshnessLabel, type FreshnessHours } from "./freshness";

import { useState } from "react";
import styles from "./discovery.module.css";

type Preview = {
  day: string; hours?: FreshnessHours; manualNow?: number;
  product: string; release: string; announced: string;
};

function containsLabel(title: string, label: string) {
  const escaped = label.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return new RegExp(`(?:^|[^a-z0-9])${escaped}(?![a-z0-9]|\\.\\d)`, "i").test(title);
}

function checkTime({ day, hours, manualNow, announced }: Preview, timestamp: string) {
  const parts = /^(\d{4}-\d{2}-\d{2})T(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/.exec(timestamp);
  const at = Date.parse(timestamp);
  if (!parts || !Number.isFinite(at) || new Date(parts[1]).toISOString().slice(0, 10) !== parts[1]) {
    return "公開時刻には日付と時差を含めてください。例　2026-12-16T09:00+09:00";
  }
  if (announced && parts[1] !== announced) return "資料に記載された日付と公開日が違います。";
  const age = Date.parse(day + "T07:00:00+09:00") - at;
  if (age < 0) return "掲載予定時刻より後の発表です。";
  if (at > (manualNow ?? Date.now())) return manualNow === undefined ? "現時点では発表前です。" : "仮想時刻では発表前です。";
  if (!hours || !Number.isFinite(age)) return "鮮度の基準を確認できません。";
  return `掲載時点で公開から${freshnessLabel(hours)}${age > hours * 3600_000 ? "を超えます" : "以内です"}。`;
}

export function SourcePreview(props: Preview) {
  const { day, product, release } = props;
  const [title, setTitle] = useState("");
  const [timestamp, setTimestamp] = useState("");
  const missing = [product, release].filter((label) => label && !containsLabel(title, label));

  return (
    <details className={styles.preview}>
      <summary>見出しと公開時刻を事前確認（任意）</summary>
      <p>この欄の入力は送信・保存しません。実際の照合は登録後に原文で行います。</p>
      <label>出典の見出し
        <input maxLength={512} value={title} onChange={(e) => setTitle(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter") e.preventDefault(); }} />
      </label>
      <label>公開時刻（時差付き）
        <input placeholder="2026-12-16T09:00+09:00" maxLength={32} value={timestamp}
          onChange={(e) => setTimestamp(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter") e.preventDefault(); }} />
      </label>
      <div role="status">
        {title.trim() && <p>{!product || !release ? "上の製品名と版を入力してください。"
          : missing.length ? `見出しに「${missing.join("」「")}」が見つかりません。`
          : "見出しに製品名と版があります。"}</p>}
        {timestamp.trim() && <p>{checkTime(props, timestamp.trim())}</p>}
      </div>
      <p>掲載予定　{day} 午前7時（日本時間）</p>
    </details>
  );
}
