"use client";

import { useState } from "react";
import { scores, type Matrix } from "./scores";
import { duration } from "./review";
import { names, states as routeStates, reason } from "./discovery";
import { Trend } from "./trend";
import ui from "./insights.module.css";

type Day = {
  day: string;
  state: string | null;
  monitor: string | null;
  awaiting_primary?: boolean;
  visible: number | null;
  features: number;
  zero_reason?: string | null;
  route_outcomes?: Record<string,{status:string; count:number|null; reason:string}>;
} & Record<"received"|"eligible"|"related"|"drafts"|"approved"|"published"|"edited"|
  "held"|"questions"|"approved_questions"|"seconds"|"cost", number | null>;

export type Insights = {
  days: Day[];
  visible_total: number;
  quality: Matrix & {
    paired:{count:number;fixed:number;introduced:number;persistent:number};
    before: Matrix; after: Matrix; profiles: Record<string,Matrix>;
    seconds:number; measured:number; edits:number; field_counts:Record<string,number>;
  };
};
const stages = [
  ["received","収集"],["eligible","選定対象"],["related","講義関連"],
  ["drafts","確認原稿"],["approved","承認済み"],["published","朝の掲載"],
] as const;
const states: Record<string,string> = {
  DONE:"完了", WAITING:"再開待ち", FAILED:"失敗", RUNNING:"処理中",
  PARTIAL:"一部未完了", OK:"正常", CHECK_REQUIRED:"要確認",
};
export const statusLabel = (status?: string | null) => status ? states[status] ?? status : "記録なし";
const fields:Record<string,string> = {
  title:"見出し", summary:"要約", explanation:"解説", focus:"着眼点", discussion:"議論の問い",
  situation:"状況", choices:"判断の選択肢", reasons:"理由の選択肢", conditions:"条件",
  answer:"正解", rationale:"設問解説",
};
const ratio = (n:number|null,d:number|null) => n===null || !d ? "未測定" :
  (100*n/d).toFixed(1)+"%（"+n+"/"+d+"）";
const money = (n:number|null) => n===null ? "未確定" : "$"+(n/1e6).toFixed(6);
const visibleSummary = (d:Day) => {
  if (d.visible === null) return "—（配信・追加なし）";
  const total = d.visible.toLocaleString("ja-JP") + " 件";
  if (d.visible === 0 && d.features === 0) return total;
  const regular = Math.max(0, d.visible - d.features).toLocaleString("ja-JP");
  const manual = d.features.toLocaleString("ja-JP");
  return `${total}（通常 ${regular} 件・手動追加 ${manual} 件）`;
};

function Pairs({rows}:{rows:[string,string][]}) {
  return <dl className={ui.pairs}>{rows.map(([k,v])=>
    <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>;
}

export function Performance({data}:{data:Insights}) {
  const [date,setDate] = useState("");
  const {days}=data;
  const d=days.find(row=>row.day===date) ?? days[days.length-1];
  const checks=days.filter(row=>row.monitor!==null);
  return <section className={ui.report}>
    <div className={ui.heading}>
      <h2>収集から掲載まで</h2>
      <select aria-label="配信日" value={d.day} onChange={e=>setDate(e.target.value)}>
        {[...days].reverse().map(row=><option key={row.day} value={row.day}>{row.day} 配信分</option>)}
      </select>
    </div>
    <p className={ui.note}>
      夜間処理　{d.awaiting_primary ? "一次資料の確認待ち" : statusLabel(d.state)}　　 朝の監視　{statusLabel(d.monitor)}
    </p>
    <dl className={ui.flow}>
      {stages.map(([k,title])=><div key={k}><dt>{title}</dt><dd>{d[k]??"—"}</dd></div>)}
    </dl>
    <Pairs rows={[
      ["現在公開中", visibleSummary(d)],
    ]}/>
    {d.zero_reason && <p className={ui.note}>{d.zero_reason}</p>}
    <p className={ui.note}>前夜の処理を翌朝の配信日に集計します。承認済みと現在公開中は現在の件数、朝の掲載は掲載時点の件数です。「—」は未測定または記録なしです。</p>
    <div className={ui.split}>
      <Pairs rows={[
        ["保留", d.held===null ? "未測定" : d.held+" 件"],
        ["原稿・設問の修正率", ratio(d.edited,d.drafts)],
        ["設問承認率", ratio(d.approved_questions,d.questions)],
      ]}/>
      <Pairs rows={[
        ["確認時間",d.seconds===null ? "未測定" : duration(d.seconds)],
        ["配信分の推論費用",money(d.cost)],
        ["掲載1件あたり",d.published && d.cost!==null ? money(d.cost/d.published) : "未測定"],
      ]}/>
    </div>
    {d.route_outcomes && <section className={ui.group}>
      <h3>追加情報源の取得状況</h3>
      <Pairs rows={Object.entries(d.route_outcomes).map(([id,row]) => [
        names.get(id) ?? id,
        [routeStates.get(row.status) ?? "未確認", row.count===null ? "" : row.count+" 件",
          row.reason ? reason(row.reason) : ""].filter(Boolean).join("　"),
      ])}/>
      <p className={ui.note}>各情報源の取得件数には、ほかの情報源と重複する候補も含みます。</p>
    </section>}
    <h2>直近の7配信日</h2>
    <p className={ui.note}>全期間の現在公開中　{data.visible_total.toLocaleString("ja-JP")} 件　　監視結果が正常だった割合　{ratio(checks.filter(row=>row.monitor==="OK").length,checks.length)}　未記録日は集計外です。</p>
    <Trend days={days}/>
    <p className={ui.note}>確認時間は保存した操作の合計です。推論費用は失敗を含む配信分の記録から計算した推定額で、精算待ちのある日は表示しません。日額上限の集計は日本時間の予約日が基準です。</p>
  </section>;
}

function Results({title,m}:{title:string;m:Matrix}){
  const r=scores(m);
  return <section className={ui.group}>
    <h3>{title}</h3>
    <Pairs rows={[
      ["判定数",r.count+" 件"],["一致率",r.agreement],["誤り検出率",r.recall],
      ["見逃し率",r.missed],["誤保留率",r.falsePositive],
    ]}/>
  </section>;
}

export function Quality({data}:{data:Insights}) {
  const q=data.quality, r=scores(q);
  const edits=Object.entries(q.field_counts).sort((a,b)=>b[1]-a[1]);
  return <section className={ui.report}>
    <h2>照合AIと人の判定</h2>
    <p className={ui.note}>直近7配信日で人が事実確認した原稿 {r.count} 件。承認や却下だけの原稿は含みません。</p>
    <div className={ui.split}>
      <table className={ui.matrix}>
        <caption>判定の内訳（件）</caption>
        <thead><tr><th scope="col">照合結果</th><th scope="col">人が誤りあり</th><th scope="col">人が誤りなし</th></tr></thead>
        <tbody>
          <tr><th scope="row">AI保留</th><td>{q.tp}<small>検出</small></td><td>{q.fp}<small>誤保留</small></td></tr>
          <tr><th scope="row">AI通過</th><td>{q.fn}<small>見逃し</small></td><td>{q.tn}<small>一致</small></td></tr>
        </tbody>
      </table>
      <Results title="判定した全原稿" m={q}/>
    </div>
    <p className={ui.note}>人が誤りありとした原稿を基準に検出率と見逃し率を、誤りなしとした原稿を基準に誤保留率を算出します。設問だけの変更は同じ原稿として扱い、原稿の版ごとに最後の有効判定を採用し、分母が0なら未測定です。</p>
    <h2>原稿の修正前後</h2>
    <p className={ui.note}>同じ論文で初稿と修正後の両方を判定したものは {q.paired.count} 件です。修正が複数回あるときは最後に判定した版と比べます。</p>
    {q.paired.count>0 && <Pairs rows={[
      ["誤りを解消",q.paired.fixed+" 件"],
      ["誤りが残った",q.paired.persistent+" 件"],
      ["修正後に誤りが発生",q.paired.introduced+" 件"],
      ["両方とも誤りなし",(q.paired.count-q.paired.fixed-q.paired.persistent-q.paired.introduced)+" 件"],
    ]}/>}
    <p className={ui.note}>以下は片方だけ判定した原稿も含みます。対象が異なるため、率の差だけでは改善の効果を判断できません。</p>
    <div className={ui.split}><Results title="初稿" m={q.before}/><Results title="修正後の各版" m={q.after}/></div>
    <h2>照合モデルと指示文の版別</h2>
    {Object.keys(q.profiles).length===0 && <p className={ui.note}>判定が記録されると版ごとの結果を表示します。</p>}
    <div className={ui.split}>{Object.entries(q.profiles).map(([name,m])=>
      <Results key={name} title={name.replace(/([a-f0-9]{10})[a-f0-9]{54}$/, "$1")} m={m}/>)}</div>
    <h2>修正した箇所</h2>
    <p className={ui.note}>保存した編集 {q.edits} 回　／　確認時間 {q.measured ? duration(q.seconds) : "未測定"}（{q.measured} 操作）</p>
    <Pairs rows={edits.map(([name,n])=>[fields[name]??name,n+" 回"])}/>
  </section>;
}
