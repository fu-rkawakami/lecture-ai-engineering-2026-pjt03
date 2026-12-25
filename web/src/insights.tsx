"use client";

import { useEffect, useRef } from "react";
import { scores, type Matrix } from "./scores";
import { duration } from "./review";
import { names, states as routeStates, reason } from "./discovery";
import { firstRunReason, morning, outcome } from "./edition";
import {
  isInitialEmptySharedDay,
  shouldShowTrend,
  validDiscoveryStops,
  type AdminDay,
  type AdminInsights,
  type AdminPipeline,
} from "./insights-model";
import { Trend } from "./trend";
import ui from "./insights.module.css";

type Pipeline = AdminPipeline;
type Day = AdminDay;
export type Insights = AdminInsights;
const states: Record<string,string> = {
  DONE:"完了", WAITING:"再開待ち", FAILED:"失敗", RUNNING:"処理中",
  PARTIAL:"一部未完了", OK:"正常終了", CHECK_REQUIRED:"一部失敗",
};
export const statusLabel = (status?: string | null) => status ? states[status] ?? status : "記録なし";
const fields:Record<string,string> = {
  title:"見出し", summary:"要約", explanation:"解説", related_note:"関連講義の視点", focus:"着眼点", discussion:"議論の問い",
  situation:"状況", choices:"判断の選択肢", reasons:"理由の選択肢", conditions:"条件",
  answer:"正解", rationale:"設問解説",
};
const ratio = (n:number|null,d:number|null) => n===null || !d ? "未測定" :
  (100*n/d).toFixed(1)+"%（"+n+"/"+d+"）";
const money = (n:number|null) => n===null ? "未確定" : "$"+(n/1e6).toFixed(6);
const visibleSummary = (d:Day) => {
  if (d.visible === null) return "配信・追加なし";
  const total = d.visible.toLocaleString("ja-JP") + " 件";
  if (d.features === 0) return total;
  const regular = Math.max(0, d.visible - d.features).toLocaleString("ja-JP");
  const manual = d.features.toLocaleString("ja-JP");
  return `${total}（${d.fact_replay ? "日次・補完込み" : "通常"} ${regular} 件・手動追加 ${manual} 件）`;
};

function Pairs({rows}:{rows:[string,string][]}) {
  return <dl className={ui.pairs}>{rows.map(([k,v])=>
    <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>;
}

const count = (n:number | null) => n === null ? "未測定" : n.toLocaleString("ja-JP") + " 件";
const checked = (p:Pipeline) => p.judge_hold + p.validation_hold + p.check_error + p.passed;

function StageReport({d}:{d:Day}) {
  const p = d.pipeline;
  const pending = d.state === "RUNNING" || d.state === "WAITING";
  if (!p) return <p className={ui.note}>
    {pending ? "選定・照合の内訳は処理が終わると表示されます。" :
      "この配信日には選定・照合の内訳が記録されていません。"}
  </p>;
  const outcomes: [string, number][] = [
    ["講義との関連なし", p.excluded], ["選定を保留", p.selection_hold],
    ["作成枠の上限", p.deferred], ["照合前に生成を保留", p.generation_hold],
    ["照合AIが指摘", p.judge_hold], ["プログラムの検査で保留", p.validation_hold],
    ["照合・再修正が未完了", p.check_error],
  ];
  const stops = outcomes.filter(([,n]) => n > 0);
  const total = outcomes.reduce((n,[,v]) => n + v,p.passed);
  return <section className={ui.group} aria-label="選定と照合の内訳">
    <h3>選定と照合の内訳</h3>
    <div className={ui.steps}>
      <Pairs rows={[
        ["今回の選定対象", count(total)],
        ["原稿を生成して照合へ", count(checked(p))],
        ["照合通過", count(p.passed)],
      ]}/>
      <div>
        {stops.length ? <Pairs rows={stops.map(([k,n]) => [k,count(n)])}/> :
          <p className={ui.note}>{total ? "全件が照合を通過しました。" : "新たに選定した素材はありません。"}</p>}
      </div>
    </div>
    {p.generation_hold > 0 && <p className={ui.note}>
      生成保留の内訳　{d.generation_summary ?? "この配信日の詳しい理由は記録から確認できません。"}
    </p>}
    {p.check_error > 0 && <p className={ui.note}>
      照合・再修正が未完了の内訳　{d.check_error_summary ?? "この配信日の詳しい理由は記録から確認できません。"}
    </p>}
    {p.validation_hold > 0 && <p className={ui.note}>
      機械検査の内訳　{d.validation_summary ?? "この配信日の詳しい理由は記録から確認できません。"}
    </p>}
    <p className={ui.note}>自動修正を試みた原稿 {p.repaired} 件（うち通過 {p.repaired_passed} 件）。
      処理開始時の既存原稿 {p.previous} 件は上の内訳に含みません。</p>
  </section>;
}

function CheckSummary({days}:{days:Day[]}) {
  const records = days.flatMap(d => d.pipeline ? [d.pipeline] : []);
  if (!records.length) return null;
  const sum = (key:keyof Pipeline) => records.reduce((n,p) => n + p[key],0);
  const reached = records.reduce((n,p) => n + checked(p),0);
  return <section className={ui.group} aria-label="自動照合の集計">
    <h2>自動照合の結果</h2>
    <p className={ui.note}>直近7配信日のうち内訳のある {records.length} 日分。最後に完了した選定処理で原稿ごとに最終結果を1回数えます。人の評価による正確さは下の表で確認できます。</p>
    <div className={ui.steps}>
      <Pairs rows={[
        ["照合対象",count(reached)],["照合通過",count(sum("passed"))],
        ["自動修正後の通過率",ratio(sum("repaired_passed"),sum("repaired"))],
      ]}/>
      <Pairs rows={[
        ["照合AIが指摘", count(sum("judge_hold"))],
        ["プログラムの検査で保留", count(sum("validation_hold"))],
        ["照合・再修正が未完了", count(sum("check_error"))],
      ]}/>
    </div>
  </section>;
}

export function ReaderUsage({views, answers, early, sharedDaily}: {
  views: number; answers: number; early?: boolean; sharedDaily?: boolean;
}) {
  const times = (n: number) => n.toLocaleString("ja-JP") + " 回";
  return (
    <section className={ui.report} aria-labelledby="reader-usage">
      <h2 id="reader-usage">読者の利用状況（全期間）</h2>
      <Pairs rows={[
        ["記事詳細の閲覧", times(views)],
        ["理解度チェックの回答", times(answers)],
      ]}/>
      <p className={ui.note}>
        {sharedDaily
          ? "この手動運転での本人の閲覧と回答を集計しています。同じ回答の再送は1回と数えます。"
          : early
          ? "現在は本人限定です。管理者が記事を開いたり回答したりしても、回数は増えません。"
          : "読者の再閲覧も含みます。同じ回答の再送は1回と数え、管理者の操作は集計に含みません。"}
      </p>
    </section>
  );
}

function SourceOutcomes({d}:{d: Day}) {
  const routeRows = d.route_outcomes ? Object.entries(d.route_outcomes) : [];
  const searchRows = d.search_counts
    ? ([["ja","日本語"],["en","英語"]] as const).flatMap(([lang,label]): [string,string][] => {
        const stats = d.search_counts?.[lang];
        if (!stats) return [];
        const limits = stats.requested === undefined ? "" :
          `（API指定 ${stats.requested} 回、予約 ${stats.cap} 回分）`;
        const done = stats.completed === undefined ? "" : `、完了 ${stats.completed} 件`;
        return [[`Web検索の操作数・${label}`, `報告 ${stats.reported} 件${done}${limits}`]];
      })
    : [];
  if (routeRows.length === 0 && searchRows.length === 0) return null;
  return <section className={ui.sources} aria-label="情報源別の取得結果">
    <h3>情報源別の取得結果</h3>
    {routeRows.length > 0 && <>
      <Pairs rows={routeRows.map(([id,row]) => [
        names.get(id) ?? id,
        [routeStates.get(row.status) ?? "未確認", row.count===null ? "" :
          id === "durability" ? "全期間 " + count(row.count) +
            (d.durability_dated_count === undefined ? "" : "　直近 " + count(d.durability_dated_count)) : count(row.count),
          row.reason ? reason(row.reason) : ""].filter(Boolean).join("　"),
      ])}/>
      <p className={ui.note}>各情報源の取得件数（更新項目・候補単位）には、ほかの情報源と重複する候補も含みます。</p>
    </>}
    {searchRows.length > 0 && <details>
      <summary>Web検索の操作詳細</summary>
      <Pairs rows={searchRows}/>
    </details>}
  </section>;
}

function Intake({d}:{d: Day}) {
  const f = d.funnel;
  const old = d.discovery;
  const reasons = validDiscoveryStops(d.discovery_stops);
  if (!f && !old && !reasons.length) return null;
  // Older editions carry eligible as discovery.evidence. It is not proof of source availability.
  const legacy = old && f?.fetched == null && f?.evidence == null;
  const flow: [string, number | null][] = f && !legacy ? [
    ["各情報源の取得数（重複含む）", f.fetched],
    ...(f.in_window != null && f.in_window !== f.fetched ? [["対象期間内", f.in_window] as [string,number]] : []),
    ["統合後の候補", f.merged], ["出典資料を確認できた候補", f.evidence],
    ["鮮度の条件を満たす候補", f.fresh], ["生成して照合に進んだ原稿", f.generated],
    ["照合結果あり（保留含む）", f.checked], ["確認待ちに到達した原稿", f.drafted],
  ] : old ? [
    ["統合後の候補", old.merged], ["日時条件を確認", old.fresh],
    ["選定対象", old.evidence], ["確認待ちに到達した原稿", old.drafted],
  ] : [];
  const stop = flow.findIndex(([,n],i) => n === 0 && i > 0 && (flow[i-1][1] ?? 0) > 0);
  const tail = stop >= 0 && flow.slice(stop+1).every(([,n]) => n === 0) ? flow.length-stop-1 : 0;
  const labels: Record<string,string> = {
    "Hub・その他の新着を確認": "Hubの新着・出典資料待ち（その他）",
    "Hub・登録企業の新着を確認": "Hubの新着・出典資料待ち（登録企業候補）",
    "Hub・既出または初検出の対象外": "Hubで確認済み、または新着の対象外",
    "公式リンク候補・資料の確認待ち": "公式リンク候補あり・資料の確認待ち",
  };
  const rows = (from:number, to:number) => <dl className={ui.sequence}>
    {flow.slice(from,to).map(([label,n],i) =>
      <div key={label} data-stop={i+from === stop}><dt>{label}</dt><dd>{count(n)}</dd></div>
    )}
  </dl>;
  const reasonRows = (list:[string,number][]) =>
    <Pairs rows={list.map(([label,n])=>[labels[label] ?? label, count(n)])}/>;
  return <section className={ui.intake} aria-label="初回集計">
    <div>
      <h3>収集から原稿作成まで</h3>
      {rows(0,flow.length-tail)}
      {tail > 0 && <details>
        <summary>以降の{tail}工程はすべて0件</summary>
        {rows(flow.length-tail,flow.length)}
      </details>}
    </div>
    {!!reasons.length && <div>
      <h3>原稿に進まなかった理由</h3>
      {reasonRows(reasons.slice(0,3))}
      {reasons.length > 3 && <details>
        <summary>ほかの理由を表示（{reasons.length-3}項目）</summary>
        {reasonRows(reasons.slice(3))}
      </details>}
    </div>}
    <p className={ui.note}>初回集計のみ。確認待ちに進んだ後の承認・却下で件数は変わりません。</p>
  </section>;
}

function EditionResult({d, snapshot, openTab, showSources}: {
  d: Day; snapshot: number; openTab: (tab: "原稿" | "情報源") => void; showSources: boolean;
}) {
  const timing = morning(d, snapshot);
  const explain = d.zero_reason || (d.drafts === 0 && !d.published ? firstRunReason(d) : undefined);
  const tone = timing.refresh || d.monitor === "CHECK_REQUIRED" || ["FAILED","PARTIAL"].includes(d.state ?? "")
    ? "attention" : d.published ? "success" : "normal";
  const link = d.drafts ? "原稿" : showSources && (d.awaiting_primary || validDiscoveryStops(d.discovery_stops).length > 0) ? "情報源" : null;
  return <section className={ui.result} aria-label="配信の状況" data-tone={tone}>
    <div className={ui.lead}>
      <div aria-live="polite">
        <p className={ui.editionDate}>{d.day} 配信分</p>
        <h3>{outcome(d, snapshot)}</h3>
        {explain && <p>{explain}</p>}
        {timing.refresh && <p>朝の記録が揃っていません。「更新」で最新の結果を確認してください。</p>}
      </div>
      {link && <button type="button" onClick={()=>openTab(link)}>{link === "原稿" ? "原稿一覧へ" : "情報源へ"} →</button>}
    </div>
    <dl className={ui.milestones}>
      <div><dt>前日の収集・選定</dt><dd>{d.awaiting_primary ? "一次資料の確認待ち" : d.state === "DONE" ? "処理終了" : statusLabel(d.state)}</dd></div>
      <div><dt>7:00 掲載</dt><dd>{timing.publication}</dd></div>
      <div><dt>7:15 動作確認</dt><dd>{d.monitor ? statusLabel(d.monitor) : timing.check}</dd></div>
    </dl>
  </section>;
}

export function ReportHeading({kind, days, date, choose}: {
  kind: "配信" | "収集";
  days: string[];
  date: string;
  choose: (day: string) => void;
}) {
  return <header className={ui.report}>
    <div className={ui.heading}>
      <h2>{kind}実績</h2>
      <select aria-label={kind + "日"} value={date} onChange={e => choose(e.target.value)}>
        {days.map(day => <option key={day} value={day}>{day} {kind}分</option>)}
      </select>
    </div>
  </header>;
}

export function Performance({data, selection, choose, snapshot, openTab, showSources, sharedDaily}:{
  snapshot: number;
  sharedDaily?: boolean;
  openTab: (tab: "原稿" | "情報源") => void;
  showSources: boolean;
  data: Insights;
  selection: {day: string; jump?: boolean};
  choose: (day: string) => void;
}) {
  const notice = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!selection.jump) return;
    notice.current?.focus({preventScroll: true});
    notice.current?.scrollIntoView({block: "start"});
  }, [selection]);
  const date = selection.day;
  const {days}=data;
  const d=days.find(row=>row.day===date) ?? days[days.length-1];
  const checks=days.filter(row=>row.monitor!==null);
  if (!d) return <section className={ui.report} aria-label="配信実績の空状態">
    <h2>配信実績</h2>
    <p className={ui.note}>配信日の記録はまだありません。初回の収集・選定や掲載が実行されると表示されます。</p>
  </section>;
  const timing = morning(d, snapshot);
  const initialEmpty = isInitialEmptySharedDay(days, d, sharedDaily, timing.missing);
  const showTrend = shouldShowTrend(days, sharedDaily);
  const reached = d.funnel?.drafted ?? d.discovery?.drafted ?? null;
  const showReached = !!(d.funnel || d.discovery);
  return <section className={ui.report}>
    <ReportHeading kind="配信" days={days.map(row => row.day).reverse()} date={d.day} choose={choose} />
    {date && date !== d.day && <p role="status">指定した配信日は表示期間外のため、最新の配信分を表示しています。</p>}
    {initialEmpty ? (
      <section className={ui.result} aria-label="配信の状況" data-tone="normal">
        <div className={ui.lead}>
          <div aria-live="polite">
            <p className={ui.editionDate}>{d.day} 配信分</p>
            <h3>初日の実績はまだありません</h3>
            <p>初回の収集・選定や掲載が実行されると、ここに結果が表示されます。</p>
          </div>
        </div>
        <dl className={ui.milestones}>
          <div><dt>7:00 掲載</dt><dd>{timing.publication}</dd></div>
          <div><dt>7:15 動作確認</dt><dd>{timing.check}</dd></div>
        </dl>
      </section>
    ) : <>
    <EditionResult d={d} snapshot={snapshot} openTab={openTab} showSources={showSources}/>
    {d.monitor === "CHECK_REQUIRED" && (
      <div className={ui.monitorNotice} tabIndex={-1} ref={notice}
        role="region" aria-label={`${d.day} 日次処理の詳細`}>
        <strong>{d.day} 配信分　{d.monitor_note ?? "朝の監視で確認が必要な項目がありました。"}</strong>
        {d.pipeline && (d.pipeline.generation_hold > 0 || d.pipeline.check_error > 0) && (
          <div>
            {d.pipeline.generation_hold > 0 && <span>生成保留 {count(d.pipeline.generation_hold)}　</span>}
            {d.pipeline.check_error > 0 && <span>照合・再修正が未完了 {count(d.pipeline.check_error)}</span>}
          </div>
        )}
      </div>
    )}
    <dl className={ui.totals}>
      {showReached && <div><dt>初回で確認待ちに到達</dt><dd>{count(reached)}</dd></div>}
      <div><dt>日次原稿（補完・却下含む現在値）</dt><dd>{count(d.drafts)}</dd></div>
      <div><dt>承認済み（掲載含む現在値）</dt><dd>{count(d.approved)}</dd></div>
      <div><dt>朝の掲載</dt><dd>{timing.publication}</dd></div>
      <div><dt>この配信分で現在公開中</dt><dd>{visibleSummary(d)}</dd></div>
    </dl>
    {d.fact_replay && <p className={ui.note}>うち補完分　原稿 {count(d.fact_replay.drafts)}　承認済み {count(d.fact_replay.approved)}　朝の掲載 {count(d.fact_replay.published)}。初回集計には含みません。</p>}
    <div key={d.day} className={ui.diagnostics}>
      <SourceOutcomes d={d}/>
      <Intake d={d}/>
      <details>
        <summary>論文・製品ニュースの選定と照合</summary>
        <Pairs rows={[
          ["選定前の素材（論文と利用可能な製品発表）",count(d.received)],
          ["除外後の選定対象",count(d.eligible)],
          ["講義との関連あり・既存原稿",count(d.related)],
        ]}/>
        <StageReport d={d}/>
      </details>
      <details>
        <summary>確認時間・修正率・推論費用</summary>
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
        <p className={ui.note}>確認時間は保存した操作の合計です。推論費用は失敗を含む配信分の推定額です。精算待ちの間は未確定です。日額上限は日本時間の予約日で集計します。</p>
      </details>
    </div>
    </>}
    {showTrend && <>
      <h2>{sharedDaily && days.length < 7 ? `開始からの配信日（${days.length}日）` : "直近の7配信日"}</h2>
      <p className={ui.note}>全期間の現在公開中　{data.visible_total.toLocaleString("ja-JP")} 件　　日次処理の正常終了率　{ratio(checks.filter(row=>row.monitor==="OK").length,checks.length)}　未記録日は集計外です。</p>
      <Trend days={days} sharedDaily={sharedDaily}/>
    </>}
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
    <CheckSummary days={data.days}/>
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
    <p className={ui.note}>同じ記事で初稿と修正後の両方を判定したものは {q.paired.count} 件です。修正が複数回あるときは最後に判定した版と比べます。</p>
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
