import { Bookmark, GraduationCap } from "lucide-react";
import type { Card } from "./api";

export const lectures = [
  "",
  "AIとコード開発",
  "基盤モデル",
  "エージェント",
  "評価",
  "検索とデータ",
  "外部連携",
  "クラウド運用",
  "MLOps",
  "追加学習",
  "費用とモデル選択",
  "業務導入",
  "セキュリティ",
  "総括",
];

export function Lecture({ card }: { card: Card }) {
  return (
    <span className="lecture">
      <GraduationCap size={16} aria-hidden />第{card.primary}回
      <span className="lecture-divider" />
      {lectures[card.primary]}
    </span>
  );
}

export type Saved = { onToggle: () => void; active: boolean };
export function Save({ saved }: { saved: Saved }) {
  return (
    <button
      type="button"
      className="save"
      aria-pressed={saved.active}
      aria-label="あとで読む"
      title={saved.active ? "あとで読むから外す" : "あとで読むに追加"}
      onClick={saved.onToggle}
    >
      <Bookmark size={20} fill={saved.active ? "currentColor" : "none"} />
    </button>
  );
}
