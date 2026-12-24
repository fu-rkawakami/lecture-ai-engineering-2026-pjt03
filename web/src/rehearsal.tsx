import { useEffect, useState, type ReactNode } from "react";
import { CloudAttribution } from "./cloud-notes";
import { sourceUrl } from "./source-url";
import { StorySections } from "./story-sections";
import { Button } from "./ui/button";
import styles from "./rehearsal.module.css";

type Draft = {
  date: string; issuer: string; url: string; title: string; summary: string;
  primary: number; explanation: string; detail?: string; example?: string; significance?: string;
};
type Day = {
  issue: string; candidates: number; tested: number; excluded: number; held: number;
  papers: number | null; drafts: Draft[];
};
export type Week = { until: number; days: Day[] };
const label = (day: Day) => day.issue.slice(5).replace("-", "/");

function Run({ days }: Week) {
  const [step, setStep] = useState(0);
  const [votes, setVotes] = useState<Record<string, string>>({});
  const [overview, setOverview] = useState(false);
  const day = days[step];
  const count = (d: Day, choice: string) =>
    d.drafts.filter((_, i) => votes[d.issue + i] === choice).length;
  const ready = days.filter(d => d.drafts.length || d.papers).length;
  const known = days.every(d => d.papers !== null);

  return <>
    <div className={styles.bar}>
      <strong>プレ本番　12/18〜12/24</strong>
      <Button variant="outline" onClick={() => setOverview(!overview)}>
        {overview ? "日別の確認に戻る" : "7日間の結果を見る"}
      </Button>
    </div>
    <p>製品は発表から7日以内の候補を再検証した結果です。仮の判断は画面を離れると消え、実際の記事は掲載されません。</p>
    {overview ? <>
      <h3>{known ? "確認に進めた日　" + ready + " / 7日" : "論文の記録がない日があります"}</h3>
      <p>製品は再検証の合格数、論文は当時の確認待ち到達数です。論文は件数のみで、仮掲載の対象外です。</p>
      <table className={styles.table}>
        <thead><tr><th>配信日</th><th>製品</th><th>論文</th><th>仮掲載</th><th>仮却下</th></tr></thead>
        <tbody>{days.map((d, i) => <tr key={d.issue}>
          <th scope="row"><button className="text-accent underline min-h-11" onClick={() => {
            setStep(i); setOverview(false);
          }}>{label(d)}</button></th>
          <td>{d.drafts.length}</td><td>{d.papers ?? "不明"}</td>
          <td>{count(d, "yes")}</td><td>{count(d, "no")}</td>
        </tr>)}</tbody>
      </table>
      <p>未判断の製品は仮掲載しません。日付を選ぶと、候補から原稿に進んだ件数を確認できます。</p>
    </> : <>
      <nav className={styles.days} aria-label="仮想配信日">{days.map((d, i) =>
        <button key={d.issue} aria-pressed={step === i} onClick={() => setStep(i)}>{label(d)}</button>)}</nav>
      <div key={day.issue}>
        <h3 aria-live="polite">{label(day)} 配信分　製品 {day.drafts.length}件・論文 {day.papers === null ? "記録なし" : day.papers + "件"}</h3>
        <p>製品候補 {day.candidates}件のうち {day.tested}件を検証（未検証 {day.candidates - day.tested}件）。{!day.candidates
          ? "候補がありません。" : !day.tested ? "検証に進める候補がありませんでした。"
          : "選定除外 " + day.excluded + "件、保留 " + day.held + "件、合格 " + day.drafts.length + "件。"}</p>
        {!!day.papers && <p>論文は当時の確認待ち到達数のみです。過去の審査はやり直しません。</p>}
        {day.drafts.map((draft, i) => {
          const id = day.issue + i;
          const url = sourceUrl(draft.url);
          return <article className={styles.card} key={id}>
            <strong>{draft.title}</strong>
            <p>{draft.summary}</p>
            <details><summary>原稿と講義のつながり</summary>
              <StorySections body={draft}/>
              <strong>第{draft.primary}回</strong><p>{draft.explanation}</p>
            </details>
            <small>{draft.date} 発表　{url ? <a className="underline text-accent" href={url.href}
              target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">{draft.issuer}</a> : draft.issuer}</small>
            <CloudAttribution urls={[draft.url]} />
            <div className={styles.bar}>{[["yes","仮承認"],["no","仮却下"]].map(([key, text]) =>
              <Button key={key} aria-pressed={votes[id] === key} variant={votes[id] === key ? "default" : "outline"}
                onClick={() => setVotes({...votes, [id]: votes[id] === key ? "" : key})}>{text}</Button>)}</div>
          </article>;
        })}
        <div className={styles.bar}>
          <span aria-live="polite">朝7時の仮掲載 {count(day, "yes")}件</span>
          <Button onClick={() => step === days.length - 1 ? setOverview(true) : setStep(step + 1)}>
            {step === days.length - 1 ? "結果を確認" : "翌日へ　" + label(days[step + 1])}</Button>
        </div>
      </div>
    </>}
  </>;
}

export function Rehearsal({ load, enabled, children }: {
  load: () => Promise<Week>; enabled: boolean; children: ReactNode;
}) {
  return enabled ? <Session load={load}>{children}</Session> : children;
}

function Session({ load, children }: { load: () => Promise<Week>; children: ReactNode }) {
  const [week, setWeek] = useState<Week>();
  const [waiting, setWaiting] = useState(false);
  const [error, setError] = useState(false);
  useEffect(() => {
    if (!week) return;
    const expire = () => {
      if (Date.now() >= week.until * 1000) { setWeek(undefined); setError(true); }
    };
    const timer = setTimeout(expire, Math.max(0, week.until * 1000 - Date.now()) + 1);
    document.addEventListener("visibilitychange", expire);
    return () => { clearTimeout(timer); document.removeEventListener("visibilitychange", expire); };
  }, [week]);
  return <><section className={styles.box} aria-label="プレ本番">
    {week ? <>
      <Run {...week}/>
      <Button variant="ghost" onClick={() => setWeek(undefined)}>仮の判断を消して閉じる</Button>
    </> : <div className={styles.bar}>
      <span>{error ? "検証記録を開けません。利用期限や接続を確認してください。" : "保存済みの結果で1日ずつ掲載判断を試す"}</span>
      <Button variant="outline" disabled={waiting} onClick={async () => {
        setWaiting(true);
        setError(false);
        try {
          const data = await load();
          if (data.days.length !== 7 || data.until * 1000 <= Date.now()) throw Error();
          setWeek(data);
        } catch { setError(true); } finally { setWaiting(false); }
      }}>{waiting ? "取得中…" : "プレ本番を開く"}</Button>
    </div>}
  </section>{!week && children}</>;
}
