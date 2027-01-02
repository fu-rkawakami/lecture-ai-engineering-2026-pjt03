import { buildCostTableView, type ApiCosts } from "./api-costs-model";
import styles from "./operations.module.css";

export type { ApiCosts };

export function CostTable({ data, sharedDaily }: { data: ApiCosts; sharedDaily?: boolean }) {
  const view = buildCostTableView(data, sharedDaily);
  return (
    <section aria-label="API費用の内訳" className={styles.costs}>
      <div tabIndex={0} role="region" aria-label="提供元別の費用">
        <table>
          <caption>{view.caption}</caption>
          <thead>
            <tr><th scope="col">項目</th><th scope="col">OpenAI</th><th scope="col">Gemini</th><th scope="col">合計</th></tr>
          </thead>
          <tbody>
            {view.summaryRows.map((row) => (
              <tr key={row.key}>
                <th scope="row">{row.label}</th>
                <td>{row.openai}</td>
                <td>{row.google}</td>
                <td>{row.total}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {view.sharedDailyNote && <p>{view.sharedDailyNote}</p>}
      {view.allocation && <div tabIndex={0} role="region" aria-label="本日の用途別予算">
        <table>
          <caption>本日の用途別予算</caption>
          <thead><tr><th scope="col">用途</th><th scope="col">推定額</th><th scope="col">未精算</th><th scope="col">予約可能</th></tr></thead>
          <tbody>
            {view.allocation.rows.map((row) => (
              <tr key={row.key} data-pool={row.pool}>
                <th scope="row">{row.label}</th>
                <td>{row.spent}</td>
                <td>{row.reserved}</td>
                <td>{row.available}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <p>{view.allocation.limitSummary}</p>
      </div>}
      <p>この環境で使った検索・生成・照合などの推定額です。各社の残高、AWS利用料、別環境の試験は含みません。</p>
      <p>予約日で集計し、使用量が分かる失敗分も含めます。未精算は別枠で表示し、予算の判定には含めます。日額上限は各社と合計の両方に適用します。</p>
      {view.incompleteNote && <p>{view.incompleteNote}</p>}
    </section>
  );
}
