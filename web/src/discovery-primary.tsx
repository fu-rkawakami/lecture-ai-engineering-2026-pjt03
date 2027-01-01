"use client";

import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import {
  entryContentSignature,
  sanitizeDisplayText,
  type SelectableCandidate,
  type SelectedCandidateEntry,
  type SubmissionSnapshot,
} from "./discovery-selection";
import { SourceType, type ProductKind } from "./source-type";
import { sourceKinds } from "./source-footer";
import { sourceUrl } from "./source-url";
import type { FreshnessHours } from "./freshness";
import { SourcePreview } from "./source-preview";
import { Button } from "./ui/button";
import styles from "./discovery.module.css";

export type Register = (data: object, confirmation: string) => Promise<void>;
export type PrimarySubmit = (data: object) => Promise<void>;

const https = { type: "url", pattern: "https://.+", maxLength: 1024 };

type PendingSubmission<T extends SelectableCandidate> = SubmissionSnapshot & {
  entries: SelectedCandidateEntry<T>[];
  payload: object;
  kind: ProductKind;
  sourceName: string;
  product: string;
  release: string;
};

const FOCUSABLE_SELECTOR =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])';

export function PrimaryRegistration<T extends SelectableCandidate>({
  day,
  hours,
  manualNow,
  entries,
  register,
  canDraft,
  onRemove,
  registerDirtyChecker,
  unregisterDirtyChecker,
  registerRemoveButton,
  validateSubmission,
  onSubmissionInvalidated,
}: {
  canDraft: boolean;
  day: string;
  hours?: FreshnessHours;
  manualNow?: number;
  entries: SelectedCandidateEntry<T>[];
  register: PrimarySubmit;
  onRemove: (id: string, index: number) => void;
  registerDirtyChecker: (checker: () => boolean) => void;
  unregisterDirtyChecker: (checker: () => boolean) => void;
  registerRemoveButton: (id: string, element: HTMLButtonElement | null) => void;
  validateSubmission: (snapshot: SubmissionSnapshot) => boolean;
  onSubmissionInvalidated: () => void;
}) {
  const [kind, setKind] = useState<ProductKind>("official");
  const [draft, setDraft] = useState(false);
  const [product, setProduct] = useState("");
  const [release, setRelease] = useState("");
  const [announced, setAnnounced] = useState("");
  const [pending, setPending] = useState<PendingSubmission<T> | null>(null);
  const formRef = useRef<HTMLFormElement>(null);
  const submitButtonRef = useRef<HTMLButtonElement>(null);
  const dialogRef = useRef<HTMLDialogElement>(null);
  const cancelButtonRef = useRef<HTMLButtonElement>(null);
  const returnFocusRef = useRef<HTMLElement | null>(null);
  const approvingRef = useRef(false);
  const confirmTitleId = useId();
  const confirmDescId = useId();

  useEffect(() => {
    const isDirty = () => {
      if (kind !== "official" || draft) return true;
      const form = formRef.current;
      if (!form) return false;
      for (const control of Array.from(form.elements)) {
        if (control instanceof HTMLInputElement) {
          if (["button", "submit", "reset", "hidden"].includes(control.type)) continue;
          if (control.type === "checkbox" || control.type === "radio") {
            if (control.checked) return true;
          } else if (control.value !== "" || control.validity.badInput) {
            return true;
          }
        } else if (control instanceof HTMLTextAreaElement) {
          if (control.value !== "") return true;
        } else if (control instanceof HTMLSelectElement) {
          if (control.name === "source_kind" ? control.value !== "official" : control.selectedIndex > 0) {
            return true;
          }
        }
      }
      return false;
    };
    registerDirtyChecker(isDirty);
    return () => {
      unregisterDirtyChecker(isDirty);
    };
  }, [kind, draft, registerDirtyChecker, unregisterDirtyChecker]);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (pending) {
      if (!dialog.open) {
        dialog.showModal();
        cancelButtonRef.current?.focus();
      }
    } else if (dialog.open) {
      dialog.close();
    }
  }, [pending]);

  const closeConfirm = () => {
    if (dialogRef.current?.open) dialogRef.current.close();
    setPending(null);
    approvingRef.current = false;
    returnFocusRef.current?.focus();
  };

  const approveConfirm = () => {
    if (!pending || approvingRef.current) return;
    if (
      (pending.allowDraft && !canDraft) ||
      !validateSubmission({
        day: pending.day,
        ids: pending.ids,
        allowDraft: pending.allowDraft,
        entrySignatures: pending.entrySignatures,
      })
    ) {
      closeConfirm();
      onSubmissionInvalidated();
      return;
    }
    approvingRef.current = true;
    const { payload } = pending;
    if (dialogRef.current?.open) dialogRef.current.close();
    setPending(null);
    void register(payload);
  };

  const trapDialogTab = (event: KeyboardEvent<HTMLDialogElement>) => {
    if (event.key !== "Tab") return;
    const dialog = dialogRef.current;
    if (!dialog) return;
    const focusables = Array.from(dialog.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(
      (el) => el.getClientRects().length > 0,
    );
    if (!focusables.length) {
      event.preventDefault();
      return;
    }
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    const active = document.activeElement;
    if (event.shiftKey) {
      if (active === first || !dialog.contains(active)) {
        event.preventDefault();
        last.focus();
      }
    } else if (active === last || !dialog.contains(active)) {
      event.preventDefault();
      first.focus();
    }
  };

  // The source's local date can be one day behind Japan.
  const earliest = hours && new Date(Date.parse(day) - (hours + 24) * 3600_000).toISOString().slice(0, 10);

  return (
    <>
      <form
        ref={formRef}
        className={styles.registration}
        aria-label="出典の登録"
        autoComplete="off"
        onSubmit={(event) => {
          event.preventDefault();
          const ids = entries.map((entry) => entry.item.id);
          const entrySignatures = entries.map(entryContentSignature);
          const form = new FormData(event.currentTarget);
          const read = (key: string) => String(form.get(key) ?? "").trim();
          const allowDraft = canDraft && draft && form.has("draft");
          if (
            ids.length < 1 ||
            ids.length > 5 ||
            !validateSubmission({ day, ids, allowDraft, entrySignatures })
          ) {
            onSubmissionInvalidated();
            return;
          }
          const sourceName = read("source_name");
          const productValue = read("product");
          const releaseValue = read("release");
          const payload = {
            day,
            ids,
            official: read("official"),
            feed: read("feed"),
            issuer: read("issuer"),
            ...(kind === "official" ? {} : { source_kind: kind, source_name: sourceName }),
            product: productValue,
            release: releaseValue,
            change: read("change"),
            date: read("date"),
            basis: read("basis"),
            interval: Number(read("interval")),
            confirmed: form.has("confirmed"),
            ...(allowDraft ? { draft: true, draft_basis: read("draft_basis") } : {}),
          };
          const active = document.activeElement;
          returnFocusRef.current =
            active instanceof HTMLElement && formRef.current?.contains(active)
              ? active
              : submitButtonRef.current;
          approvingRef.current = false;
          setPending({
            day,
            ids,
            allowDraft,
            entrySignatures,
            entries: entries.map((entry) => ({ ...entry })),
            payload,
            kind,
            sourceName,
            product: productValue,
            release: releaseValue,
          });
        }}
      >
        <h3>出典を登録</h3>
        <p className={styles.muted}>絞り込みで非表示の候補も含め、以下の{entries.length}件を同じ発表として扱います。</p>
        <ul className={styles.selectedList}>{entries.map((entry, index) => {
          const citation = entry.item.cited && entry.item.url && sourceUrl(entry.item.url);
          return (
            <li key={entry.item.id} className={styles.selectedItem}>
              <div className={styles.selectedBody}>
                <div className={styles.selectedMeta}>
                  <span>候補 #{entry.number} · {entry.routeLabel}</span>
                  {entry.offList && <span className={styles.offListBadge}>一覧外</span>}
                </div>
                <div className={styles.selectedTitle}>
                  <bdi>{entry.shortTitle}</bdi>
                  {citation && (
                    <a href={citation.href} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">
                      （{citation.hostname}）
                    </a>
                  )}
                </div>
                {entry.truncated && (
                  <details className={styles.fullTitle}>
                    <summary>全名を表示</summary>
                    <p><bdi>{entry.fullTitle}</bdi></p>
                  </details>
                )}
              </div>
              <Button
                type="button"
                variant="outline"
                ref={(el) => registerRemoveButton(entry.item.id, el)}
                aria-label={`候補 #${entry.number}（${entry.routeLabel}） ${entry.shortTitle} の選択を解除`}
                onClick={() => onRemove(entry.item.id, index)}
              >
                解除
              </Button>
            </li>
          );
        })}</ul>
        <SourceType kind={kind} change={setKind} />
        <label>原文のURL
          <input name="official" {...https} required placeholder="https://" />
        </label>
        <p className={styles.muted}>検索結果や一覧のリンクだけでは登録できません。報道記事なども、利用条件と本文を確認したうえで指定してください。</p>
        <details>
          <summary>照合できる資料の形式</summary>
          <p>見出しに製品名と版があり、公開日が一致する資料を選びます。モデル一覧や検索結果は、出典を探す手がかりに使います。</p>
          <p>RSSはRSS 2.0で、記事URLが一致し、説明文がテキストまたは段落・改行・強調・リンクだけの簡易HTMLの場合に対応します。リンク先は取得しません。HTMLは記事・見出し・日時が各1つで、スタイル指定のない簡易なページに限ります。</p>
          <p>モデルのライセンスと、発表文の取得・保存・AIへの送信・掲載の条件をそれぞれ確認してください。</p>
        </details>
        <label>RSSのURL（任意）
          <input name="feed" {...https} placeholder="空欄の場合は原文のページを照合" />
        </label>
        <div className={styles.pair}>
          <label>製品の提供元<input name="issuer" required maxLength={120} /></label>
          <label>製品名<input name="product" onChange={(e) => setProduct(e.target.value)} required maxLength={120} /></label>
          <label>発表した版<input name="release" onChange={(e) => setRelease(e.target.value)} required maxLength={120} /></label>
          <label>資料の公開日
            <input type="date" name="date" onChange={(e) => setAnnounced(e.target.value)} required min={earliest} max={day} />
          </label>
        </div>
        <SourcePreview day={day} hours={hours} manualNow={manualNow} product={product.trim()} release={release.trim()} announced={announced} />
        <label>変更内容<input name="change" required maxLength={120} /></label>
        <label>利用許可の根拠URL<input name="basis" {...https} required placeholder="https://" /></label>
        <label>最短取得間隔（秒）<input type="number" name="interval" min={1} max={86400} step={1} required /></label>
        <label className={styles.confirm}>
          <input type="checkbox" name="confirmed" required />
          選択した候補が同じ提供元・製品・版の資料に対応し、除外対象と重ならないことを確認しました。
          資料の取得、メタデータと照合用ハッシュの保存、外部AIへの入力が許可されていることを確認しました。
        </label>
        <p className={styles.muted}>
          資料の照合・原稿の承認は配信日 {day} の午前6時45分（日本時間）までです。
          登録時には取得もAIへの送信も行いません。
        </p>
        <div className={styles.permission}>
          <label className={styles.confirm}>
            <input type="checkbox" name="draft" disabled={!canDraft} checked={canDraft && draft} onChange={(e) => setDraft(e.target.checked)} />
            <strong>原稿作成も許可する（任意）</strong>
          </label>
          <p className={styles.muted}>
            未選択の場合は資料の照合までです。次のすべてが許可されている場合のみ選択してください。
          </p>
          <ul>
            <li>選択した出典の資料をOpenAI・Geminiに送り、記事を作成する。</li>
            <li>照合用の資料を非公開で保管し、配信日の午前7時15分（繰り越し時は最長で翌日同時刻、日本時間）までに利用を終了する。</li>
            <li>運営が承認した記事を、通常配信と追加経路の許可期限のうち早い方まで掲載する。</li>
          </ul>
          {canDraft && draft && (
            <label>原稿作成・保管・掲載を許可するライセンスのURL
              <input name="draft_basis" {...https} required placeholder="https://" />
            </label>
          )}
        </div>
        <Button ref={submitButtonRef} type="submit">出典を登録する</Button>
      </form>
      <dialog
        ref={dialogRef}
        className={styles.confirmDialog}
        aria-labelledby={confirmTitleId}
        aria-describedby={confirmDescId}
        onCancel={(event) => {
          event.preventDefault();
          closeConfirm();
        }}
        onKeyDown={trapDialogTab}
      >
        {pending && (
          <>
            <h4 id={confirmTitleId}>出典の登録内容を確認</h4>
            <div className={styles.confirmBody} role="region" aria-label="登録確認の詳細" tabIndex={0}>
              <p id={confirmDescId}>
                選択した{pending.ids.length}件を、同じ出典（{sourceKinds[pending.kind]}）に紐付けて登録しますか？
              </p>
              <dl className={styles.confirmMeta}>
                <div>
                  <dt>製品名</dt>
                  <dd><bdi>{sanitizeDisplayText(pending.product)}</bdi></dd>
                </div>
                <div>
                  <dt>発表した版</dt>
                  <dd><bdi>{sanitizeDisplayText(pending.release)}</bdi></dd>
                </div>
                {pending.kind !== "official" && (
                  <div>
                    <dt>出典名</dt>
                    <dd><bdi>{sanitizeDisplayText(pending.sourceName)}</bdi></dd>
                  </div>
                )}
                <div>
                  <dt>原稿作成の許可</dt>
                  <dd>{pending.allowDraft ? "原稿作成も許可します。" : "原稿作成は許可しません。"}</dd>
                </div>
                <div>
                  <dt>登録時の通信</dt>
                  <dd>登録時に外部への通信は行いません。</dd>
                </div>
              </dl>
              <p className={styles.confirmListHeading}>対象の候補（登録順・全{pending.entries.length}件）</p>
              <ol className={styles.confirmList}>
                {pending.entries.map((entry) => (
                  <li key={entry.item.id}>
                    <div className={styles.selectedMeta}>
                      <span>候補 #{entry.number} · {entry.routeLabel}</span>
                      {entry.offList && <span className={styles.offListBadge}>一覧外</span>}
                    </div>
                    <div className={styles.confirmFullTitle}>
                      <bdi>{entry.fullTitle}</bdi>
                    </div>
                  </li>
                ))}
              </ol>
            </div>
            <div className={styles.confirmActions}>
              <Button ref={cancelButtonRef} type="button" variant="outline" onClick={closeConfirm}>
                キャンセル
              </Button>
              <Button type="button" onClick={approveConfirm}>
                登録を確定する
              </Button>
            </div>
          </>
        )}
      </dialog>
    </>
  );
}
