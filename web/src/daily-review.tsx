import { freshnessHours, freshnessLabel } from "./freshness";
import { damaged, draftStatus, publicationLabel, reserveLabel, slotStatus, warningCounts } from "./review-queue";
import { useEffect, useId, useRef, useState } from "react";
import { canHideDamagedDraft, isSix, reapprovalOf, sixFields, sixKeys, validSixText } from "./article-format";
import { ExternalLink } from "lucide-react";
import { Explanation, ReviewContent, ReviewSummary } from "./review-panel";
import {
  canDirectEditHold, hasMalformedCorrection, isCorrectionArticle,
} from "./correction-model";
import { CorrectionPanel, LastRevisionPanel } from "./correction-panel";
import {
  activeProposalSetIdOf,
  editorInputKind,
  hasCorrectionDraft,
  operationsDraftKey,
  rowUnsavedIndicator,
  setCorrectionDraft,
  setDecisionReasonDraft,
  setEditorDraft,
  type EditorDraft,
  type OperationsDraftStore,
  type RowDraft,
} from "./operations-drafts";
import { WarningPanel } from "./warning-review";
import {
  articleFields, editableFields, questionFields, repairLabel, type Draft, type Send, type SendCorrection, type WarningReview,
} from "./review-model";
import { CloudAttribution } from "./cloud-notes";
import { sourceKinds } from "./source-footer";
import { sourceUrl } from "./source-url";
import { resolveArticleProvenance } from "./insights-eval";
import { Button } from "./ui/button";
import styles from "./operations.module.css";
import { ChangePreview, Claims, History, prompts, sourcesFor, useReviewClock } from "./review";
import ui from "./review.module.css";

type FieldValues = Record<string, string | string[] | number[]>;

const EMPTY_VALUES: Record<string, string> = {};

// `closed` keeps what was typed after the draft stopped taking edits, only to read and discard it.
function Editor({ item, send, quiz = false, draft, onDraftChange, blocked, closed, unsentProposalWarning = false }: {
  item: Draft;
  send: Send;
  quiz?: boolean;
  draft?: EditorDraft;
  onDraftChange: (next: EditorDraft | null) => void;
  blocked: boolean;
  closed: boolean;
  unsentProposalWarning?: boolean;
}) {
  const labels = quiz ? questionFields : editableFields(item);
  const initial: FieldValues = Object.fromEntries(
    Object.keys(labels).map((key) => [
      key,
      quiz ? item.question?.[key as keyof typeof questionFields] ?? "" : item[key as keyof typeof articleFields] ?? "",
    ]),
  );
  const [invalid, setInvalid] = useState("");
  const values = draft?.values ?? EMPTY_VALUES;
  const reason = draft?.reason ?? "";
  const dirty = Object.keys(values).length > 0;
  const detailsRef = useRef<HTMLDetailsElement>(null);
  const restoredOpenRef = useRef(dirty || reason.trim().length > 0);
  useEffect(() => {
    if (restoredOpenRef.current && detailsRef.current) {
      detailsRef.current.open = true;
    }
  }, []);
  function change(nextValues: Record<string, string>, nextReason: string) {
    if (Object.keys(nextValues).length === 0 && nextReason.length === 0) {
      onDraftChange(null);
    } else {
      onDraftChange({ values: nextValues, reason: nextReason });
    }
  }
  const title = quiz ? "設問を編集" : "原稿を編集";
  return (
    <details ref={detailsRef}>
      <summary>{title}{closed ? "（未保存・保存できません）" : dirty && "（未保存）"}</summary>
      <form
        autoComplete="off"
        onReset={() => {
          change({}, "");
          setInvalid("");
        }}
        onSubmit={(event) => {
          event.preventDefault();
          if (blocked || closed || !dirty) return;
          const form = new FormData(event.currentTarget);
          const changes: FieldValues = {};
          for (const k of Object.keys(labels)) {
            const text = String(form.get(k) ?? "").trim();
            if (isSix(item) && !validSixText(k, text)) {
              setInvalid(`${sixFields[k as keyof typeof sixFields]}は前後の空白を除き1〜${k === "detail" ? 300 : 2000}字で入力してください。`);
              return;
            }
            const lines = text.split(/\r?\n/).map((s) => s.trim());
            if (
              !text || (k === "related_note" && Array.from(text).length > 100) ||
              (k === "answer" && (lines.length !== 2 || !lines.every((v) => /^[123]$/.test(v)))) ||
              (k !== "answer" && Array.isArray(initial[k]) && (lines.length !== 3 || lines.some((v) => !v)))
            ) {
              setInvalid("本文の文字数、選択肢の行数、正解の番号を確認してください。");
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
              reason,
              kind: quiz ? "question" : item.release_hold ? "release_hold" : "article",
            },
            item.release_hold
              ? unsentProposalWarning
                ? "入力中のAI修正案の採否・追加指示は破棄されます。修正稿を保存し、夜間処理で原稿と同じ出典をOpenAIに送って再照合しますか？ 通過後も承認が必要です。"
                : "修正稿を保存し、夜間処理で原稿と同じ出典をOpenAIに送って再照合しますか？ 通過後も承認が必要です。"
              : quiz ? "設問の承認を解除して保存しますか？" : "承認を解除し、次の夜間処理で再照合しますか？",
          );
        }}
      >
        {unsentProposalWarning && (
          <p className={styles.note} data-tone="action">
            注意：直接編集を保存すると、入力中のAI修正案の採否選択・追加指示は無効になり破棄されます。
          </p>
        )}
        {closed && (
          <p className={styles.note} data-tone="stop" role="alert">
            この原稿は{quiz ? "設問" : "本文"}の編集を受け付けなくなったため、保存できません。必要な内容を控えてから、入力を破棄してください。
          </p>
        )}
        {quiz && !closed && <Explanation>各選択肢と条件は3行ずつ入力してください。</Explanation>}
        {Object.entries(labels).filter(([key]) => !closed || key in values).map(([key, label]) => {
          const v = initial[key];
          const value = Array.isArray(v)
            ? v.map((n) => (key === "answer" ? Number(n) + 1 : n)).join("\n")
            : v;
          return (
            <div key={key}>
              <label>
                {label}{key === "related_note" && "（100字以内で1文）"}
                <textarea
                  name={key}
                  rows={3}
                  required
                  disabled={blocked}
                  readOnly={closed}
                  value={values[key] ?? value}
                  onChange={(event) => {
                    const next = { ...values, [key]: event.target.value };
                    if (next[key] === value) delete next[key];
                    change(next, reason);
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
        {(!closed || reason.trim()) && (
          <label>
            変更理由
            <textarea name="reason" maxLength={2000} rows={2} required readOnly={closed}
              value={reason} onChange={(event) => change(values, event.target.value)} />
          </label>
        )}
        {invalid && <p role="alert">{invalid}</p>}
        <div className="flex flex-wrap gap-2">
          {!closed && <Button type="submit" disabled={!dirty || blocked}>{item.release_hold ? "修正して再照合を依頼" : "変更を保存"}</Button>}
          {(dirty || closed) && <Button type="reset" variant="outline">{closed ? "入力を破棄" : "変更を戻す"}</Button>}
        </div>
      </form>
    </details>
  );
}

function HoldFindings({ item, hasCorrection = false }: { item: Draft; hasCorrection?: boolean }) {
  const counts = item.repair_comparison;
  const fields: Record<string, string> = isSix(item) ? sixFields : articleFields;
  const labels = new Map([
    ["OUTSIDE_PREMISES", "前提にない数値"],
    ["OUTSIDE_EVIDENCE", "参照先にない数値"],
    ["VALUE_UNMATCHED", "数値が一致しません"],
    ["UNIT_DIFFERENCE", "単位が一致しません"],
    ["DATE_ROLE_MISMATCH", "開始日や締切日など、日付の用途が出典と一致しません"],
  ]);
  return (
    <section className={styles.note} data-tone={item.state === "RECHECK" ? "action" : "stop"} aria-label="ニュース原稿の再照合">
      <strong>{item.state === "RECHECK" ? "修正稿の再照合待ち" : "照合で確認が必要な箇所"}</strong>
      {counts && (
        <p>AI修正前後の指摘（文・項目・種類別の推定）　解消 {counts.resolved}件　継続 {counts.persisting}件　新規 {counts.added}件</p>
      )}
      {item.findings?.map((finding, i) => (
        <p key={i}>
          <b>{fields[finding.field]}の第{finding.position}文　{labels.get(finding.category) ?? finding.category}</b>
          {finding.reason && <><br /><bdi>{finding.reason}</bdi></>}
        </p>
      ))}
      {!hasCorrection && (item.state === "RECHECK"
        ? <p>確認枠に空きがある場合に夜間処理で再照合します。通過後も朝6時45分までに承認が必要です。</p>
        : item.editable
          ? <p>出典を確認し、下の「原稿を編集」から朝6時30分までに修正してください。再照合に通るまで掲載できません。</p>
          : <p>{item.edit_closed ? "朝6時30分に修正受付を締め切りました。" : (item.manual_count ?? 0) >= 3 ? "手動の再照合依頼が上限の3回に達しました。" : "夜間の原稿作成が終わり、確認枠に空きがあるときに編集できます。"}</p>)}
    </section>
  );
}

type ReviewProps = {
  item: Draft;
  duplicateId: boolean;
  send: Send;
  sendCorrection?: SendCorrection;
  pollStopped?: boolean;
  onRefresh?: () => void;
  daily: boolean;
  sharedDaily?: boolean;
  // Changes after every reload, every approval and every reopening of the run.
  epoch?: number;
  sourceDisplayNames?: ReadonlyMap<string, string>;
  rowDraft?: RowDraft;
  onUpdateDraft?: (updater: (store: OperationsDraftStore) => OperationsDraftStore) => void;
};

export function DailyReview(props: ReviewProps) {
  return damaged(props) ? <DamagedReview {...props} /> : <ReviewForm {...props} />;
}

function DamagedReview({ item, duplicateId, send, rowDraft, onUpdateDraft }: ReviewProps) {
  const draftKey = operationsDraftKey(item, duplicateId);
  const [localReason, setLocalReason] = useState("");
  const reason = draftKey && onUpdateDraft ? (rowDraft?.decisionReason ?? "") : localReason;
  const setReason = (value: string) => {
    if (draftKey && onUpdateDraft) {
      onUpdateDraft((store) => setDecisionReasonDraft(store, draftKey, value));
    } else {
      setLocalReason(value);
    }
  };
  const canHide = canHideDamagedDraft(item, duplicateId);
  const timed = canHide && !!item.judge;
  const timer = useReviewClock(timed, false);
  const title = typeof item.title === "string" ? item.title.trim() : "";
  const id = typeof item.id === "string" ? item.id.trim() : "";
  const version = typeof item.version === "number" ? item.version : "";
  const place = !canHide ? "" : item.state === "PUBLISHED" ? "掲載中　" : item.publication_day === null ? "掲載候補なし　" : "掲載待ち　";
  function hide() {
    if (!canHide || !reason.trim()) return;
    void send("decision", {
      id: item.id, version: item.version, action: "hide", reason: reason.trim(), confirmed: false,
      ...(timed ? { review: { seconds: timer.read(), human: "unknown" } } : {}),
    }, `「${title || item.id}」を取り下げますか？\n記事ID ${item.id}\n版 ${item.version}`);
  }
  return (
    <details className={styles.story} name="active-draft" onToggle={timer.onToggle}>
      <summary>{title || "原稿"}　形式を確認できません</summary>
      <p className={styles.note} data-tone="stop" role="alert">
        {duplicateId ? "記事IDが重複しています。" : "記事の項目や版を確認できません。"}
        {canHide ? "取り下げのみ可能です。" : "操作を停止しています。"}「更新」で再取得してください。
      </p>
      <p className="wrap-anywhere">{place}記事ID {id || "確認できません"}　版 {version || "確認できません"}</p>
      {canHide && (
        <div className={styles.decision}>
          <label>
            判断の理由
            <textarea autoComplete="off" maxLength={2000} required value={reason} onChange={e => setReason(e.target.value)} />
          </label>
          <Button variant="outline" disabled={!reason.trim()} onClick={hide}>取り下げ</Button>
        </div>
      )}
    </details>
  );
}

function ReviewForm({ item, duplicateId, send, sendCorrection, pollStopped, onRefresh, daily, sharedDaily, epoch, sourceDisplayNames, rowDraft, onUpdateDraft }: ReviewProps) {
  const uid = useId();
  const q = item.question;
  const draftKey = operationsDraftKey(item, duplicateId);
  const [localDraft, setLocalDraft] = useState<RowDraft>({});
  const effectiveDraft = draftKey && onUpdateDraft ? rowDraft : localDraft;
  const updateRowDraft = (updater: (store: OperationsDraftStore) => OperationsDraftStore) => {
    if (draftKey && onUpdateDraft) {
      onUpdateDraft(updater);
    } else if (draftKey) {
      setLocalDraft((prev) => updater({ [draftKey]: prev })[draftKey] ?? {});
    }
  };
  const reason = effectiveDraft?.decisionReason ?? "";
  const setReason = (value: string) => updateRowDraft((store) => setDecisionReasonDraft(store, draftKey, value));
  const six = isSix(item);
  const fields: Record<string, string> = six ? sixFields : articleFields;
  // The earlier approval does not count here. Everything is confirmed once more.
  const again = draftStatus(item) === "REAPPROVE" ? reapprovalOf(item) : undefined;
  const unreadable = item.state === "APPROVED" && item.reapproval !== undefined && !reapprovalOf(item);
  const waiting = item.state === "READY" || !!again;
  const warnings = again ? again.warnings : item.warnings;
  const discussion = waiting && Boolean(item.discussion?.trim());
  const needsCheck = !!again || discussion || Boolean(item.flags.length);
  // Same-version refreshes can also replace a question or warning. Do not revive
  // a previous check if the original projection later returns.
  const flags = item.flags.map(f => [f.claim, f.code, item.claims[f.claim - 1]?.text]);
  const key = JSON.stringify([item.id, item.version, item.state, again?.confirmation, six,
    six ? sixKeys.map(field => item[field]) : item.discussion, flags]);
  const [human, setHuman] = useState("unknown");
  // Everything else the operator approves. The server does not recheck most of it.
  // Judgements on the text itself stay valid.
  const position = slotStatus(item);
  const reserve = reserveLabel(item);
  const publication = publicationLabel(item);
  const publicationDay = again ? again.first_day : item.publication_day;
  const publicationNote = publicationDay
    ? `候補日は、当日の再判定${sharedDaily ? "" : "や掲載枠"}によって変わることがあります。` +
      (again && again.last_day > again.first_day ? `載らなかった場合は、最長で ${again.last_day} の朝刊まで候補になります。` : "")
    : item.publication_day === undefined ? "掲載できるかどうかも確認できません。"
    : item.state === "READY" ? "今承認しても、掲載できる朝刊はありません。" : "今の条件で掲載できる朝刊はありません。";
  const slots = item.slots
    ? `${item.slots.day} 朝刊は最大${item.slots.limit}件、承認済みの掲載候補は${item.slots.approved}件です。${position}`
    : sharedDaily ? "" : "通常配信は1日3件までです。枠外の原稿は、鮮度などの条件を満たす間だけ翌朝の候補に残ります。";
  const carry = (item.carried ? "前回の締切から繰り越した原稿です。" : "") +
    (reserve && `翌日への繰越候補です。${item.approval_day}分には別の承認済み原稿があります。`) +
    (item.fact_replay ? "補完稿の掲載は当日限りです。翌日に繰り越しません。" : "");
  const terms = six || again ? JSON.stringify([item.edition, item.date, publication, item.approval_day, item.approval_last, item.approval_closed, item.expired, item.carried,
    reserve, item.fact_replay, item.slots, position, sharedDaily, human, epoch]) : "";
  // A reload keeps the identity of unchanged warnings.
  const initial = { key, terms, warnings, checked: false, lapsed: false,
    decisions: {} as Partial<Record<string, WarningReview["decision"]>> };
  const [confirmation, setConfirmation] = useState(initial);
  const lapsed = confirmation.lapsed || confirmation.checked;
  if (confirmation.key !== key || confirmation.warnings !== warnings) setConfirmation({ ...initial, lapsed });
  else if (confirmation.terms !== terms) setConfirmation({ ...confirmation, terms, checked: false, lapsed });
  const { checked, decisions } = confirmation;
  const blocked = warnings?.some(w => decisions[w.id] !== "ok");
  const counts = warningCounts(warnings, decisions);
  const articleInput = editorInputKind(effectiveDraft?.article);
  const questionInput = editorInputKind(effectiveDraft?.question);
  const activeProposalSetId = activeProposalSetIdOf(item);
  const unsentProposal = hasCorrectionDraft(effectiveDraft, activeProposalSetId);
  const unsaved = rowUnsavedIndicator({ key: draftKey ?? "", item, duplicateId }, effectiveDraft);
  const [claimsOpen, setClaimsOpen] = useState(false);
  const [selected, setSelected] = useState<number | null>(null);
  const matched = sourcesFor(item, selected);
  const audit = item.state === "AUDIT";
  const malformedCorrection = hasMalformedCorrection(item);
  const correctionArticle = isCorrectionArticle(item) ? item : null;
  const evaluate = !!item.judge && (audit || item.state === "READY" || item.state === "HELD");
  const source = sourceUrl(item.url);
  const provenance = resolveArticleProvenance(item, sourceDisplayNames);
  const hours = freshnessHours(item.freshness_hours);
  const origin = item.fact_replay ? "ニュース・事実補完" : item.release_granted ? "ニュース" : "論文";
  const canEdit = !malformedCorrection && canDirectEditHold(item) && !audit && !unreadable;
  const canEditQuestion = canEdit && !!q && !again;
  const editingArticle = canEdit ? articleInput === "changes" : !!articleInput;
  const editingQuestion = canEditQuestion ? questionInput === "changes" : !!questionInput;
  const canRewrite = item.returnable === true && !audit && !again;
  const reasonLength = Array.from(reason.trim()).length;
  const rewriteTooLong = reasonLength > 300;
  function openClaim(claimNumber: number) {
    const index = claimNumber - 1;
    if (index < 0 || index >= item.claims.length) return;
    setClaimsOpen(true);
    setSelected(index);
    window.requestAnimationFrame(() => {
      const target = document.getElementById(`${uid}-claim-${index}`);
      target?.focus({ preventScroll: true });
      target?.scrollIntoView({ block: "nearest" });
    });
  }
  const actions: [string, string][] = [];
  if (audit) actions.push(["assess", "判定を記録"]);
  if (item.state === "READY" && !item.approval_closed && !item.expired) {
    actions.push(["approve", six ? "この版を承認" : q ? "記事のみ承認" : "記事を承認"]);
    if (q) actions.push(["approve_both", "記事と設問を承認"]);
  }
  if (again) {
    actions.push(["approve", six ? "この版を再承認" : q ? "記事のみ再承認" : "記事を再承認"]);
    if (q) actions.push(["approve_both", "記事と設問を再承認"]);
  }
  if (item.state === "READY" || (item.state === "HELD" && !item.release_hold)) actions.push(["reject", "却下"]);
  if (canRewrite) actions.push(["rewrite", item.state === "REJECTED" ? "却下を取り消して差し戻し" : "差し戻し"]);
  // Without a morning to appear in, the question has nothing to join.
  if (item.state === "APPROVED" && item.publication_day !== null && !item.publication_closed && q && !item.with_question && (!daily || item.facts?.length))
    actions.push(["approve_question", "設問を追加承認"]);
  const scheduleQuestion = item.state === "PUBLISHED" && item.can_schedule_question === true &&
    !item.question_scheduled_for && !item.with_question && q && item.facts?.length;
  if (scheduleQuestion) actions.push(["approve_question", "設問を承認して翌朝に追加"]);
  if (["PUBLISHED", "APPROVED"].includes(item.state)) actions.push(["hide", "取り下げ"]);
  const timed = !!item.judge && (actions.length > 0 || canEdit);
  const timer = useReviewClock(timed, false);
  const approving = (six || !!again) && actions.some(([action]) => action === "approve");
  const verb = again ? "再承認" : "承認";
  const edition = item.edition ?? item.version;
  const submit: Send = (path, payload, confirmation) => send(
    path,
    timed ? { ...payload, review: { seconds: timer.read(), human: evaluate ? human : "unknown" } } : payload,
    confirmation,
  );
  return (
    <details className={styles.story} name="active-draft" onToggle={e => {
      timer.onToggle(e);
      // Opening another draft closes this one. Keep its judgements and edits, not its final check.
      if (approving && checked && e.target === e.currentTarget && !e.currentTarget.open)
        setConfirmation(prev => ({ ...prev, checked: false, lapsed: true }));
    }}>
      <ReviewSummary
        status={draftStatus(item)} title={item.title} primary={item.primary}
        origin={origin} position={position} reserve={reserve} publication={publication} flagCount={item.flags?.length ?? 0}
        warnings={counts} unsaved={unsaved}
        date={publication || item.approval_closed ? item.date : item.approval_day ?? item.date} version={edition}
      />
      {position && (waiting || item.publication_closed) && <p className={styles.note} data-tone="action">{position}</p>}
      {again && (
        <p className={styles.note} data-tone="action">
          <strong>もう一度承認が必要です。</strong><br />
          この承認は、現在の運転と掲載先に対するものと確認できないため、掲載に使えません。内容を確認し直して承認してください。以前の警告の判断と確認は引き継ぎません。
        </p>
      )}
      {unreadable && (
        <p className={styles.note} data-tone="stop" role="alert">再承認の情報の形式を確認できないため、再承認できません。「更新」で再取得してください。</p>
      )}
      {item.state === "APPROVED" && publication && !again && (
        <p className={styles.note} data-tone={item.publication_day === null ? "action" : undefined}>{publication}　{publicationNote}</p>
      )}
      {item.state === "PUBLISHED" && item.question_scheduled_for && (
        <p className={styles.note}>設問は承認済みです。{item.question_scheduled_for} 朝7時の更新で追加予定です。</p>
      )}
      {item.state === "PUBLISHED" && item.question_missed_on && (
        <p className={styles.note} data-tone="action">{item.question_missed_on} の更新で設問を反映できませんでした。記事のみ掲載しています。</p>
      )}
      {Boolean(scheduleQuestion) && (
        <p className={styles.note}>記事のみ掲載中です。審査期限内に設問を承認すると、翌朝の更新でこの記事に追加されます。</p>
      )}
      {hours && (
        <p className={styles.note}>この原稿の鮮度基準　掲載時点で公開から{freshnessLabel(hours)}以内。資料ごとの条件も適用されます。</p>
      )}
      {item.approval_day && !item.approval_closed && (
        <p className={styles.note} data-tone={reserve || item.carried || item.fact_replay ? "action" : undefined}>
          {reserve && <><strong>{item.approval_day}分には別の承認済み原稿があります。</strong><br /></>}
          {item.carried && "前回の締切を過ぎた原稿です。"}
          {item.approval_day} 6時45分までに承認すると、当日朝の掲載候補になります。
          {item.fact_replay ? "補完稿はこの配信日限りです。承認後も枠外なら翌日に繰り越しません。" :
            item.approval_last && item.approval_day < item.approval_last
              ? `確認待ちのまま残すと、出典の利用条件を満たす限り、${item.approval_last} 6時45分まで確認できます。`
              : "これ以降の繰り越しはありません。"}
        </p>
      )}
      {audit && <p className={styles.note}>AIが保留した原稿です。事実確認の結果だけを記録し、掲載しません。</p>}
      {item.state === "REWRITE" && <p className={styles.note}>差し戻しを受け付けました。{sharedDaily ? "次の手動処理" : "定期処理"}で改稿・再照合します。承認するまで掲載されません。</p>}
      {malformedCorrection && (
        <p className={styles.note} data-tone="stop" role="alert">
          修正情報の形式が不正なため、安全のためこの原稿の編集・すべての判断操作を停止しています。「更新」で最新状態を再取得してください。
        </p>
      )}
      {item.release_hold && <HoldFindings item={item} hasCorrection={Boolean(correctionArticle)} />}
      {correctionArticle && (item.state === "HELD" || item.state === "RECHECK") && (
        <CorrectionPanel
          item={correctionArticle}
          sendCorrection={sendCorrection}
          sharedDaily={sharedDaily}
          pollStopped={pollStopped}
          editingDirect={canEdit && (editingArticle || editingQuestion)}
          onRefresh={onRefresh}
          draft={effectiveDraft?.correction}
          onDraftChange={(next) => updateRowDraft((store) => setCorrectionDraft(store, draftKey, next))}
        />
      )}
      {correctionArticle?.correction.last_revision && (
        <LastRevisionPanel
          item={correctionArticle}
          lastRevision={correctionArticle.correction.last_revision}
        />
      )}
      {item.issue && !item.findings?.length && <p className={styles.note} data-tone={item.state === "HELD" ? "stop" : "action"}>{item.issue === "UNCHANGED" ? "改稿で変更がなかったため、元の原稿を残しました。" : item.state === "READY" || item.state === "REJECTED" ? "改稿できなかったため元の原稿を残しました（" + item.issue + "）。" : "保留理由　" + item.issue}</p>}
      {!q && item.question_issue && (
        <p className={styles.note}>
          設問なし　{item.question_issue === "NO_TOPIC" ? "出題に使える講義の論点が見つかりませんでした。"
            : item.question_issue === "ANSWER_HINT" ? "記事に正解の手がかりが含まれるため、設問を保留しました。"
            : "設問の作成または検査が完了しませんでした。"}
          <span>（{item.question_issue}）</span>
        </p>
      )}
      {item.last_reason && <p className={styles.note}>直近の理由　{item.last_reason}</p>}
      {(item.flags ?? []).map((flag) => {
        const hasClaim = flag.claim >= 1 && flag.claim <= item.claims.length;
        return (
          <div className={`${styles.note} ${styles.flagNote}`} data-tone="action" key={flag.code + ":" + flag.claim}>
            <span>主張 {flag.claim}　{prompts[flag.code] ?? flag.code}を確認してください。</span>
            {hasClaim && (
              <button type="button" className={styles.flagJump} onClick={() => openClaim(flag.claim)}>
                主張 {flag.claim} を開く
              </button>
            )}
          </div>
        );
      })}
      <div className={styles.columns}>
        <section>
          <ReviewContent article={item} question={q} primary={item.primary} selection={item} />
        </section>
        <section>
          <h3>出典と照合</h3>
          {item.source && <strong><bdi>{item.source}</bdi></strong>}
          {item.source_kind && <span>（{sourceKinds[item.source_kind]}）</span>}
          {item.source_date && <span>{item.source_date} 公開</span>}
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
          {(item.discovery_source_ids !== undefined || item.evidence_sources !== undefined) && (
            <dl className={ui.provenance} aria-label="発見経路と根拠の出典">
              {item.discovery_source_ids !== undefined && (
                <div>
                  <dt>発見経路</dt>
                  <dd>
                    {provenance.discoverySources == null
                      ? "記録なし"
                      : provenance.discoverySources.length > 0
                        ? provenance.discoverySources.map((s) => s.label).join("・")
                        : "該当なし"}
                  </dd>
                </div>
              )}
              {item.evidence_sources !== undefined && (
                <div>
                  <dt>根拠の出典</dt>
                  <dd>
                    {provenance.evidenceSources == null ? (
                      "記録なし"
                    ) : provenance.evidenceSources.length > 0 ? (
                      <ul className={ui.evidenceList}>
                        {provenance.evidenceSources.map((src, idx) => (
                          <li key={idx}>
                            {src.url ? (
                              <a
                                href={src.url}
                                rel="noopener noreferrer"
                                referrerPolicy="no-referrer"
                                target="_blank"
                                className="text-accent underline"
                              >
                                <bdi>{src.displayName}</bdi>
                              </a>
                            ) : (
                              <bdi>{src.displayName}</bdi>
                            )}
                            {src.factIndices.length > 0 && (
                              <span className={ui.factRefs}>
                                （出典 {src.factIndices.map((n) => n + 1).join("・")}）
                              </span>
                            )}
                          </li>
                        ))}
                      </ul>
                    ) : (
                      "該当なし"
                    )}
                  </dd>
                </div>
              )}
            </dl>
          )}
          <ol>
            {item.facts.map((fact, i) => (
              <li key={i} className={ui.fact} data-current={matched.includes(i)}>{fact}</li>
            ))}
          </ol>
        </section>
      </div>
      <Claims
        item={item}
        active={selected}
        select={setSelected}
        fields={fields}
        idPrefix={uid}
        open={claimsOpen}
        onOpenChange={(nextOpen) => {
          setClaimsOpen(nextOpen);
          if (!nextOpen) setSelected(null);
        }}
      />
      {warnings && (
        <WarningPanel warnings={warnings} decisions={decisions}
          choose={({ id, decision }) => setConfirmation(prev => ({
            ...prev, decisions: { ...prev.decisions, [id]: decision },
          }))} />
      )}
      {item.auto_repair && (
        <p>初稿で{repairLabel(item.auto_repair, fields)}を検出し、AIが修正しました。第2版は再照合を通過しています。</p>
      )}
      {item.previous && (
        <details>
          <summary>改稿前の原稿と比較</summary>
          {(six ? sixKeys : Object.keys(item.previous)).map(key => (
            <p key={key}><b>{fields[key] ?? key}　</b>{item.previous?.[key as keyof typeof articleFields]}</p>
          ))}
        </details>
      )}
      <History item={item} fields={six ? sixFields : { ...articleFields, ...questionFields, answer: "正解" }} />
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
      {canEdit && again && (
        <p className={styles.note}>本文を保存すると承認が外れ、再照合に回ります。通過後に改めて承認が必要です。</p>
      )}
      {(canEdit || editingArticle) && (
        <Editor
          closed={!canEdit}
          item={item}
          send={submit}
          draft={effectiveDraft?.article}
          onDraftChange={(next) => updateRowDraft((store) => setEditorDraft(store, draftKey, "article", next))}
          blocked={editingQuestion}
          unsentProposalWarning={unsentProposal && Boolean(correctionArticle) && item.state === "HELD"}
        />
      )}
      {(canEditQuestion || editingQuestion) && (
        <Editor
          closed={!canEditQuestion}
          item={item}
          send={submit}
          quiz
          draft={effectiveDraft?.question}
          onDraftChange={(next) => updateRowDraft((store) => setEditorDraft(store, draftKey, "question", next))}
          blocked={editingArticle}
        />
      )}
      {(editingArticle || editingQuestion) && (
        <p className={styles.note} data-tone="action">{(editingArticle && !canEdit) || (editingQuestion && !canEditQuestion)
          ? "保存できない入力が残っています。入力を破棄すると、ほかの操作ができます。"
          : "未保存の変更があります。先に変更を保存するか、元に戻してください。"}</p>
      )}
      {actions.length > 0 && (
        <div className={styles.decision}>
          {approving && (
            <section id={`${uid}-approval`} className={ui.approval} aria-label="承認する内容">
              <h3>承認する内容</h3>
              <dl>
                <div><dt>題名</dt><dd>{item.title}</dd></div>
                <div><dt>版</dt><dd>原稿 v{edition}</dd></div>
                <div><dt>掲載先</dt><dd>{sharedDaily ? "本人用・手動運転の読者画面" : "日次配信の読者画面"}</dd></div>
                <div><dt>元の配信予定日</dt><dd>{item.date}</dd></div>
                <div><dt>掲載候補日</dt><dd>
                  <b>{publicationDay ? `${publicationDay}（予定）` : publicationDay === null ? "掲載候補なし" : "不明"}</b>　{publicationNote}
                </dd></div>
                {again && <>
                  <div><dt>承認の締切</dt><dd>{again.approve_by.slice(0, 10)} 6時45分まで{sharedDaily && "（この運転の仮想時刻）"}</dd></div>
                  <div><dt>承認の実期限</dt><dd>{again.valid_until.slice(0, 10)} {again.valid_until.slice(11, 19)}（実時刻）　この時刻になると承認できず、承認済みでも新たに掲載されません。</dd></div>
                </>}
                {again && q && <div><dt>設問</dt><dd>{item.with_question
                  ? <>以前に承認済みです。<strong>「記事のみ再承認」を選ぶと、設問の承認は外れます。</strong></>
                  : "未承認です。「記事と設問を再承認」を選ぶと、設問も承認します。"}</dd></div>}
                {(slots || carry) && <div><dt>{slots ? "枠・繰越" : "繰越"}</dt><dd>{slots}{carry}</dd></div>}
                {warnings && <div><dt>警告</dt><dd>
                  未判断 {counts.open}件（根拠・前提 {counts.evidence}件、数値 {counts.numbers}件）　要修正 {counts.fix}件
                  {blocked && <strong>すべて「問題なし」と判断するまで承認できません。</strong>}
                </dd></div>}
              </dl>
              {human === "error" && <p className={styles.note} data-tone="stop">事実確認の評価は「誤りあり」です。このまま承認すると、誤りがあると評価した原稿が掲載候補になります。</p>}
            </section>
          )}
          {approving && confirmation.lapsed && !checked && (
            <p className={styles.note} data-tone="action" role="status">承認する内容や誤りの評価、運転の状態、開いている原稿などが変わったため、確認を解除しました。もう一度確認してください。</p>
          )}
          {needsCheck && waiting && (
            <label>
              <input type="checkbox" checked={checked} onChange={(e) => setConfirmation({ ...confirmation, checked: e.target.checked, lapsed: false })} />
              {again && "掲載先・版・候補日・期限を確認し直し、"}{discussion
                ? `${item.flags.length ? "指摘された主張を出典と照合し、" : ""}${six ? "考える問い" : "議論の問い"}を確認しました`
                : item.flags.length ? "指摘された主張を出典と照合しました" : "原稿の内容を確認しました"}
            </label>
          )}
          <label>
            {canRewrite ? "判断の理由・修正指示" : "判断の理由"}{actions.some(([action]) => action.startsWith("approve")) && "（承認時は任意）"}
            <textarea
              autoComplete="off"
              maxLength={2000}
              rows={2}
              value={reason}
              aria-describedby={canRewrite ? `${uid}-rewrite-count` : undefined}
              onChange={(e) => setReason(e.target.value)}
            />
          </label>
          {canRewrite && (
            <p id={`${uid}-rewrite-count`} className={styles.charCount} data-over={rewriteTooLong || undefined}>
              <span>差し戻し用の文字数（300字以内）</span>
              <b>{reasonLength} / 300字</b>
            </p>
          )}
          {canRewrite && (
            <p className={styles.note} data-tone={rewriteTooLong ? "stop" : undefined}>
              差し戻す場合は、元の出典をもとに直す点を300字以内で入力してください。AIによる改稿は1記事1回、配信当日6時30分までに依頼してください。個人情報・秘密情報は入力しないでください。
              {rewriteTooLong && <strong role="alert">300字を超えるため差し戻せません。</strong>}
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            {actions.map(([action, label]) => (
              <Button
                key={action}
                variant={action.startsWith("approve") || audit ? "default" : "outline"}
                aria-describedby={approving && action.startsWith("approve") ? `${uid}-approval` : undefined}
                disabled={
                  malformedCorrection || editingArticle || editingQuestion || (!action.startsWith("approve") && !reason.trim()) ||
                  (action === "rewrite" && rewriteTooLong) ||
                  (audit && human === "unknown") ||
                  (action.startsWith("approve") && waiting && (blocked || (needsCheck && !checked)))
                }
                onClick={() =>
                  void submit(
                    "decision",
                    {
                      id: item.id, version: item.version, action, reason: reason.trim(), confirmed: action === "rewrite" || checked,
                      ...(again && action.startsWith("approve") ? { reapproval_confirmation: again.confirmation } : {}),
                      ...(action === "approve" && warnings && !blocked
                        ? { warning_reviews: warnings.map(({ id }) => ({ id, decision: "ok" } satisfies WarningReview)) } : {}),
                      ...(discussion && checked && (action === "approve" || action === "approve_both")
                        ? { confirmed_article_format: six ? "six" : "legacy" } : {}),
                    },
                    approving && ["approve", "approve_both"].includes(action)
                      ? { title: item.title, edition, verb,
                          note: again && q ? action === "approve" ? "設問は承認していません。" : "設問も承認しました。" : undefined }
                      : action === "approve_question" && scheduleQuestion
                      ? "「" + item.title + "」の設問を承認しますか？ 翌朝7時の更新で追加されます。記事の掲載日は変わりません。"
                      : action === "rewrite"
                      ? "原稿を差し戻しますか？\n\n修正指示　" + reason.trim() +
                        "\n\nこの指示・原稿・出典をGeminiに送り、改稿をOpenAIで再照合します。出典は追加されません。改稿後に承認が必要です。"
                      : action === "reject" && six
                      ? "「" + item.title + "」を却下しますか？ 記事は掲載されません。"
                      : action === "reject" && item.fact_replay
                      ? "補完稿「" + item.title + "」を却下しますか？ 記事と設問は掲載されません。"
                      : action === "reject" && item.returnable !== undefined
                      ? "「" + item.title + "」を却下しますか？ 記事と設問は掲載されず、候補と生成枠が残っていれば次の候補を試します。"
                      : (action.startsWith("approve") && human === "error" ? "事実確認は「誤りあり」です。\n" : "") +
                      "「" + item.title + "」を" + label.replace(/する$/, "") + "しますか？" +
                      (action.startsWith("approve") && item.state === "READY" && item.slots
                        ? "\n" + item.slots.day + " 朝刊は最大" + item.slots.limit + "件です。" + position +
                          (item.fact_replay ? "補完稿の掲載は当日限りです。" : "") : ""),
                  )
                }
              >
                {label}
              </Button>
            ))}
            {reason.trim().length > 0 && (
              <Button type="button" variant="ghost" onClick={() => setReason("")}>
                メモを消去
              </Button>
            )}
          </div>
        </div>
      )}
      {daily && !sharedDaily && item.release_granted === true && !item.release_hold && (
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
