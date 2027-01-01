import { Heart } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Failure, interest, type Card } from "./api";

function unavailable(error: unknown) {
  return error instanceof Failure && ([401, 403, 404].includes(error.status) || error.code === "RUN_CHANGED");
}

export function InterestButton({ card }: { card: Card }) {
  const { entry_id, entry_version } = card;
  const [selected, setSelected] = useState<boolean>();
  const [status, setStatus] = useState<"idle" | "saving" | "restored" | "unchanged" | "unknown">("idle");
  const pending = useRef<AbortController | null>(null);
  // The parent keys this control by both article and published version.
  useEffect(() => {
    if (![entry_id, entry_version].every(id => typeof id === "string" && /^[a-f0-9]{64}$/.test(id))) return;
    const controller = new AbortController();
    const { signal } = controller;
    interest(card, signal).catch(error => {
      if (!signal.aborted && error instanceof Failure && error.status === 409 && !unavailable(error)) return interest(card, signal);
      throw error;
    }).then(value => {
      if (!controller.signal.aborted) setSelected(value);
    }).catch(() => {}); // Older APIs and ineligible readers have no control.
    return () => {
      controller.abort();
      pending.current?.abort();
    };
  }, [entry_id, entry_version]);

  async function toggle() {
    if (pending.current || selected === undefined) return;
    const controller = new AbortController();
    const { signal } = controller;
    pending.current = controller;
    setStatus("saving");
    try {
      const saved = await interest(card, signal, !selected);
      if (signal.aborted) return;
      setSelected(saved);
      setStatus("idle");
    } catch (error) {
      if (signal.aborted) return;
      if (unavailable(error)) {
        setSelected(undefined);
        return;
      }
      // A write may have succeeded. Never replay it or re-open the article to check.
      try {
        const current = await interest(card, signal);
        if (signal.aborted) return;
        setSelected(current);
        setStatus(current === selected ? "unchanged" : "restored");
      } catch (failure) {
        if (signal.aborted) return;
        setSelected(undefined);
        setStatus(unavailable(failure) ? "idle" : "unknown");
      }
    } finally {
      pending.current = null;
    }
  }

  if (selected === undefined) return status === "unknown"
    ? <p className="interest" role="status">「興味あり」の状態を確認できませんでした。</p> : null;
  return (
    <div className="interest">
      <button type="button" aria-pressed={selected} aria-disabled={status === "saving"} onClick={toggle}>
        <Heart aria-hidden size={21} fill={selected ? "currentColor" : "none"} />
        興味あり
      </button>
      <span role="status">
        {status === "saving" ? "保存中…" :
          status === "unchanged" ? "変更は反映されていません。" :
          status === "restored" ? "変更が反映されました。" :
          selected ? "もう一度押すと取り消せます" : ""}
      </span>
    </div>
  );
}
