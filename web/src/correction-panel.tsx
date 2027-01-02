"use client";

import { useEffect, useId, useRef, useState } from "react";
import {
  CORRECTION_LIMIT,
  correctionLabels,
  INSTRUCTION_MAX_CODE_POINTS,
  badRequestErrorMessage,
  blockedReasonMessage,
  canRequestProposals,
  canSubmitRevisions,
  conflictErrorMessage,
  evaluateProposalDecisions,
  formatCorrectionTimeJst,
  generateUuidV4,
  proposalErrorMessage,
  proposalReasonText,
  revisionDiffFields,
  revisionErrorMessage,
  shouldDiscardSelectionsOnConflict,
  type AdminCorrectionArticle,
  type AdminLastRevision,
  type DecisionChoice,
} from "./correction-model";
import { ChangePreview } from "./review";
import type { CorrectionDraft } from "./operations-drafts";
import type { SendCorrection } from "./review-model";
import { Button } from "./ui/button";
import styles from "./operations.module.css";
import ui from "./review.module.css";

function proposalSignature(proposalIds: readonly string[], decisions: Record<string, DecisionChoice | undefined>, instruction: string): string {
  return JSON.stringify([
    ...proposalIds.map((id) => [id, decisions[id] ?? ""]),
    instruction.trim(),
  ]);
}

function decisionSummaryLabel(decision: "accept" | "skip"): string {
  return decision === "accept" ? "採用" : "見送り";
}

export function CorrectionPanel({
  item,
  sendCorrection,
  sharedDaily,
  pollStopped = false,
  editingDirect = false,
  onRefresh,
  onUnsentChange,
  draft,
  onDraftChange,
}: {
  item: AdminCorrectionArticle;
  sendCorrection?: SendCorrection;
  sharedDaily?: boolean;
  pollStopped?: boolean;
  editingDirect?: boolean;
  onRefresh?: () => void;
  onUnsentChange?: (dirty: boolean) => void;
  draft?: CorrectionDraft;
  onDraftChange?: (next: CorrectionDraft | null) => void;
}) {
  const uid = useId();
  const fields = correctionLabels(item);
  const c = item.correction;
  const pset = c.proposal_set;
  const activeItems = pset?.state === "READY_TO_REVIEW" ? pset.items : [];
  const containsDiscussion = activeItems.some(p => p.field === "discussion");
  const psetKey = pset?.state === "READY_TO_REVIEW" ? pset.id : "";

  const [localDecisions, setLocalDecisions] = useState<Record<string, DecisionChoice | undefined>>({});
  const [localInstruction, setLocalInstruction] = useState("");
  const controlled = Boolean(onDraftChange);
  const decisions: Record<string, DecisionChoice | undefined> = controlled
    ? (psetKey && draft?.proposalSetId === psetKey ? draft.decisions : {})
    : localDecisions;
  const instruction = controlled
    ? (psetKey && draft?.proposalSetId === psetKey ? draft.instruction : "")
    : localInstruction;

  function applyDraft(nextDecisions: Record<string, DecisionChoice | undefined>, nextInstruction: string) {
    if (!controlled) {
      setLocalDecisions(nextDecisions);
      setLocalInstruction(nextInstruction);
      return;
    }
    const cleaned: Record<string, DecisionChoice> = {};
    for (const [id, choice] of Object.entries(nextDecisions)) {
      if (choice === "accept" || choice === "skip") cleaned[id] = choice;
    }
    if (!psetKey || (Object.keys(cleaned).length === 0 && nextInstruction.length === 0)) {
      onDraftChange?.(null);
    } else {
      onDraftChange?.({
        proposalSetId: psetKey,
        decisions: cleaned,
        instruction: nextInstruction,
      });
    }
  }

  const [feedback, setFeedback] = useState<{
    tone: "action" | "stop";
    text: string;
    needsReload?: boolean;
    showReload?: boolean;
  } | null>(null);

  // Keep idempotency keys per logical submission so 503/network retries reuse the exact key.
  const proposalKeyRef = useRef<{ version: number; key: string } | null>(null);
  const revisionKeyRef = useRef<{ psetId: string; version: number; sig: string; key: string } | null>(null);
  const prevPsetKeyRef = useRef(psetKey);

  useEffect(() => {
    if (prevPsetKeyRef.current !== psetKey) {
      prevPsetKeyRef.current = psetKey;
      revisionKeyRef.current = null;
      if (!controlled) {
        setLocalDecisions({});
        setLocalInstruction("");
      } else if (draft && draft.proposalSetId !== psetKey) {
        onDraftChange?.(null);
      }
      onUnsentChange?.(false);
    }
  }, [psetKey, controlled, draft, onDraftChange, onUnsentChange]);

  useEffect(() => {
    setFeedback(null);
  }, [item.version, c.phase, psetKey]);

  const evaluated = evaluateProposalDecisions(activeItems, decisions, instruction);
  const hasUnsent = Object.values(decisions).some(Boolean) || instruction.trim().length > 0;
  useEffect(() => {
    onUnsentChange?.(activeItems.length > 0 && hasUnsent);
  }, [activeItems.length, hasUnsent]);

  const reloadRequired = Boolean(feedback?.needsReload);
  const canGenerate = Boolean(sendCorrection) && canRequestProposals(item) && !editingDirect && !reloadRequired;
  const canSubmit = Boolean(sendCorrection) && canSubmitRevisions(item) && evaluated.canSubmit && !editingDirect && !reloadRequired;
  const canShowProposals = activeItems.length > 0 && c.phase === "IDLE" && c.blocked_reason === null;
  const allSkippedWithoutNote = evaluated.noOp;
  const allSkippedWithNote = evaluated.total > 0 && evaluated.undecided === 0 && evaluated.accepted === 0 && evaluated.trimmedInstruction.length > 0;

  async function handleGenerateProposals() {
    if (!sendCorrection || !canGenerate) return;
    if (!proposalKeyRef.current || proposalKeyRef.current.version !== item.version) {
      proposalKeyRef.current = { version: item.version, key: generateUuidV4() };
    }
    const idempotencyKey = proposalKeyRef.current.key;
    const res = await sendCorrection(
      "release/proposals",
      { id: item.id, version: item.version, idempotency_key: idempotencyKey },
      "AIに修正案の作成を依頼しますか？\n\n指摘・原文・出典事実を送信し、推論費用が発生する場合があります（提案生成枠を1回消費します）。この操作で原稿はまだ変更・掲載されません。",
    );
    if ("cancelled" in res) return;
    if (res.ok) {
      proposalKeyRef.current = null;
      setFeedback(null);
      return;
    }
    if (!res.retrySameKey) proposalKeyRef.current = null;
    if (res.status === 400) {
      setFeedback({ tone: "stop", text: badRequestErrorMessage(res.code) });
    } else if (res.status === 409) {
      setFeedback({
        tone: "stop",
        text: conflictErrorMessage(res.code, res.retry_at),
        needsReload: shouldDiscardSelectionsOnConflict(res.code),
        showReload: true,
      });
    } else if (res.retrySameKey) {
      setFeedback({
        tone: "action",
        text: "一時的に受付結果を確認できませんでした。再試行するときは同じボタンから送信すると二重受付を防げます。",
      });
    }
  }

  async function handleSubmitRevisions() {
    if (!sendCorrection || !pset || !canSubmit || !evaluated.decisions) return;
    const sig = proposalSignature(
      activeItems.map((p) => p.proposal_id),
      decisions,
      instruction,
    );
    if (
      !revisionKeyRef.current ||
      revisionKeyRef.current.psetId !== pset.id ||
      revisionKeyRef.current.version !== item.version ||
      revisionKeyRef.current.sig !== sig
    ) {
      revisionKeyRef.current = { psetId: pset.id, version: item.version, sig, key: generateUuidV4() };
    }
    const idempotencyKey = revisionKeyRef.current.key;
    const acceptedList = activeItems
      .filter((p) => decisions[p.proposal_id] === "accept")
      .map((p) => `・${fields[p.field]}の第${p.position}文（${p.category}）`);
    const skippedList = activeItems
      .filter((p) => decisions[p.proposal_id] === "skip")
      .map((p) => `・${fields[p.field]}の第${p.position}文（${p.category}）`);
    const confirmLines = [
      "選択した方針で改稿・再照合を依頼しますか？",
      "",
      `採用（${acceptedList.length}件）:`,
      ...(acceptedList.length ? acceptedList : ["・なし"]),
      "",
      `見送り（${skippedList.length}件）:`,
      ...(skippedList.length ? skippedList : ["・なし"]),
      "",
      `追加指示: ${evaluated.trimmedInstruction || "なし"}`,
      "",
      "再照合を通過しても、最終承認するまで掲載されません（改稿・直接編集の合算枠を1回消費します）。",
    ];
    const res = await sendCorrection(
      "release/revisions",
      {
        id: item.id,
        version: item.version,
        idempotency_key: idempotencyKey,
        proposal_set_id: pset.id,
        decisions: evaluated.decisions,
        instruction: evaluated.trimmedInstruction,
      },
      confirmLines.join("\n"),
    );
    if ("cancelled" in res) return;
    if (res.ok) {
      revisionKeyRef.current = null;
      applyDraft({}, "");
      setFeedback(null);
      onUnsentChange?.(false);
      return;
    }
    if (!res.retrySameKey) revisionKeyRef.current = null;
    if (res.status === 400) {
      setFeedback({ tone: "stop", text: badRequestErrorMessage(res.code) });
    } else if (res.status === 409) {
      const discard = shouldDiscardSelectionsOnConflict(res.code);
      if (discard) {
        applyDraft({}, "");
        onUnsentChange?.(false);
      }
      setFeedback({
        tone: "stop",
        text: conflictErrorMessage(res.code, res.retry_at),
        needsReload: discard,
        showReload: true,
      });
    } else if (res.retrySameKey) {
      setFeedback({
        tone: "action",
        text: "一時的に受付結果を確認できませんでした。同じ内容で再試行すると二重受付を防げます。",
      });
    }
  }

  return (
    <section className={ui.correctionPanel} aria-label="AI修正案と改稿・再照合">
      <div className={ui.correctionHead}>
        <h3>AI修正案</h3>
        <div className={ui.correctionMeta}>
          <span>提案作成 {c.proposal_count} / {CORRECTION_LIMIT}回</span>
          <span>改稿・直接編集 {c.manual_count} / {CORRECTION_LIMIT}回</span>
          <span>修正受付 〜{formatCorrectionTimeJst(c.edit_until)}</span>
          <span>承認締切 〜{formatCorrectionTimeJst(c.approval_until)}</span>
        </div>
      </div>

      <p className={ui.correctionHint}>
        画面を開いたり再読み込みしたりするだけでAIの有料処理は実行されません。
        {c.phase === "PROPOSING" || c.phase === "RECHECK" || c.phase === "PAUSED"
          ? sharedDaily
            ? " 手動運転では自動更新されません。次の手動処理後に「更新」で確認してください。"
            : pollStopped
              ? " 自動確認は停止中です。「更新」または下のボタンで最新状態を取得してください。"
              : " 表示中は30秒以上の間隔で最新状態を自動確認します。"
          : ""}
      </p>

      {containsDiscussion ? (
        <p className={styles.note} data-tone="action">
          問いを含むため、この組の修正案は採用できません。見送りには費用がかかりません。変更は「原稿を編集」から直接入力してください。
        </p>
      ) : item.findings?.length && item.findings.every(f => f.field === "discussion") ? (
        <p className={styles.note}>問いはAI修正の対象外です。「原稿を編集」から直接入力してください。</p>
      ) : null}

      {editingDirect && (
        <p className={styles.note} data-tone="action" role="alert">
          直接編集に未保存の変更があります。AI修正案の操作を行うには、先に変更を保存するか元に戻してください。
        </p>
      )}

      {c.blocked_reason && (
        <p
          className={styles.note}
          data-tone={c.phase === "PAUSED" || c.blocked_reason === "DRAFT_LIMIT" ? "action" : "stop"}
          role={c.phase === "PROPOSING" || c.phase === "RECHECK" ? "status" : undefined}
        >
          {blockedReasonMessage(c.blocked_reason, c.retry_at ?? pset?.retry_at)}
        </p>
      )}

      {c.revision_error_code && (
        <p className={styles.note} data-tone="stop" role="alert">
          {revisionErrorMessage(c.revision_error_code)}
        </p>
      )}

      {pset?.state === "FAILED" && (
        <p className={styles.note} data-tone="stop" role="alert">
          {proposalErrorMessage(pset.error_code, pset.retry_at)}
        </p>
      )}

      {pset?.state === "EXPIRED" && (
        <p className={styles.note} data-tone="action">
          以前の修正案セットは有効期限切れまたは無効化されました。必要であれば新しく修正案を作成してください。
        </p>
      )}

      {!containsDiscussion && c.proposal_count >= CORRECTION_LIMIT && c.manual_count < CORRECTION_LIMIT && c.phase === "IDLE" && c.blocked_reason === null && (
        <p className={styles.note} data-tone="action">
          提案作成は上限（3 / 3回）に達しました。作成済みの修正案の採否選択と手動の直接編集は引き続き利用できます。
        </p>
      )}

      {feedback && (
        <div className={styles.note} data-tone={feedback.tone} role="alert">
          <p>{feedback.text}</p>
          {feedback.showReload && onRefresh && (
            <Button type="button" variant="outline" onClick={() => onRefresh()}>
              最新の状態を取得
            </Button>
          )}
        </div>
      )}

      {c.phase === "IDLE" && pset?.state !== "READY_TO_REVIEW" && (
        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="button"
            disabled={!canGenerate}
            onClick={() => void handleGenerateProposals()}
          >
            {pset?.state === "FAILED" || pset?.state === "EXPIRED"
              ? "AI修正案を作り直す"
              : "AIに修正案を作らせる"}
          </Button>
          {!canGenerate && c.proposal_count >= CORRECTION_LIMIT && (
            <span className={ui.correctionMuted}>新規生成の上限に達しています。</span>
          )}
        </div>
      )}

      {canShowProposals && pset && (
        <div className={ui.proposalSet}>
          <div className={ui.proposalToolbar}>
            <p className={ui.correctionHint}>
              提案元：v{pset.base_version} ／ 有効期限：{formatCorrectionTimeJst(pset.expires_at)} JST ／ 初期状態はすべて未判断です。
            </p>
            <div className="flex flex-wrap gap-2">
              <Button
                type="button"
                variant="outline"
                disabled={reloadRequired || containsDiscussion}
                onClick={() => applyDraft(Object.fromEntries(activeItems.map((p) => [p.proposal_id, "accept"])), instruction)}
              >
                すべて採用
              </Button>
              <Button
                type="button"
                variant="outline"
                disabled={reloadRequired}
                onClick={() => applyDraft(Object.fromEntries(activeItems.map((p) => [p.proposal_id, "skip"])), instruction)}
              >
                すべて見送り
              </Button>
              {hasUnsent && !reloadRequired && (
                <Button
                  type="button"
                  variant="outline"
                  onClick={() => {
                    revisionKeyRef.current = null;
                    applyDraft({}, "");
                  }}
                >
                  選択をリセット
                </Button>
              )}
            </div>
          </div>

          {activeItems.map((p, idx) => {
            const choice = decisions[p.proposal_id];
            const isAccept = choice === "accept";
            const isSkip = choice === "skip";
            return (
              <article
                key={p.proposal_id}
                className={ui.proposalCard}
                data-choice={choice ?? "undecided"}
              >
                <div className={ui.proposalHead}>
                  <div className={ui.proposalTitle}>
                    <span className={ui.proposalIndex}>案 {idx + 1}</span>
                    <b>{fields[p.field]}の第{p.position}文</b>
                    <span className={ui.proposalCategory}><bdi>{p.category}</bdi></span>
                    <span className={ui.proposalState} data-choice={choice ?? "undecided"}>
                      {isAccept ? "採用" : isSkip ? "見送り（原文を維持）" : "未判断"}
                    </span>
                  </div>
                  <fieldset className={ui.decisionGroup} disabled={reloadRequired}>
                    <legend className="sr-only">案 {idx + 1} の採否</legend>
                    <label data-selected={isAccept || undefined}>
                      <input
                        type="radio"
                        name={`${uid}-proposal-${p.proposal_id}`}
                        value="accept"
                        disabled={containsDiscussion}
                        checked={isAccept}
                        onChange={() => applyDraft({ ...decisions, [p.proposal_id]: "accept" }, instruction)}
                      />
                      採用
                    </label>
                    <label data-selected={isSkip || undefined}>
                      <input
                        type="radio"
                        name={`${uid}-proposal-${p.proposal_id}`}
                        value="skip"
                        checked={isSkip}
                        onChange={() => applyDraft({ ...decisions, [p.proposal_id]: "skip" }, instruction)}
                      />
                      見送り
                    </label>
                  </fieldset>
                </div>

                <p className={ui.proposalReason}><bdi>{proposalReasonText(p.reason)}</bdi></p>

                <div className={ui.proposalCompare}>
                  <div className={ui.proposalBox}>
                    <strong>{isAccept ? "原文（置換対象）" : isSkip ? "原文（維持）" : "原文"}</strong>
                    <p>{isAccept ? <del><bdi>{p.before}</bdi></del> : <bdi>{p.before}</bdi>}</p>
                  </div>
                  <div className={ui.proposalBox} data-kind={isAccept ? "accepted" : "after"}>
                    <strong>{isAccept ? "AI修正案（採用）" : "AI修正案"}</strong>
                    <p><bdi>{p.after}</bdi></p>
                  </div>
                </div>

                {p.fact_indices.length > 0 && (
                  <p className={ui.proposalFacts}>
                    <b>根拠：</b>
                    {p.fact_indices.map((factIdx) => (
                      <span key={factIdx} className={ui.proposalFactItem}>
                        出典 {factIdx + 1}
                        {item.facts[factIdx] ? <>「<bdi>{item.facts[factIdx]}</bdi>」</> : ""}
                      </span>
                    ))}
                  </p>
                )}
              </article>
            );
          })}

          <div className={ui.instructionBox}>
            <div className={ui.instructionHead}>
              <label htmlFor={`${uid}-instruction`}>
                追加の修正指示（任意）
              </label>
              <span
                className={ui.instructionCounter}
                data-over={evaluated.instructionTooLong || undefined}
              >
                {evaluated.instructionLength} / {INSTRUCTION_MAX_CODE_POINTS}字
              </span>
            </div>
            <textarea
              id={`${uid}-instruction`}
              rows={2}
              value={instruction}
              disabled={reloadRequired || containsDiscussion}
              aria-invalid={evaluated.instructionTooLong || undefined}
              aria-describedby={`${uid}-instruction-help${evaluated.instructionTooLong ? ` ${uid}-instruction-error` : ""}`}
              placeholder="例：要約の第1文の語尾を「〜と報告しています」に整えてください。"
              onChange={(e) => applyDraft(decisions, e.target.value)}
            />
            <p id={`${uid}-instruction-help`} className={ui.correctionHint}>
              全案を見送って追加指示だけで依頼する場合は、提案対象の<strong>項目名と文番号</strong>を明記してください（曖昧な場合は変更されません）。個人情報・秘密情報・禁止語は入力しないでください。
            </p>
            {evaluated.instructionTooLong && (
              <p id={`${uid}-instruction-error`} className={ui.instructionError} role="alert">
                追加指示が300字を超えています。短く整理してください。
              </p>
            )}
          </div>

          <div className={ui.proposalFooter}>
            <div className={ui.proposalSummary}>
              <b>
                未判断 {evaluated.undecided}件 ／ 採用 {evaluated.accepted}件 ／ 見送り {evaluated.skipped}件
                {evaluated.trimmedInstruction ? " ／ 追加指示あり" : ""}
              </b>
              {allSkippedWithoutNote && (
                <p className={ui.proposalWarning}>
                  全案見送り・追加指示なしのため、原稿は変更されず改稿・再照合は実行されません（回数・費用は消費しません）。
                </p>
              )}
              {!containsDiscussion && allSkippedWithNote && !evaluated.instructionTooLong && (
                <p className={ui.correctionHint}>
                  見送りした案の文面は使わず、追加指示で項目名と文番号を明示した文のみ改稿します。
                </p>
              )}
              {!containsDiscussion && evaluated.undecided > 0 && (
                <p className={ui.proposalWarning}>
                  すべての修正案で「採用」または「見送り」を選択すると送信できます。
                </p>
              )}
            </div>
            <Button
              type="button"
              disabled={!canSubmit}
              onClick={() => void handleSubmitRevisions()}
            >
              {evaluated.undecided > 0
                ? `未判断が ${evaluated.undecided}件あります`
                : allSkippedWithoutNote
                  ? "変更なしのため実行不可"
                  : "選択した方針で改稿・再照合を依頼"}
            </Button>
          </div>
        </div>
      )}
    </section>
  );
}

export function LastRevisionPanel({
  item,
  lastRevision,
}: {
  item: AdminCorrectionArticle;
  lastRevision: AdminLastRevision;
}) {
  const fields = correctionLabels(item);
  const isReady = item.state === "READY";
  const decisionMap = new Map(lastRevision.decisions.map((d) => [d.proposal_id, d.decision]));
  const diffRows = revisionDiffFields(lastRevision.prior_body, item);
  return (
    <section
      className={ui.lastRevision}
      aria-label={isReady ? "AI修正案による改稿内容（最終承認前）" : "直近のAI改稿結果"}
    >
      <h3>{isReady ? "AI修正案による改稿内容（最終承認前）" : "直近のAI改稿結果"}</h3>
      {isReady && (
        <p className={styles.note} data-tone="action">
          修正案の採用と掲載承認は別の操作です。変更前後の差分と主張ごとの再照合結果を確認し、問題がなければ下の「記事を承認」で最終承認してください（未承認のままでは掲載されません）。
        </p>
      )}
      <dl className={ui.provenance}>
        {item.correction.previous_hold_id && (
          <div>
            <dt>元の要修正ID</dt>
            <dd><code className={ui.monoId}>{item.correction.previous_hold_id}</code></dd>
          </div>
        )}
        <div>
          <dt>指摘の推移（AI修正案）</dt>
          <dd>
            解消 {lastRevision.comparison.resolved}件 ／ 継続 {lastRevision.comparison.persisting}件 ／ 新規 {lastRevision.comparison.added}件
          </dd>
        </div>
        <div>
          <dt>追加指示</dt>
          <dd>{lastRevision.instruction ? <bdi>{lastRevision.instruction}</bdi> : "なし"}</dd>
        </div>
        {lastRevision.revised_at && (
          <div>
            <dt>改稿完了</dt>
            <dd>{formatCorrectionTimeJst(lastRevision.revised_at)} JST</dd>
          </div>
        )}
      </dl>

      <details className={ui.revisionDetails}>
        <summary>採否の内訳（{lastRevision.proposals.length}件）</summary>
        <ul className={ui.revisionList}>
          {lastRevision.proposals.map((p) => {
            const decision = decisionMap.get(p.proposal_id) ?? "skip";
            return (
              <li key={p.proposal_id}>
                <b>{decisionSummaryLabel(decision)}</b>　{fields[p.field]}の第{p.position}文（{p.category}）
              </li>
            );
          })}
        </ul>
      </details>

      {diffRows.length > 0 ? (
        <div className={ui.revisionDiffs}>
          <h4>変更前後の差分（改稿前 → 現在）</h4>
          {diffRows.map((row) => (
            <div key={row.field} className={ui.revisionDiffItem}>
              <p className={ui.revisionDiffLabel}>{row.label}</p>
              <ChangePreview before={row.before} after={row.after} />
            </div>
          ))}
        </div>
      ) : (
        <p className={ui.correctionMuted}>改稿前後で本文の差分はありません。</p>
      )}
    </section>
  );
}
