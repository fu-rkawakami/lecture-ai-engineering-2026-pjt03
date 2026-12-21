import { sourceKinds } from "./source-footer";

export type ProductKind = Exclude<keyof typeof sourceKinds, "research">;

export function SourceType({ kind, change }: { kind: ProductKind; change: (value: ProductKind) => void }) {
  return (
    <>
      <label>出典の種類
        <select name="source_kind" value={kind} onChange={e => change(e.target.value as ProductKind)}>
          {(["official", "report", "model_card", "release_record"] as const).map(value =>
            <option key={value} value={value}>{sourceKinds[value]}</option>)}
        </select>
      </label>
      {kind !== "official" && <label>出典名（記事に表示する媒体名・公開元）
        <input name="source_name" required maxLength={120} pattern=".*\S.*" />
      </label>}
    </>
  );
}
