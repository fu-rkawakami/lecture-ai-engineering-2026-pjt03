import styles from "./operations.module.css";

type Line = { today: number; reserved: number; month: number; month_reserved: number; ceiling: number };
type Pool = { reserved: number; spent: number };
type Allocation = {
  daily: Pool; development: Pool; unallocated: Pool;
  daily_available: number; development_limit: number; development_available: number;
};
export type ApiCosts = {
  allocation?: Record<"openai" | "google", Allocation> | null;
  day: string;
  providers: { openai: Line; google: Line };
  total: Line;
  incomplete: boolean;
};

const usd = new Intl.NumberFormat("en-US", {
  style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 6,
});
const fmt = (microUsd: number) => usd.format(microUsd / 1_000_000);
const rows: [string, keyof Line][] = [
  ["本日", "today"],
  ["本日の未精算", "reserved"],
  ["日額上限", "ceiling"],
  ["今月累計", "month"],
  ["今月の未精算", "month_reserved"],
];

export function CostTable({ data, sharedDaily }: { data: ApiCosts; sharedDaily?: boolean }) {
  return (
    <section aria-label="API費用の内訳" className={styles.costs}>
      <div tabIndex={0} role="region" aria-label="提供元別の費用">
        <table>
          <caption>API費用の内訳　{data.day}（日本時間・米ドル）</caption>
          <thead>
            <tr><th scope="col">項目</th><th scope="col">OpenAI</th><th scope="col">Gemini</th><th scope="col">合計</th></tr>
          </thead>
          <tbody>
            {rows.map(([label, key]) => (
              <tr key={key}>
                <th scope="row">
                  {key === "ceiling" && sharedDaily ? "日額上限（実日付基準）" : label}
                </th>
                <td>{fmt(data.providers.openai[key])}</td>
                <td>{fmt(data.providers.google[key])}</td>
                <td>{fmt(data.total[key])}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {sharedDaily && (
        <p>
          手動運転では、費用の集計日（{data.day}）が仮想日の場合があり、日額上限は実日付基準で適用されます。両者が同じ日の値とは限りません。
        </p>
      )}
      {data.allocation && <div tabIndex={0} role="region" aria-label="本日の用途別予算">
        <table>
          <caption>本日の用途別予算</caption>
          <thead><tr><th scope="col">用途</th><th scope="col">推定額</th><th scope="col">未精算</th><th scope="col">予約可能</th></tr></thead>
          <tbody>
            {(["openai", "google"] as const).flatMap(id => {
              const a = data.allocation![id];
              const name = id === "openai" ? "OpenAI" : "Gemini";
              return (["daily", "development", "unallocated"] as const).map(pool => {
                const { spent, reserved } = a[pool];
                if (pool === "unallocated" && !spent && !reserved) return null;
                return <tr key={id + pool}>
                  <th scope="row">{name} {pool === "daily" ? "定期" : pool === "development" ? "検証" : "未分類"}</th>
                  <td>{fmt(spent)}</td><td>{fmt(reserved)}</td>
                  <td>{pool === "unallocated" ? "—" : fmt(pool === "daily" ? a.daily_available : a.development_available)}</td>
                </tr>;
              });
            })}
          </tbody>
        </table>
        <p>本日の検証上限は、OpenAI {fmt(data.allocation.openai.development_limit)}、Gemini {fmt(data.allocation.google.development_limit)}です。定期処理は検証の未使用分も使えます。予約可能額は共通の残り枠を含むため合算できません。未分類の過去分も検証の枠から差し引きます。</p>
      </div>}
      <p>この環境で使った検索・生成・照合などの推定額です。各社の残高、AWS利用料、別環境の試験は含みません。</p>
      <p>予約日で集計し、使用量が分かる失敗分も含めます。未精算は別枠で表示し、予算の判定には含めます。日額上限は各社と合計の両方に適用します。</p>
      {data.incomplete && <p>提供元が不明な費用は合計にのみ含みます。</p>}
    </section>
  );
}
