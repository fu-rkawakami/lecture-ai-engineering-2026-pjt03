(()=>{
"use strict";
const $=sel=>document.querySelector(sel);
const nonce=document.currentScript.nonce;
const {state,defaults,demo}=JSON.parse($("#sourceData").textContent);
const drawer=$("#drawer");
const E=v=>String(v??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt=n=>String(n).padStart(2,"0");
const today=()=>new Date(state.now+9*3600000).toISOString().slice(0,10);
const date=n=>n?new Date(n+9*3600000).toISOString().slice(0,16).replace("T"," "):"未実施";
const label={ACTIVE:"有効",PAUSED:"停止中",UNTESTED:"未テスト",REVIEW:"許可待ち",EXPIRED:"期限切れ",BLOCKED:"要再確認",RETIRED:"変更前"};
const errors={
  URL:"認証情報を含まない公開HTTPSのURLを確認してください。パラメーターは公開フィード用のものに限ります。",
  NAME:"表示名は1〜70文字で入力してください。",DATE:"日付を確認してください。",
  CONFIG:"入力を確認してください。取得時刻は0〜23の整数で、最低間隔を守る必要があります。",
  DUPLICATE:"このURLはすでに登録されています。既存の情報源を確認してください。",
  CONFLICT:"別の操作で設定が変わりました。ページを再読み込みして最新の状態を確認してください。",
  EXPIRED:"許可の期限が切れています。利用条件を再確認してください。",
  REVIEW:"根拠URL・確認日・取得とメタデータ保存の許可を確認してください。",
  BLOCKED:"自動取得は停止しています。利用条件を再確認してください。",
  TEST_REQUIRED:"利用条件を確認し、接続テストを完了してください。",
  INVALID_FEED:"RSS 2.0形式と公開日・記事URLを確認してください。",
  FETCH_REFUSED:"提供元が取得を拒否しました。利用条件の再確認が必要です。",
  FETCH_CONFIG_ERROR:"接続先と証明書を確認してください。転送先への接続は行いません。",
  RETRY_AFTER_REVIEW:"長い待機時間が指定されました。提供元の指示を確認してください。",
  WAIT:"次回取得可能時刻まで待ってください。",BUSY:"取得中です。完了後に再読み込みしてください。",
  NON_PUBLIC:"公開の接続先を確認できませんでした。", OUTCOME_UNKNOWN:"通信が中断しました。次の取得時刻を確認してください。",
  TEMPORARY_FAILURE:"一時的な通信エラーです。間隔を空けて試してください。",
  DEMO:"この画面では架空RSSだけを使えます。実際の設定は make sources で開きます。",
  DENIED:"管理画面を再読み込みしてください。"
};
const message=k=>errors[k]||"処理を完了できませんでした。設定と起動状態を確認してください。";
const action=(op,text,id="",style="")=>`<button type="button" data-op="${op}" data-id="${E(id)}" class="${style}">${text}</button>`;
const badge=st=>`<span class="badge ${st==="ACTIVE"?"":st==="PAUSED"||st==="RETIRED"?"paused":"pending"}">${E(label[st])}</span>`;
const rowFor=id=>state.entries.find(r=>r.id===id);
const metric=id=>demo?.metrics[id]||state.metrics?.[id];
const schedule=f=>f.hours_jst.map(h=>fmt(h)+":00").join(" · ");
const icon='<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="5" cy="19" r="2" fill="currentColor"/><path d="M4 11a9 9 0 0 1 9 9M4 4a16 16 0 0 1 16 16" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"/></svg>';
let working=false;
function summary(){
  const rows=state.entries.filter(r=>r.status!=="RETIRED");
  const count=key=>rows.filter(r=>r.status===key).length;
  const cols=demo?[["RSS受信",demo.received],["統合後の候補",demo.events],["講義に関連",demo.related],["掲載",demo.published]]:
    [["登録中",rows.length],["有効",count("ACTIVE")],["要確認",rows.length-count("ACTIVE")-count("PAUSED")],["停止中",count("PAUSED")]];
  $("#overview").innerHTML=cols.map(([name,n])=>`<div class="kpi"><span>${name}</span><strong>${n}<small>件</small></strong></div>`).join("");
  $("#caption").textContent=demo?demo.day+" 配信分　/　集計例":state.metrics_at?`ローカル設定　/　${date(state.metrics_at)} 集計`:"ローカル設定　/　RSS 2.0";
  $("#mode").innerHTML=demo?'<span class="demo">架空データ</span><a href="index.html">記事に戻る</a>':'<span class="badge">この端末のみ</span>';
  $("#storage").textContent=demo?"操作はデモ内のみ。再読み込みで元に戻ります。":"外部への接続は、許可を記録した情報源でのテスト時に行います。";
  list();
}
function bar(title,num,den,style=""){
  const pct=den?Math.round(1000*num/den)/10:0;
  return `<div class="measure ${style}"><span class="labelMobile">${title}</span>${den?`${pct}%<small>${num} / ${den}件</small><div class="track"><div class="fill" style="width:${pct}%"></div></div>`:'<small>未集計</small>'}</div>`;
}
function controls(r){
  const active=r.status==="ACTIVE";
  return `${action("detail","詳細",r.id)}${r.status==="RETIRED"?"":active||r.passed?action(active?"pause":"enable",active?"一時停止":"再開",r.id,"outline"):action("edit","編集",r.id,"outline")}`;
}
function list(){
  const filter=$("#filter").value,q=$("#query").value.trim().normalize("NFKC").toLowerCase();
  const visible=state.entries.filter(r=>(!filter||r.status===filter||filter==="REVIEW"&&["UNTESTED","EXPIRED","BLOCKED"].includes(r.status))&&
    (r.fields.name+" "+r.fields.feed_url).normalize("NFKC").toLowerCase().includes(q));
  $("#count").textContent=visible.length+"件";
  if(!visible.length){
    $("#list").innerHTML=state.entries.length?`<div class="empty">一致する情報源はありません。 ${action("clear","条件を解除")}</div>`:
    `<div class="empty"><h3>最初の情報源を登録しましょう</h3><p>RSSのURLと取得時刻を保存します。利用条件を確認した後に、接続テストと有効化を順番に行えます。</p>${action("new","情報源を追加","","outline")}</div>`;
    return;
  }
  $("#list").innerHTML=`<div class="grid legend"><div>情報源</div><div>取得時刻（日本）</div><div><i class="dot"></i>講義関連率</div><div><i class="dot blue"></i>掲載率</div><div>状態</div><div style="text-align:right">操作</div></div>`+visible.map(r=>{
    const f=r.fields,m=metric(r.id);
    return `<div class="grid entry" data-row="${E(r.id)}">
      <div class="source">${icon}<div>${action("detail",E(f.name),r.id)}<span class="host">${E(new URL(f.feed_url).hostname)}</span></div></div>
      <div class="schedule">${E(schedule(f))} <small>（1日${f.hours_jst.length}回）</small></div>
      ${bar("講義関連率",m?.related,m?.judged)}${bar("掲載率",m?.adopted,m?.candidates,"blue")}
      <div class="status">${badge(r.status)}</div><div class="row-actions">${controls(r)}</div></div>`;
  }).join("");
}
function openPanel(title,body,buttons,edit=false){
  drawer.innerHTML=`<div class="drawerhead"><h2 id="title">${E(title)}</h2><button aria-label="閉じる" type="button" data-op="close">×</button></div>
    ${edit?'<form id="editor">':""}<div class="drawerbody">${body}<div role="alert" class="warning" id="alert"></div></div>
    <div class="actions">${buttons}</div>${edit?"</form>":""}`;
  if(!drawer.open)drawer.showModal();
  drawer.scrollTop=0;
}
function line(a,b){return `<div class="line"><span>${E(a)}</span><b>${E(b)}</b></div>`}
function detail(r,preview=null,notice=""){
  const f=r.fields,m=metric(r.id), retired=r.status==="RETIRED";
  const yes=b=>b?"許可":"未許可";
  const testable=["UNTESTED","ACTIVE","PAUSED"].includes(r.status);
  const available=r.wait<=(demo?state.now:Date.now());
  const info=preview?`<div class="note" id="sample">テスト成功　${preview.received}件受信${preview.hidden?`<p>観測・評価用の期間などに当たる${preview.hidden}件の見出しは非表示です。</p>`:""}
    ${preview.held?`<p>保留 ${preview.held}件</p>`:""}${preview.articles.map(a=>`<div class="proof"><b>${E(a.title)}</b><br><small>${date(a.at)}</small></div>`).join("")}
    <small>表示は最大3件。記事は保存しません。</small></div>`:"";
  const note=notice||({REVIEW:"利用条件を記録すると接続テストを行えます。",UNTESTED:"接続テストが成功したら有効にできます。",PAUSED:"テスト済みです。有効にすると次の収集対象になります。",EXPIRED:errors.EXPIRED,BLOCKED:errors.BLOCKED,RETIRED:"URL変更前の履歴です。収集対象に含めません。"})[r.status];
  openPanel(f.name,`${badge(r.status)}<p class="muted">${E(f.feed_url)}</p>
    ${note?`<div class="note">${E(note)}</div>`:""}${info}
    ${r.reason&&r.reason!=="OK"?`<div class="warning">${message(r.reason)}</div>`:""}
    <h3>取得の設定</h3>${line("取得時刻",schedule(f)+" JST")}${line("最低間隔",f.min_interval_s+"秒")}
    ${line("接続テスト",date(r.checked))}${line("最終受信",date(r.last))}${!available?line("次回取得可能",date(r.wait)):""}
    <h3>利用条件</h3>${line("根拠URL",f.terms||"未登録")}${line("確認日",f.reviewed_on||"未確認")}${line("許可期限",f.expires_on||"未指定")}
    ${line("RSS取得",yes(f.allow_fetch))}${line("メタデータ保存",yes(f.allow_metadata))}${line("モデル入力",yes(f.allow_model_input))}${line("説明文・本文のハッシュ",yes(f.allow_description_hash)+" ・ "+yes(f.allow_body_hash))}
    <h3>この情報源の実績</h3>${m?line("講義との関連",m.related+" / "+m.judged+"件")+line("掲載記事の出典",m.adopted+" / "+m.candidates+"件")+line("判定前",m.candidates-m.judged+"件")+line("原稿等の保留",m.held+"件"):'<p class="muted">未集計です。未判定は関連率の分母に含めません。</p>'}
    ${testable&&!demo?'<div class="note">接続テストを押すと登録先へ1回アクセスします。モデルへの送信や本文保存は行いません。</div>':""}`,
    retired?action("close","閉じる"):
    action("edit","編集",r.id)+(testable?action("test","接続テスト",r.id,"outline"):"")+
    (r.passed?action(r.status==="ACTIVE"?"pause":"enable",r.status==="ACTIVE"?"一時停止":"有効化",r.id,"solid"):""));
}
function editor(r=null,preset=null){
  const f={...(preset||r?.fields||defaults)};
  if(r?.status==="BLOCKED"){
    f.reviewed_on="";
    for(const k of Object.keys(f).filter(k=>k.startsWith("allow_")))f[k]=false;
  }
  const field=(name,title,type="text",params="")=>`<label>${title}<input type="${type}" name="${name}" value="${E(f[name])}" ${params}></label>`;
  const check=(name,title)=>`<label><input name="${name}" type="checkbox" ${f[name]?"checked":""}>${title}</label>`;
  const title=r?"情報源の編集":"情報源を追加";
  openPanel(title,`${demo?`<div class="note">デモの変更は保存されません。${!r?action("preset","架空RSSの例を入力"):""}</div>`:'<p class="muted">保存だけでは外部に接続しません。公開RSS専用です。認証情報を含むURLは使えません。</p>'}
    ${field("name","表示名","text",'required maxlength="70" placeholder="例　研究室ニュース"')}
    ${field("feed_url","RSSのURL","url",'required placeholder="https://…"')}
    ${r?'<small>URLの変更時は変更前の記録を残し、新しい情報源として許可を確認し直します。</small>':""}
    <div class="pair">${field("hours_jst","取得時刻（日本時間・時）","text",'required placeholder="例　0,6,12,18"')}
    ${field("min_interval_s","最低取得間隔（秒）","number",'required min="1" max="86400"')}</div>
    <p class="muted">0〜23時の整数をカンマ区切りで指定します。</p>
    <details ${f.feed_kind==="daily"?"open":""}><summary>配信形式と発行日</summary>
    <label>RSS 2.0の更新形式<select name="feed_kind"><option value="rolling">新着を順に追加</option><option value="daily" ${f.feed_kind==="daily"?"selected":""}>号ごとに入れ替え</option></select></label>
    <label>発行曜日（月曜0〜日曜6）<input name="issue_weekdays" value="${E(f.issue_weekdays)}"></label>
    <small>号ごとの場合のみ、米国東部の発行日を設定します。休配が未確認なら全曜日を残してください。</small></details>
    <h3>利用条件の確認</h3><p class="muted">確認できた範囲だけ選択します。未確認のまま下書きも保存できます。</p>
    ${field("terms","利用規約などの根拠URL","url",'placeholder="https://…"')}
    <div class="pair">${field("reviewed_on","確認日","date",'max="'+today()+'"')}${field("expires_on","許可期限（任意）","date")}</div>
    ${check("allow_fetch","RSSの取得") }${check("allow_metadata","見出し・URLなどの保存")}
    ${check("allow_model_input","モデル入力（許可の記録のみ）")}
    <details><summary>照合用ハッシュの保存</summary>${check("allow_description_hash","説明文のハッシュ")}${check("allow_body_hash","本文のハッシュ")}</details>
    <p class="muted">説明文・本文自体の保存は無効です。取得条件の変更後は接続テストが必要です。</p>`,
    action("close","キャンセル")+'<button type="button" id="saveSource" class="solid">保存して確認</button>',true);
  const editorForm=$("#editor");
  editorForm.onsubmit=e=>e.preventDefault();
  $("#saveSource").onclick=()=>{
    if(!editorForm.reportValidity())return;
    const form=new FormData(editorForm);
    const d={...f};
    for(const name of ["name","feed_url","terms","reviewed_on","expires_on","feed_kind"])d[name]=form.get(name).trim();
    for(const name of Object.keys(defaults).filter(k=>k.startsWith("allow_")))d[name]=form.has(name);
    d.min_interval_s=Number(form.get("min_interval_s"));
    for(const name of ["hours_jst","issue_weekdays"]){
      const values=form.get(name).normalize("NFKC").split(/[,、]/).map(v=>v.trim());
      if(!values.every(v=>/^\d{1,2}$/.test(v)))return warn("CONFIG");
      d[name]=values.map(Number).sort((a,b)=>a-b);
    }
    if(d.feed_kind==="rolling")d.issue_weekdays=[...defaults.issue_weekdays];
    command("save",r?.id||"",d);
  };
}

function simulate(op,id,f){
  let r=rowFor(id);
  if(op==="save"){
    const url=new URL(f.feed_url);
    if(url.protocol!=="https:"||!url.hostname.endsWith(".invalid")||url.username||url.password||url.hash)throw Error("DEMO");
    if(!f.name||f.hours_jst.some((h,i,v)=>h>23||h===v[i-1]||((v[i+1]??v[0]+24)-h)*3600<f.min_interval_s)||f.issue_weekdays.some((d,i,v)=>d>6||d===v[i-1]))throw Error("CONFIG");
    if(f.terms&&!/^https:\/\/[^/]+\.invalid\//.test(f.terms))throw Error("DEMO");
    f.feed_url=url.href;
    if(state.entries.some(i=>i.id!==id&&i.fields.feed_url===f.feed_url))throw Error("DUPLICATE");
    if(r&&f.feed_url!==r.fields.feed_url){
      r.status="RETIRED";r.passed=false;r=null;
      f.terms=f.reviewed_on=f.expires_on="";
      for(const k of Object.keys(f))if(k.startsWith("allow_"))f[k]=false;
    }
    if(!r){r={id:"new_"+state.entries.length,wait:0};state.entries.push(r);}
    const same=r.fields&&Object.keys(f).every(k=>k==="name"||JSON.stringify(f[k])===JSON.stringify(r.fields[k]));
    r.fields=f;
    if(!same){
      r.status=f.expires_on&&f.expires_on<today()?"EXPIRED":
        f.allow_fetch&&f.allow_metadata&&f.terms&&f.reviewed_on?"UNTESTED":"REVIEW";
      r.passed=false;r.checked=null;r.reason=null;
    }
  }else if(op==="test"){
    const preview=demo.previews[r.fields.feed_url];
    if(!preview)throw Error("DEMO");
    r.checked=state.now;r.reason="OK";r.passed=true;
    if(r.status!=="ACTIVE")r.status="PAUSED";
    return {id,preview};
  }else if(op==="pause")r.status="PAUSED";
  else if(op==="enable"&&r.passed)r.status="ACTIVE";
  return {id:r.id};
}
function warn(reason){
  const t=drawer.open?$("#alert"):$("#message");
  t.hidden=false;t.textContent=message(reason);t.scrollIntoView({block:"center"});
}
async function command(op,id,fields={}){
  if(working)return;
  const opened=drawer.open;
  working=true;
  const buttons=[...document.querySelectorAll("button")];
  buttons.forEach(b=>b.disabled=true);
  $("#message").hidden=true;
  if(opened)$("#alert").textContent=op==="test"?"RSSを確認しています…":"";
  try{
    let result;
    if(demo)result=simulate(op,id,fields);
    else {
      const response=await fetch("/sources",{method:"POST",headers:{"Content-Type":"application/json","X-PJT03-Session":nonce},body:JSON.stringify({op,id,revision:state.revision,fields})});
      const payload=await response.json();
      if(!response.ok)throw Error(payload.error);
      Object.assign(state,payload.state);
      result=payload.result;
    }
    const r=rowFor(result.id);
    if(op==="save"){$("#filter").value="";$("#query").value="";}
    summary();
    const notice={pause:"一時停止しました。",enable:demo?"有効にしました。":"有効にしました。次の取得枠から対象です。定期実行は別途設定が必要です。"}[op];
    if(opened)detail(r,result.preview,notice);
    else if(notice){$("#message").hidden=false;$("#message").textContent=r.fields.name+" を"+notice;}
  }catch(e){warn(e.message);}
  finally{working=false;buttons.forEach(b=>b.disabled=false);}
}
document.addEventListener("click",e=>{
  if (demo && parent !== window && e.target.closest('a[href="index.html"]')) {
    e.preventDefault();
    parent.postMessage("index", "*");
    return;
  }
  const b=e.target.closest("[data-op]");
  if(!b||working)return;
  const {op,id}=b.dataset;
  if(op==="new")editor();
  else if(op==="preset")editor(null,demo.extra);
  else if(op==="edit")editor(rowFor(id));
  else if(op==="detail")detail(rowFor(id));
  else if(op==="close")drawer.close();
  else if(op==="clear"){$("#query").value="";$("#filter").value="";list();}
  else if(["pause","enable","test"].includes(op))command(op,id);
});
drawer.addEventListener("cancel",ev=>{if(working)ev.preventDefault();});
$("#query").oninput=list;$("#filter").onchange=list;
summary();
})();
