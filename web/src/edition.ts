import type { StageCounts } from "./discovery";
import type { AdminDay } from "./insights-model";

type Edition = Omit<
  Pick<
    AdminDay,
    | "day"
    | "published"
    | "monitor"
    | "state"
    | "drafts"
    | "approved"
    | "awaiting_primary"
    | "zero_reason"
    | "funnel"
    | "received"
    | "eligible"
  >,
  "zero_reason" | "funnel"
> & {
  zero_reason?: string | null;
  funnel?: StageCounts;
};

// Compare the snapshot with the Japanese distribution clock, even on overseas devices.
// The monitor starts during 07:15. Give it that minute before asking for a refresh.
export function morning(d: Edition, snapshot: number) {
  const start = Date.parse(d.day + "T07:00:00+09:00");
  const before = snapshot < start;
  const overdue = snapshot >= start + 16 * 60_000;
  const noIssue = d.published === null;
  const missing = noIssue && (overdue || d.monitor !== null);
  return {
    missing,
    publication: !noIssue ? d.published + " 件" : missing ? "記録なし" : before ? "掲載前" : "結果待ち",
    check: d.monitor || (overdue ? "記録なし" : snapshot < start + 15 * 60_000 ? "確認前" : "結果待ち"),
    refresh: missing || (!d.monitor && overdue),
  };
}

export function outcome(d: Edition, snapshot: number) {
  const timing = morning(d, snapshot);
  if (d.published !== null) {
    return d.published === 0 ? "朝の掲載はありませんでした" : "朝に" + d.published + "件掲載しました";
  }
  if (timing.missing) return "朝の掲載結果を確認できません";
  if (d.approved) return "日次原稿を" + d.approved + "件承認済みです";
  if (d.state === "FAILED") return "原稿作成の処理が失敗しました";
  if (d.awaiting_primary) return "一次資料の確認を待っています";
  if (d.state === "RUNNING" || d.state === "WAITING") return "原稿の準備中です";
  if (d.drafts === 0) return "日次原稿はまだありません";
  if (d.drafts && d.approved === 0) return "日次原稿" + d.drafts + "件のうち、承認済みは0件です";
  return "日次原稿の結果は未記録です";
}

export function firstRunReason(d: Edition) {
  const f = d.funnel;
  if (d.state !== "DONE" && d.state !== "PARTIAL") return;
  if (f?.merged === 0) return "初回の収集では対象の候補がありませんでした。";
  if (f?.merged && f.evidence === 0)
    return "初回の候補" + f.merged + "件のうち、原稿に使える出典資料を確認できたものは0件でした。";
  if (f?.evidence && f.fresh === 0)
    return "出典資料のある" + f.evidence + "件は、いずれも掲載時の鮮度条件を満たしませんでした。";
  if (d.received === 0) return "初回の収集で、選定に回せる素材はありませんでした。";
  if (d.eligible === 0) return "初回の素材はすべて選定対象外でした。";
  if (f?.checked && f.drafted === 0)
    return "初回の照合で判定が出た" + f.checked + "件のうち、確認待ちに進んだ原稿は0件でした。";
  if (f?.generated === 0 && d.eligible)
    return "初回は選定対象" + d.eligible + "件から照合に進んだ原稿がありませんでした。";
}
