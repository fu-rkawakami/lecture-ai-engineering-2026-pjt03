"use client";

import { ReviewList } from "./review-list";
import { reviewRows, type FeatureBatch, type Question } from "./review-queue";
import { FeatureReview, ReviewContent, ReviewSummary } from "./review-panel";
import type { StoryBody } from "./api";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { CloudAttribution } from "./cloud-notes";
import { sourceUrl } from "./source-url";
import { Discovery, type DiscoveryReport } from "./discovery";
import { CostTable, type ApiCosts } from "./api-costs";
import { EarlyReport } from "./early-report";
import { Performance, Quality, statusLabel, type Insights } from "./insights";
import {
  RefreshCw, ExternalLink, ChevronDown, Files as FilesIcon, ChartNoAxesCombined,
  ClipboardCheck, Rss, BookOpenCheck, Settings2,
} from "lucide-react";
import { ownerHeaders } from "./owner";
import { Button } from "./ui/button";
import styles from "./operations.module.css";
import { ExclusionCheck, type Inspection } from "./inspection";
import { ChangePreview, Claims, History, duration, prompts, sourcesFor, useReviewClock } from "./review";
import ui from "./review.module.css";

type Control = {
  enabled: boolean;
  revision: number;
  source: string;
  until: string;
  limit_micro_usd: number;
  live: boolean;
};
type Source = { id: string; name: string; url: string; enabled: boolean; revision: number };
type Repair = { field: string; reason: string };

function repairLabel(repair: Repair) {
  const field = Object.hasOwn(articleFields, repair.field)
    ? articleFields[repair.field as keyof typeof articleFields] : "本文";
  const issue = new Map([
    ["NUMBER_MISMATCH", "数値・単位の不一致"],
    ["EVIDENCE_REQUIRED", "根拠不足"],
    ["CONTRADICTION", "出典との矛盾"],
    ["PREMISE_REQUIRED", "考察の前提不足"],
    ["INVALID_INFERENCE", "考察の飛躍"],
  ]).get(repair.reason) ?? "照合保留";
  return field + "の" + issue;
}

export type Draft = Partial<StoryBody> & {
  auto_repair?: Repair;
  judge?: "pass" | "hold" | "unknown";
  history?: { version: number; edition?: number; action: string; seconds: number | null; human: string; fields: string[]; at: string }[];
  id: string;
  version: number;
  date: string;
  state: string;
  editable: boolean;
  returnable?: boolean;
  edition?: number;
  previous?: Partial<Record<keyof typeof articleFields, string>>;
  release_granted?: boolean;
  release_hold?: boolean;
  manual_count?: number;
  edit_closed?: boolean;
  findings?: { field: string; position: number; category: string; reason: string }[];
  repair_comparison?: { resolved: number; persisting: number; added: number };
  approval_day?: string;
  approval_last?: string;
  approval_closed?: boolean;
  carried?: boolean;
  expired?: boolean;
  title: string;
  summary: string;
  explanation: string;
  focus: string;
  discussion: string;
  primary: number;
  topic?: string;
  why: string;
  strength: string;
  original_title: string;
  source?: string;
  url: string;
  facts: string[];
  source_version: string;
  claims: {
    field?: string;
    kind: string;
    text: string;
    verdict: string;
    reason: string;
    evidence: number[];
    premise_ids: number[];
  }[];
  flags: { claim: number; code: string }[];
  issue?: string;
  last_reason?: string;
  with_question: boolean;
  can_schedule_question?: boolean;
  question_scheduled_for?: string;
  question_missed_on?: string;
  question?: Question;
};
type ReviewRecord = {
  day: string;
  title: string;
  state: string;
  reason: string;
  check_origin?: "judge" | "validation";
  auto_repair?: Repair;
};

function ReviewLog({ label, rows }: { label: string; rows: ReviewRecord[] }) {
  return (
    <details>
      <summary>{label}</summary>
      {rows.map((r, i) => (
        <p key={i}>
          {r.day}　{r.title}　{r.state}
          {r.auto_repair && "　初稿で" + repairLabel(r.auto_repair) + "を検出"}
          {r.check_origin === "judge" && "　照合AIの判定"}
          {r.check_origin === "validation" && "　プログラムの検査"}
          　{r.reason}
        </p>
      ))}
    </details>
  );
}

type Desk = {
  insights?: Insights;
  articles: Draft[];
  preview?: boolean;
  early?: boolean;
  discovery_enabled?: boolean;
  review_count?: number;
  inspection?: Inspection;
  control: Control | null;
  sources: Source[];
  reviews: ReviewRecord[];
  product_holds?: ReviewRecord[];
  metrics: {
    published: number;
    views: number;
    web_days?: Record<string, number | null>;
    answers: number;
    last_monitor: string;
    spent_micro_usd: number;
  };
};
export type Send = (path: string, payload: object, confirmText: string, onSaved?: () => void) => Promise<void>;
type FieldValues = Record<string, string | string[] | number[]>;
const baseFields = {
  title: "見出し",
  summary: "要約",
  explanation: "解説",
  focus: "着眼点",
  discussion: "議論の問い",
};
const articleFields = {
  ...baseFields,
  detail: "詳しい内容",
  example: "活用例（架空）",
  significance: "注目する理由と注意点",
};
const questionFields = {
  situation: "状況",
  choices: "判断の選択肢",
  reasons: "理由の選択肢",
  conditions: "各案の条件",
  answer: "正解の番号（判断・理由の順に各1行、1〜3）",
  rationale: "解説",
};

const dollars = (n: number) => "$" + (n / 1_000_000).toFixed(6);

export async function admin<T>(path: string, body?: object, signal?: AbortSignal): Promise<T> {
  const r = await fetch("/api/admin/" + path, {
    method: body ? "POST" : "GET",
    headers: { ...ownerHeaders(), ...(body && { "Content-Type": "application/json" }) },
    cache: "no-store",
    credentials: "omit",
    redirect: "error",
    signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(5000)]) : AbortSignal.timeout(30000),
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!r.ok) throw r.status;
  return r.json();
}

const loadDiscovery = () => admin<DiscoveryReport>("discovery");

function Explanation({ children }: { children: ReactNode }) {
  return <p className="text-sm text-slate-600">{children}</p>;
}

function Editor({ item, send, quiz = false, setDirty, blocked }: {
  item: Draft;
  send: Send;
  quiz?: boolean;
  setDirty: (dirty: boolean) => void;
  blocked: boolean;
}) {
  const labels = quiz ? questionFields : item.detail ? articleFields : baseFields;
  const initial: FieldValues = Object.fromEntries(
    Object.keys(labels).map((key) => [
      key,
      quiz ? item.question![key as keyof typeof questionFields] : item[key as keyof typeof articleFields] ?? "",
    ]),
  );
  const [invalid, setInvalid] = useState("");
  const [values, setValues] = useState<Record<string, string>>({});
  const dirty = Object.keys(values).length > 0;
  const title = quiz ? "設問を編集" : "原稿を編集";
  return (
    <details>
      <summary>{title}{dirty && "（未保存）"}</summary>
      <form
        autoComplete="off"
        onReset={() => {
          setValues({});
          setInvalid("");
          setDirty(false);
        }}
        onSubmit={(event) => {
          event.preventDefault();
          if (blocked || !dirty) return;
          const form = new FormData(event.currentTarget);
          const changes: FieldValues = {};
          for (const k of Object.keys(labels)) {
            const text = String(form.get(k)).trim();
            const lines = text.split(/\r?\n/).map((s) => s.trim());
            if (
              !text ||
              (k === "answer" && (lines.length !== 2 || !lines.every((v) => /^[123]$/.test(v)))) ||
              (k !== "answer" && Array.isArray(initial[k]) && (lines.length !== 3 || lines.some((v) => !v)))
            ) {
              setInvalid("本文、選択肢の行数、正解の番号を確認してください。");
              return;
            }
            changes[k] =
              k === "answer" ? lines.map((v) => Number(v) - 1) : Array.isArray(initial[k]) ? lines : text;
          }
          setInvalid("");
          void send(
            "edit",
            {
              id: item.id,
              version: item.version,
              changes,
              reason: form.get("reason"),
              kind: quiz ? "question" : item.release_hold ? "release_hold" : "article",
            },
            item.release_hold
              ? "修正稿を保存し、夜間処理で原稿と同じ出典をOpenAIに送って再照合しますか？ 通過後も承認が必要です。"
              : quiz ? "設問の承認を解除して保存しますか？" : "承認を解除し、次の夜間処理で再照合しますか？",
          );
        }}
      >
        {quiz && <Explanation>各選択肢と条件は3行ずつ入力してください。</Explanation>}
        {Object.entries(labels).map(([key, label]) => {
          const v = initial[key];
          const value = Array.isArray(v)
            ? v.map((n) => (key === "answer" ? Number(n) + 1 : n)).join("\n")
            : v;
          return (
            <div key={key}>
              <label>
                {label}
                <textarea
                  name={key}
                  rows={3}
                  required
                  disabled={blocked}
                  value={values[key] ?? value}
                  onChange={(event) => {
                    const next = { ...values, [key]: event.target.value };
                    if (next[key] === value) delete next[key];
                    setValues(next);
                    setDirty(Object.keys(next).length > 0);
                  }}
                />
              </label>
              {key in values && (
                <ChangePreview before={value} after={Array.isArray(v)
                  ? values[key].trim().split(/\r?\n/).map((line) => line.trim()).join("\n")
                  : values[key].trim()} />
              )}
            </div>
          );
        })}
        <label>
          変更理由
          <textarea name="reason" maxLength={2000} rows={2} required />
        </label>
        {invalid && <p role="alert">{invalid}</p>}
        <div className="flex flex-wrap gap-2">
          <Button type="submit" disabled={!dirty || blocked}>{item.release_hold ? "修正して再照合を依頼" : "変更を保存"}</Button>
          {dirty && <Button type="reset" variant="outline">変更を戻す</Button>}
        </div>
      </form>
    </details>
  );
}

function HoldFindings({ item }: { item: Draft }) {
  const counts = item.repair_comparison;
  const labels = new Map([
    ["OUTSIDE_PREMISES", "前提にない数値"],
    ["OUTSIDE_EVIDENCE", "参照先にない数値"],
    ["VALUE_UNMATCHED", "数値が一致しません"],
    ["UNIT_DIFFERENCE", "単位が一致しません"],
  ]);
  return (
    <section className={styles.note} aria-label="製品原稿の再照合">
      <strong>{item.state === "RECHECK" ? "修正稿の再照合待ち" : "照合で確認が必要な箇所"}</strong>
      {counts && (
        <p>AI修正前後の指摘（文・項目・種類別の推定）　解消 {counts.resolved}件　継続 {counts.persisting}件　新規 {counts.added}件</p>
      )}
      {item.findings?.map((finding, i) => (
        <p key={i}>
          <b>{articleFields[finding.field as keyof typeof articleFields]}の第{finding.position}文　{labels.get(finding.category) ?? finding.category}</b>
          {finding.reason && <><br /><bdi>{finding.reason}</bdi></>}
        </p>
      ))}
      {item.state === "RECHECK"
        ? <p>確認枠に空きがある場合に夜間処理で再照合します。通過後も朝6時45分までに承認が必要です。</p>
        : item.editable
          ? <p>出典を確認し、下の「原稿を編集」から朝6時30分までに修正してください。再照合に通るまで掲載できません。</p>
          : <p>{item.edit_closed ? "朝6時30分に修正受付を締め切りました。" : (item.manual_count ?? 0) >= 3 ? "手動の再照合依頼が上限の3回に達しました。" : "夜間の原稿作成が終わり、確認枠に空きがあるときに編集できます。"}</p>}
    </section>
  );
}

function Review({ item, send, daily }: { item: Draft; send: Send; daily: boolean }) {
  const q = item.question;
  const [checked, setChecked] = useState(false);
  const [reason, setReason] = useState("");
  const needsCheck = Boolean(item.flags?.length);
  const [editingArticle, setEditingArticle] = useState(false);
  const [editingQuestion, setEditingQuestion] = useState(false);
  const [selected, setSelected] = useState<number | null>(null);
  const matched = sourcesFor(item, selected);
  const [human, setHuman] = useState("unknown");
  const audit = item.state === "AUDIT";
  const evaluate = !!item.judge && (audit || item.state === "READY" || item.state === "HELD");
  const source = sourceUrl(item.url);
  const canEdit = item.editable === true && !audit;
  const canRewrite = item.returnable === true && !audit;
  const rewriteTooLong = Array.from(reason.trim()).length > 300;
  const actions: [string, string][] = [];
  if (audit) actions.push(["assess", "判定を記録"]);
  if (item.state === "READY" && !item.approval_closed && !item.expired) {
    actions.push(["approve", q ? "記事のみ承認" : "記事を承認"]);
    if (q) actions.push(["approve_both", "記事と設問を承認"]);
  }
  if (item.state === "READY" || (item.state === "HELD" && !item.release_hold)) actions.push(["reject", "却下"]);
  if (canRewrite) actions.push(["rewrite", item.state === "REJECTED" ? "却下を取り消して差し戻し" : "差し戻し"]);
  if (item.state === "APPROVED" && q && !item.with_question && (!daily || item.facts?.length))
    actions.push(["approve_question", "設問を追加承認"]);
  const scheduleQuestion = item.state === "PUBLISHED" && item.can_schedule_question === true &&
    !item.question_scheduled_for && !item.with_question && q && item.facts?.length;
  if (scheduleQuestion) actions.push(["approve_question", "設問を承認して翌朝に追加"]);
  if (["PUBLISHED", "APPROVED"].includes(item.state)) actions.push(["hide", "取り下げ"]);
  if (item.state === "PREVIEW") actions.push(["verify", "確認済みにする"], ["remove", "取り下げ"]);
  if (item.state === "VERIFIED") actions.push(["remove", "取り下げ"]);
  const timed = !!item.judge && (actions.length > 0 || canEdit);
  const timer = useReviewClock(timed);
  const submit: Send = (path, payload, prompt) => send(
    path,
    timed ? { ...payload, review: { seconds: timer.read(), human: evaluate ? human : "unknown" } } : payload,
    prompt,
  );
  return (
    <details className={styles.story} name="active-draft" onToggle={timer.onToggle}>
      <ReviewSummary
        status={item.expired || item.approval_closed ? "EXPIRED" : item.carried ? "CARRIED" : item.state} title={item.title} primary={item.primary}
        origin={item.release_granted ? "製品ニュース" : "論文"}
        date={item.approval_closed ? item.date : item.approval_day ?? item.date} version={item.edition ?? item.version}
      />
      {item.state === "PUBLISHED" && item.question_scheduled_for && (
        <p className={styles.note}>設問は承認済みです。{item.question_scheduled_for} 朝7時の更新で追加予定です。</p>
      )}
      {item.state === "PUBLISHED" && item.question_missed_on && (
        <p className={styles.note}>{item.question_missed_on} の更新で設問を反映できませんでした。記事のみ掲載しています。</p>
      )}
      {Boolean(scheduleQuestion) && (
        <p className={styles.note}>記事のみ掲載中です。審査期限内に設問を承認すると、翌朝の更新でこの記事に追加されます。</p>
      )}
      {item.approval_day && !item.approval_closed && (
        <p className={styles.note}>
          {item.carried && "前回の締切を過ぎた原稿です。"}
          {item.approval_day} 6時45分までに承認すると、当日朝の掲載候補になります。
          {item.approval_day !== item.approval_last ? "未承認の場合は翌日に一度だけ繰り越します。" : "これ以降の繰り越しはありません。"}
        </p>
      )}
      {timed && (
        <div className={ui.tools}>
          <div>確認時間　<b>{duration(timer.elapsed)}</b>{timer.paused && "　停止中"}</div>
          <small>画面を離れるか、60秒操作しないと一時停止します。判断や変更の保存時に記録します。</small>
        </div>
      )}
      {audit && <p className={styles.note}>AIが保留した原稿です。事実確認の結果だけを記録し、掲載しません。</p>}
      {item.state === "REWRITE" && <p className={styles.note}>差し戻しを受け付けました。定期処理で改稿・再照合します。承認するまで掲載されません。</p>}
      {item.release_hold && <HoldFindings item={item} />}
      {item.issue && !item.findings?.length && <p className={styles.note}>{item.issue === "UNCHANGED" ? "改稿で変更がなかったため、元の原稿を残しました。" : item.state === "READY" || item.state === "REJECTED" ? "改稿できなかったため元の原稿を残しました（" + item.issue + "）。" : "保留理由　" + item.issue}</p>}
      {item.last_reason && <p className={styles.note}>直近の理由　{item.last_reason}</p>}
      {(item.flags ?? []).map((flag) => (
        <p className={styles.note} key={flag.code + flag.claim}>
          主張 {flag.claim}　{prompts[flag.code] ?? flag.code}を確認してください。
        </p>
      ))}
      <div className={styles.columns}>
        <section>
          <h3>原稿</h3>
          <Explanation>
            関連度 {item.strength}　{item.topic}　{item.why}
          </Explanation>
          <ReviewContent article={item} question={q} />
        </section>
        <section>
          <h3>出典と照合</h3>
          {item.source && <strong><bdi>{item.source}</bdi></strong>}
          <p><bdi>{item.original_title}</bdi></p>
          {source && (
            <a
              href={source.href}
              rel="noopener noreferrer"
              referrerPolicy="no-referrer"
              target="_blank"
              className="inline-flex max-w-full gap-2 items-center text-accent underline"
            >
              <span className="wrap-anywhere">出典を開く　{source.hostname}</span>
              <ExternalLink size={16} aria-hidden className="shrink-0" />
            </a>
          )}
          <CloudAttribution urls={[item.url]} />
          <Explanation>出典版　{item.source_version}</Explanation>
          <ol>
            {item.facts.map((fact, i) => (
              <li key={i} className={ui.fact} data-current={matched.includes(i)}>{fact}</li>
            ))}
          </ol>
        </section>
      </div>
      <Claims item={item} active={selected} select={setSelected} fields={articleFields} />
      {item.auto_repair && (
        <p>初稿で{repairLabel(item.auto_repair)}を検出し、AIが修正しました。第2版は再照合を通過しています。</p>
      )}
      {item.previous && (
        <details>
          <summary>改稿前の原稿と比較</summary>
          {Object.entries(item.previous).map(([key, value]) => (
            <p key={key}><b>{articleFields[key as keyof typeof articleFields] ?? key}　</b>{value}</p>
          ))}
        </details>
      )}
      <History item={item} fields={{ ...articleFields, ...questionFields, answer: "正解" }} />
      {evaluate && (!item.release_hold || canEdit) && (
        <div className={ui.human}>
          <label>
            修正前の原稿の事実確認（{audit ? "必須" : "任意"}）
            <select value={human} onChange={(e) => setHuman(e.target.value)}>
              <option value="unknown">未判定</option>
              <option value="correct">誤りなし</option>
              <option value="error">誤りあり</option>
            </select>
          </label>
          <Explanation>この版の事実を出典と照合し、結果を選んでください。{audit
            ? "下の「判定を記録」で保存します。"
            : "承認・却下や編集とは別に集計します。"}</Explanation>
        </div>
      )}
      {canEdit && (
        <Editor item={item} send={submit} setDirty={setEditingArticle} blocked={editingQuestion} />
      )}
      {canEdit && q && (
        <Editor item={item} send={submit} quiz setDirty={setEditingQuestion} blocked={editingArticle} />
      )}
      {(editingArticle || editingQuestion) && (
        <p className={styles.note}>未保存の変更があります。先に変更を保存するか、元に戻してください。</p>
      )}
      {actions.length > 0 && (
        <div className={styles.decision}>
          {(item.state === "PREVIEW" || (needsCheck && item.state === "READY")) && (
            <label>
              <input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)} />
              {item.state === "PREVIEW"
                ? "主張と設問を出典に照らして確認しました"
                : "指摘された主張を出典と照合しました"}
            </label>
          )}
          <label>
            {canRewrite ? "判断の理由・修正指示" : "判断の理由"}{actions.some(([action]) => action.startsWith("approve")) && "（承認時は任意）"}
            <textarea
              autoComplete="off"
              maxLength={2000}
              rows={2}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
            />
          </label>
          {canRewrite && (
            <p className={styles.note}>
              差し戻す場合は、元の出典をもとに直す点を300字以内で入力してください。AIによる改稿は1記事1回、配信当日6時30分までに依頼してください。個人情報・秘密情報は入力しないでください。
              {rewriteTooLong && <strong role="alert">300字を超えるため差し戻せません。</strong>}
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            {actions.map(([action, label]) => (
              <Button
                key={action}
                variant={action.startsWith("approve") || action === "verify" || audit ? "default" : "outline"}
                disabled={
                  editingArticle || editingQuestion || (!action.startsWith("approve") && !reason.trim()) ||
                  (action === "rewrite" && rewriteTooLong) ||
                  (action === "verify" && !checked) ||
                  (audit && human === "unknown") ||
                  (action.startsWith("approve") && needsCheck && item.state === "READY" && !checked)
                }
                onClick={() =>
                  void submit(
                    action === "verify" || action === "remove" ? "pilot/decision" : "decision",
                    { id: item.id, version: item.version, action, reason: reason.trim(), confirmed: action === "rewrite" || checked },
                    action === "approve_question" && scheduleQuestion
                      ? "「" + item.title + "」の設問を承認しますか？ 翌朝7時の更新で追加されます。記事の掲載日は変わりません。"
                      : action === "rewrite"
                      ? "原稿を差し戻しますか？\n\n修正指示　" + reason.trim() +
                        "\n\nこの指示・原稿・出典をGeminiに送り、改稿をOpenAIで再照合します。出典は追加されません。改稿後に承認が必要です。"
                      : action === "reject" && item.returnable !== undefined
                      ? "「" + item.title + "」を却下しますか？ 記事と設問は掲載されず、候補と生成枠が残っていれば次の候補を試します。"
                      : (action.startsWith("approve") && human === "error" ? "事実確認は「誤りあり」です。\n" : "") +
                      "「" + item.title + "」を" + label.replace(/する$/, "") + "しますか？",
                  )
                }
              >
                {label}
              </Button>
            ))}
          </div>
        </div>
      )}
      {daily && item.release_granted === true && !item.release_hold && (
        <div className="my-5 border-t border-line pt-4">
          <Button
            type="button"
            variant="outline"
            className="text-[#8c270e] hover:bg-[#fff7f3]"
            onClick={() =>
              void send(
                "release/revoke",
                { id: item.id, version: item.version },
                "「" + item.title + "」の原稿作成・掲載の許可を撤回しますか？\n掲載と閲覧を停止し、審査用の資料を消去します。元に戻せません。",
              )
            }
          >
            原稿作成・掲載の許可を撤回
          </Button>
        </div>
      )}
    </details>
  );
}

function Files({ path, send }: { path: "setup" | "trial" | "resolve"; send: Send }) {
  const [error, setError] = useState(false);
  const names =
    path === "resolve"
      ? { receipt: "照合記録" }
      : path === "setup"
        ? { permit: "利用許可", prior: "前回の取得状態", exclusions: "除外記録" }
        : { config: "試読設定" };
  return (
    <form
      autoComplete="off"
      onSubmit={async (e) => {
        e.preventDefault();
        const data = new FormData(e.currentTarget);
        const payload: Record<string, unknown> = {};
        setError(false);
        try {
          for (const k of Object.keys(names)) {
            const file = data.get(k);
            if (!(file instanceof File) || !file.size || file.size > 3_000_000) throw Error();
            payload[k] = JSON.parse(await file.text());
          }
          if (path === "trial") {
            if (data.get("course_only") !== "on") throw Error();
            const config = payload.config;
            if (!config || typeof config !== "object" || Array.isArray(config)) throw Error();
            payload.config = { ...config, course_only: true };
          }
          const limit = { setup: 3_000_000, trial: 300_000, resolve: 24_000 }[path];
          if (new TextEncoder().encode(JSON.stringify(payload)).length > limit) throw Error();
        } catch {
          setError(true);
          return;
        }
        await send(path, payload, "選択したJSONをAWSに登録しますか？");
      }}
    >
      <Explanation>非公開のJSONを選びます。認証情報やAPIキーを含めないでください。</Explanation>
      {path === "trial" && (
        <label>
          <input type="checkbox" name="course_only" required />
          参加者全員がAIE2026の受講生であることを確認し、氏名やメールアドレスを登録しない試読専用アカウントを用意しました。
        </label>
      )}
      {Object.entries(names).map(([k, v]) => (
        <label key={k}>
          {v}
          <input type="file" name={k} accept=".json" required />
        </label>
      ))}
      {error && <p role="alert">JSONの形式と容量を確認してください。</p>}
      <Button>登録する</Button>
    </form>
  );
}

function SourceEditor({ source, send }: { source?: Source; send: Send }) {
  return (
    <details>
      <summary>{source ? (source.enabled ? "有効　" : "停止　") + source.name : "情報源を追加"}</summary>
      <form
        autoComplete="off"
        onSubmit={(e) => {
          e.preventDefault();
          const data = new FormData(e.currentTarget);
          void send(
            "source",
            {
              id: source?.id ?? "",
              revision: source?.revision ?? 0,
              name: data.get("name"),
              url: data.get("url"),
              enabled: data.has("enabled"),
            },
            "情報源の台帳を更新しますか？",
          );
        }}
      >
        <label>
          表示名
          <input name="name" required maxLength={60} defaultValue={source?.name} />
        </label>
        <label>
          RSSのURL
          <input type="url" name="url" required pattern="https://.+" defaultValue={source?.url} />
        </label>
        <label>
          <input type="checkbox" name="enabled" defaultChecked={source?.enabled} />
          台帳で有効にする
        </label>
        <Button>保存</Button>
      </form>
    </details>
  );
}

function ReviewQueue({ desk, batch, send, daily }: {
  desk?: Desk; batch?: FeatureBatch | null; send: Send; daily: boolean;
}) {
  const rows = reviewRows(desk?.articles ?? [], batch);
  const partial = !desk || batch === null;
  return (
    <section aria-label="原稿の確認" className={styles.queue}>
      <h2>原稿管理{partial && <small className={styles.count}>一部のみ</small>}</h2>
      <Explanation>
        {desk?.preview
          ? "出典・設問を確認できます。ここでの確認や取り下げは本人のプレビューだけに反映されます。"
          : batch
            ? "日次原稿は6時45分までの承認で朝7時の掲載候補に。製品特集は承認後すぐに本人用に掲載します。"
            : "出典と照合して承認してください。6時45分までの承認分が朝7時の掲載候補です。"}
      </Explanation>
      {!desk && <p role="alert">日次原稿を取得できませんでした。「更新」で再確認してください。</p>}
      {batch === null && <p role="alert">製品特集を取得できませんでした。「更新」で再確認してください。</p>}
      <ReviewList rows={rows} send={send} partial={partial}>
        {(row, submit) => row.kind === "feature"
          ? <FeatureReview row={row} send={submit} />
          : <Review item={row.item} send={submit} daily={daily} />}
      </ReviewList>
    </section>
  );
}

const tabs = ["原稿", "運転実績", "AI評価", "情報源", "試読", "設定"] as const;
type Section = (typeof tabs)[number];

const sectionIcons = {
  "原稿": FilesIcon, "運転実績": ChartNoAxesCombined, "AI評価": ClipboardCheck,
  "情報源": Rss, "試読": BookOpenCheck, "設定": Settings2,
};

export function Operations({ privateFeatures, pilot, actions }: {
  privateFeatures: boolean; pilot: boolean; actions: ReactNode;
}) {
  const archive = privateFeatures && pilot;
  const withFeatures = privateFeatures && !pilot;
  const [stale, setStale] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [batch, setBatch] = useState<FeatureBatch | null>();
  const endpoint = archive ? "pilot/desk" : "desk";
  const [section, setSection] = useState<Section>("原稿");
  const [desk, setDesk] = useState<Desk>();
  const [costs, setCosts] = useState<ApiCosts>();
  const costPanel = useRef<HTMLDivElement>(null);
  const revealCosts = useRef(false);
  useEffect(() => {
    if (costs && revealCosts.current) {
      revealCosts.current = false;
      costPanel.current?.scrollIntoView({ block: "nearest" });
    }
  }, [costs]);
  const [notice, setNotice] = useState("");
  const [results, setResults] = useState<{ version: string; closed: boolean }>();
  const [report, setReport] = useState("");
  const [busy, setBusy] = useState(false);
  const locked = useRef(false);
  const heading = useRef<HTMLHeadingElement>(null);

  async function perform(task: () => Promise<string>) {
    if (locked.current) return;
    locked.current = true;
    setBusy(true);
    setNotice("");
    try {
      setNotice(await task());
    } catch (e) {
      if (e === 401 || e === 403) {
        setDesk(undefined);
        setBatch(undefined);
      }
      setNotice(
        e === 409
          ? "状態が変わりました。最新の情報に更新してから操作してください。"
          : e === 400
            ? "入力内容を確認してください。"
            : e === 401 || e === 403
              ? "操作権限を確認できません。ログインし直してください。"
              : "処理結果を確認できません。再送せず、最新の情報に更新してください。",
      );
    } finally {
      locked.current = false;
      setBusy(false);
    }
  }

  const refresh = () =>
    perform(async () => {
      setResults(undefined);
      setReport("");
      setCosts(undefined);
      const [daily, features] = await Promise.allSettled([
        admin<Desk>(endpoint),
        withFeatures ? admin<FeatureBatch>("products/desk") : undefined,
      ]);
      for (const result of [daily, features]) {
        if (result.status === "rejected" && [401, 403].includes(result.reason)) throw result.reason;
      }
      const latest = daily.status === "fulfilled" ? daily.value : undefined;
      const special = features.status === "fulfilled" ? features.value : null;
      if (stale && (!latest || special === null)) {
        return "再取得できませんでした。原稿を更新するまで操作を停止しています。";
      }
      setStale(false);
      setDesk(latest);
      setBatch(special);
      if (!latest || (!latest.insights && (section === "運転実績" || section === "AI評価"))) setSection("原稿");
      if (!latest && !special) return "原稿を取得できませんでした。「更新」で再確認してください。";
      return "";
    });

  const send: Send = async (path, payload, confirmText, onSaved) => {
    if (locked.current || stale || !window.confirm(confirmText)) return;
    let advanced = false;
    await perform(async () => {
      const feature = path === "products/decision";
      let saved = false;
      try {
        const r = await admin<{ ok: boolean }>(path, payload);
        if (!r.ok) throw Error();
        saved = true;
        if (feature) {
          setBatch(await admin<FeatureBatch>("products/desk"));
          const updated = await admin<Desk>(endpoint).catch(error => {
            if (error === 401 || error === 403) throw error;
            return undefined;
          });
          if (!updated) return "判断を保存しました。掲載件数を再取得できなかったため、「更新」で確認してください。";
          setDesk(updated);
        } else {
          setResults(undefined);
          setReport("");
          setCosts(undefined);
          setDesk(await admin<Desk>(endpoint));
        }
        if (onSaved) {
          advanced = true;
          onSaved();
        }
        return "更新しました。";
      } catch (error) {
        if (saved && (error === 401 || error === 403)) {
          setBatch(undefined);
          setDesk(undefined);
          return "保存しました。最新の情報を確認するにはログインし直してください。";
        }
        // Do not remount unrelated edits after a confirmed save followed by a failed read.
        // Remove the affected row and block writes until the next successful refresh.
        if (saved && (feature || path === "decision") && "id" in payload) {
          if (feature) setBatch(null);
          else setDesk(d => d && { ...d, articles: d.articles.filter(a => a.id !== payload.id) });
          setStale(true);
          return "保存しましたが、表示は更新前です。「更新」で最新の原稿を取得してください。";
        }
        if (feature) setBatch(null);
        if (saved) {
          setDesk(undefined);
          return "保存しましたが、再取得できませんでした。「更新」で確認してください。";
        }
        throw error;
      }
    });
    if (!advanced) window.scrollTo(0, 0);
  };

  useEffect(() => {
    document.title = "運営画面 | AIE Journal";
    heading.current?.focus({ preventScroll: true });
    void refresh();
  }, []);

  const control = desk?.control;
  const limited = privateFeatures || desk?.early;
  const sections = tabs.filter((t) => t==="運転実績" || t==="AI評価"
    ? Boolean(desk?.insights) : !limited || t === "原稿" ||
      (t === "情報源" && desk?.discovery_enabled && !archive && !desk.preview) ||
      (t === "設定" && !archive));
  return (
    <main className={"shell " + styles.page}>
      <div className={styles.mast}>
        <div className={styles.heading}>
          <h1 ref={heading} tabIndex={-1}>
            <span lang="en">AIE Journal</span> 運営
          </h1>
          <Button variant="ghost" disabled={busy} onClick={refresh}>
            <RefreshCw size={16} />
            更新
          </Button>
        </div>
        <div className={styles.actions}>{actions}</div>
      </div>
      <div role="status" aria-live="polite">
        {busy ? "確認しています…" : notice}
      </div>
      {!desk && batch && !busy && (
        <fieldset disabled={busy || stale}>
          <ReviewQueue batch={batch} send={send} daily={false} />
        </fieldset>
      )}
      {desk && (
        <fieldset disabled={busy || stale}>
          <legend className="sr-only">記事と配信の管理</legend>
          <div className={styles.workspace}>
            <button type="button" className={styles.compact} aria-expanded={expanded}
              aria-controls="metrics" onClick={() => setExpanded(!expanded)}>
              <span>公開 {desk.metrics.published}件</span>
              <span data-warning={!!desk.metrics.last_monitor && desk.metrics.last_monitor !== "OK"}>
                監視 {statusLabel(desk.metrics.last_monitor)}
              </span>
              <b>集計・費用 <ChevronDown size={15} aria-hidden /></b>
            </button>
            <div id="metrics" className={styles.metrics}>
              <div className={styles.railLabel}>運転状況</div>
              <dl className={styles.stats}>
                <div>
                  <dt>現在公開中</dt>
                  <dd>{desk.metrics.published} 件</dd>
                </div>
                <div>
                  <dt>閲覧累計</dt>
                  <dd>{desk.metrics.views} 件</dd>
                </div>
                <div>
                  <dt>回答累計</dt>
                  <dd>{desk.metrics.answers} 件</dd>
                </div>
                <div>
                  <dt>監視</dt>
                  <dd data-warning={!!desk.metrics.last_monitor && desk.metrics.last_monitor !== "OK"}>{statusLabel(desk.metrics.last_monitor)}</dd>
                </div>
                <div>
                  <dt>
                    {control && !archive && !desk.preview ? (
                      <button
                        type="button"
                        className={styles.costToggle}
                        aria-expanded={!!costs}
                        aria-controls="api-costs"
                        onClick={() => {
                          if (costs) return setCosts(undefined);
                          void perform(async () => {
                            const startY = window.scrollY;
                            const data = await admin<ApiCosts>("costs");
                            // Compare before inserting the table changes browser scroll anchoring.
                            revealCosts.current = Math.abs(window.scrollY - startY) < 64;
                            setCosts(data);
                            setDesk(current => current && {
                              ...current,
                              metrics: { ...current.metrics, spent_micro_usd: data.total.today },
                            });
                            return "";
                          });
                        }}
                      >
                        本日のAPI費用 · {costs ? "閉じる" : "内訳"}
                      </button>
                    ) : "本日のAPI費用"}
                  </dt>
                  <dd>{dollars(desk.metrics.spent_micro_usd)}</dd>
                </div>
              </dl>
            </div>
            <div
              className={styles.tabs}
              role="group"
              aria-label="運営メニュー"
              onKeyDown={(event) => {
                if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
                const buttons = Array.from(event.currentTarget.querySelectorAll("button"));
                const index = buttons.findIndex((button) => button === event.target);
                if (index < 0) return;
                // Only explicit activation changes the section and unmounts the current form.
                const vertical = getComputedStyle(event.currentTarget).flexDirection === "column";
                if (!vertical && (event.key === "ArrowUp" || event.key === "ArrowDown")) return;
                let next;
                switch (event.key) {
                  case "ArrowDown":
                  case "ArrowRight": next = (index + 1) % buttons.length; break;
                  case "ArrowUp":
                  case "ArrowLeft": next = (index + buttons.length - 1) % buttons.length; break;
                  case "Home": next = 0; break;
                  case "End": next = buttons.length - 1; break;
                  default: return;
                }
                event.preventDefault();
                buttons[next].focus();
              }}
            >
              <div className={styles.railLabel}>運営メニュー</div>
              {sections.map(t => {
                const Icon = sectionIcons[t];
                return (
                  <button key={t} aria-pressed={section === t} onClick={() => {
                    setSection(t);
                    if (window.matchMedia("(min-width: 1160px)").matches) window.scrollTo(0, 0);
                  }}>
                    <Icon size={18} strokeWidth={1.8} aria-hidden />
                    {t}
                  </button>
                );
              })}
            </div>
            <div className={styles.mainPanel}>
              <div id="api-costs" ref={costPanel} className={styles.costPanel}>{!archive && !desk.preview && costs && <CostTable data={costs} />}</div>
              <p className={styles.note}>
                {desk.preview
                  ? "本人限定の実論文プレビューです。確認しても日次記事には掲載されません。"
                  : control
                    ? (limited ? "本人限定　／　" : "") +
                      (control.enabled && control.live ? "日次処理が有効" : "停止中") +
                      "　／　" +
                      control.source +
                      (control.live ? "" : "　AWSの定期起動が無効です")
                    : limited
                      ? "記事の準備中です。"
                      : "配信は未設定です。設定から利用許可と前回の取得状態を登録してください。"}
              </p>
              {section === "運転実績" && desk.insights && (
                <>
                  <Performance data={desk.insights} />
                  {desk.early && <EarlyReport load={() => admin("early-report")} />}
                </>
              )}
              {section === "AI評価" && desk.insights && <Quality data={desk.insights} />}
              {section === "原稿" && (
                <>
                  <ReviewQueue desk={desk} batch={batch} send={send} daily={(!limited || !!desk.discovery_enabled) && !desk.preview} />
                  {desk.inspection && !desk.preview && <ExclusionCheck early={Boolean(limited)} data={desk.inspection} send={send} busy={busy} />}
                  {!!desk.product_holds?.length && (
                    <ReviewLog
                      label={`製品ニュースの照合保留（今回${desk.product_holds.length}件）`}
                      rows={desk.product_holds}
                    />
                  )}
                  {desk.reviews.length > 0 && (
                    <ReviewLog
                      label={`論文の除外・保留の記録（最新${desk.reviews.length}件 / 全${desk.review_count ?? desk.reviews.length}件）`}
                      rows={desk.reviews}
                    />
                  )}
                </>
              )}
              {section === "情報源" && (
                <>
                  {(!limited || desk.discovery_enabled) && !pilot && !desk.preview && !busy && (
                    <Discovery
                      load={loadDiscovery}
                      register={(data, confirmation) => send("discovery/primary", data, confirmation)}
                      manage={(data, confirmation) => send("discovery/rules", data, confirmation)}
                    />
                  )}
                  {!limited && <>
                  <h2>情報源の審査台帳</h2>
                  <Explanation>
                    この台帳で有効にしただけでは取得やAIへの送信は始まりません。
                  </Explanation>
                  {(desk.sources ?? []).map((s) => (
                    <SourceEditor key={s.id + ":" + s.revision} source={s} send={send} />
                  ))}
                  <SourceEditor send={send} />
                  </>}
                </>
              )}
              {section === "試読" && (
                <>
                  <h2>試読の管理</h2>
                  <Explanation>予備試読も本試読もAIE2026の受講生限定です。講義Slackでは募集だけを行い、アプリの追加や別のワークスペースへの誘導は行いません。</Explanation>
                  {desk.metrics.web_days && Object.keys(desk.metrics.web_days).length > 0 && (
                    <details>
                      <summary>試読後の通常Web閲覧</summary>
                      <p>通常の閲覧者が記事詳細を開いた延べ件数です。試験番号とは結び付けません。記録のない日は、観測できたかを確認してから集計してください。</p>
                      {Object.entries(desk.metrics.web_days).map(([day,n]) => (
                        <p key={day}>{day}　{n === null ? "記録なし" : n + "件"}</p>
                      ))}
                    </details>
                  )}
                  <details>
                    <summary>試読設定を登録</summary>
                    <Files path="trial" send={send} />
                  </details>
                  <details>
                    <summary>参加の撤回</summary>
                    <form
                      onSubmit={(e) => {
                        e.preventDefault();
                        void send(
                          "withdraw",
                          { subject: new FormData(e.currentTarget).get("subject") },
                          "この参加者の試読を停止しますか？",
                        );
                      }}
                    >
                      <label>
                        対象者の識別子（sub）
                        <input name="subject" required autoComplete="off" />
                      </label>
                      <Button variant="outline">参加を撤回する</Button>
                    </form>
                  </details>
                  <Button
                    className="mt-5"
                    variant="outline"
                    onClick={() =>
                      void perform(async () => {
                        setResults(undefined);
                        setReport("");
                        setResults(await admin<{ version: string; closed: boolean }>("results"));
                        return "";
                      })
                    }
                  >
                    試読の集計を表示
                  </Button>
                  <Explanation>最終試読日の翌日から、利用期限までに集計してください。</Explanation>
                  {results && (
                    <>
                      <pre className="my-4 bg-slate-50 p-4 whitespace-pre-wrap text-sm">
                        {JSON.stringify(results, null, 2)}
                      </pre>
                      {results.closed ? (
                        <p>教材・回答は削除済みです。</p>
                      ) : (
                        <Button
                          variant="outline"
                          onClick={() =>
                            void send(
                              "trial/close",
                              { version: results.version },
                              "表示中の集計だけを残し、教材と参加者全員の回答を削除しますか？ この操作は元に戻せません。",
                            )
                          }
                        >
                          集計を確定し、教材と回答を削除
                        </Button>
                      )}
                    </>
                  )}
                </>
              )}
              {section === "設定" && (
                <>
                  <h2>日次配信</h2>
                  {control ? (
                    <>
                      <p>利用期限　{control.until}</p>
                      <p>1日の上限　{dollars(control.limit_micro_usd)}</p>
                      <Button
                        variant="outline"
                        disabled={!control.enabled && !control.live}
                        onClick={() =>
                          void send(
                            "control",
                            {
                              revision: control.revision,
                              enabled: !control.enabled,
                            },
                            control.enabled
                              ? "日次配信を停止しますか？"
                              : "日次配信を再開しますか？ 推論費用が発生する場合があります。",
                          )
                        }
                      >
                        {control.enabled ? "一時停止する" : "再開する"}
                      </Button>
                      {!limited && control.enabled && (
                        <details className="mt-5">
                          <summary>運転と費用の記録</summary>
                          <Button
                            variant="outline"
                            onClick={() =>
                              void perform(async () => {
                                setReport("");
                                setReport(JSON.stringify(await admin("report"), null, 2));
                                return "";
                              })
                            }
                          >
                            日次報告を表示
                          </Button>
                          {report && (
                            <pre className="my-4 bg-slate-50 p-4 whitespace-pre-wrap text-sm">{report}</pre>
                          )}
                        </details>
                      )}
                      <details className="mt-5">
                        <summary>要照合の記録を反映</summary>
                        <Files path="resolve" send={send} />
                      </details>
                    </>
                  ) : !limited && <Files path="setup" send={send} />}
                </>
              )}
            </div>
          </div>
        </fieldset>
      )}
    </main>
  );
}
