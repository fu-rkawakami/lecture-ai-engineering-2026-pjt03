(function preview(){
  "use strict";
  const data=JSON.parse(document.getElementById("sample").textContent);
  const main=document.getElementById("main"), dialog=document.getElementById("dialog");
  const cards=new Map(data.cards.map(c=>[c.key,c]));
  const original=cards.get(data.correction.key);
  const next=data.cards.find(c=>!data.first.includes(c.key));
  const initial=()=>({view:"home", current:original.key, answers:{}, draft:{}, withdrawn:false, tick:1, query:"", lecture:""});
  let state=initial();
  const E=x=>String(x).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const visible=()=>state.withdrawn?data.correction.visible:data.first;
  const chip=(card)=>`<span class="tag">第${card.lecture}回</span><span>${E(card.decision)}</span>`;
  const button=(name,label,cls="solid",target="")=>`<button type="button" data-do="${name}" data-key="${target}" class="${cls}">${label}</button>`;
  const num=i=>String(i).padStart(2,"0");
  const mark=(idx)=>["A","B","C"][idx];
  const label=(txt)=>`<div class="label">${txt}</div>`;
  function headline(small,title,sub){
    return `<div class="heading"><div>${label(small)}<h1>${title}</h1></div><span class="meta">${sub}</span></div>`;
  }

  function diagram(c) {
    if(c.topic!=="K04") {
      const items=c.topic==="K05"?["回答の主張","該当する段落","適用条件を確認"]:["文書を読む","下書きを作る","人が公開する"];
      return `<div class="flow">${items.map(v=>`<strong>${v}</strong>`).join("<span>→</span>")}</div>`;
    }
    const latency=c.key===next.key;
    const rows=latency?[["旧モデル",90,"複数の要求"],["新モデル",55,"単独の要求"]]:[["旧方式",76,"問い合わせ記録"],["新方式",84,"短いFAQ"]];
    const unit=latency?"ms":"%";
    return `<figure>
      <figcaption><strong>${latency?"応答時間":"検索の正答率"}</strong><span>測定条件</span></figcaption>
      ${rows.map(([k,n,context])=>`<div class="barrow"><strong>${k}</strong><div class="track"><div class="fill" style="width:${n}%"></div></div><b>${n}<small>${unit}</small></b><span>${context}</span></div>`).join("")}
      <div class="caution"><span>!</span> ${latency?"送信方法が違うため、速度差の原因は特定できません。":"異なる質問集で測った結果です。数値だけの比較には注意しましょう。"}</div>
    </figure>`;
  }
  function story(c, week=false){
    const answered=state.answers[c.key];
    return `<article class="paper">
      <div class="kicker">${chip(c)}<span class="relation">${E(c.relation)}</span></div>
      <h2>${E(c.title)}</h2>
      <div class="by">${E(c.issuer)} <span>·</span> ${c.day===2?"12月1日":"12月8日"}発表
        ${button("source",`出典 ${c.sources.length}件を見る ↗`,"link",c.key)}
      </div>
      <p class="summary">${E(c.body.summary)}</p>
      ${diagram(c)}
      <div class="idea"><h3>講義とのつながり</h3><p>${E(c.body.explanation)}</p><strong>${E(c.body.focus)}</strong></div>
      <div class="cta">
        ${c.quiz?button("quiz",answered?"回答と解説を見る　→":week?"別の事例で解く　→":"判断問題を解く　→","solid",c.key):"<span>この記事に公開中の設問はありません。</span>"}
        ${c.quiz?'<span>判断と理由を選ぶ・約1分</span>':""}
      </div>
      <div class="discussion"><b>話し合うなら</b><span>${E(c.body.discussion)}</span></div>
    </article>`;
  }
  function matches(){
    const query=state.query.trim().normalize("NFKC").toLowerCase();
    return visible().map(key=>cards.get(key)).filter(c=>
      (!state.lecture||[c.lecture,...c.related].includes(Number(state.lecture)))&&
      (c.title+" "+c.body.summary).normalize("NFKC").toLowerCase().includes(query));
  }
  function reader(){
    const found=matches();
    if(!found.length)return '<div class="paper"><h2>条件に合う記事がありません</h2><p>語句や講義回を変えてみてください。</p></div>';
    if(!found.some(c=>c.key===state.current))state.current=found[0].key;
    return story(cards.get(state.current));
  }
  function list(){
    const found=matches();
    return found.length?found.map(c=>`
      <button class="entry" data-do="article" data-key="${c.key}" aria-pressed="${c.key===state.current}">
        <span class="small"><b>${num(data.first.indexOf(c.key)+1)}</b> 第${c.lecture}回<span>・</span>${E(c.relation)}</span>
        <strong>${E(c.title)}</strong>
        <span class="issuer">${E(c.issuer)}${c.quiz?`<i>${state.answers[c.key]?"回答済み":"問題あり"}</i>`:""}</span>
      </button>`).join(""):`<div class="empty">該当する記事がありません。${button("clear","条件を解除する","link")}</div>`;
  }
  function home(){
    const editions=visible();
    if(!editions.includes(state.current)) state.current=editions[0];
    const numbers=new Set(editions.flatMap(k=>[cards.get(k).lecture,...cards.get(k).related]));
    return `${headline("2026年12月2日（水）　07:00 配信","今日の記事",`<span class="count">第1日　/　${editions.length}件掲載</span>${button("jump","記事一覧へ ↓","link jump")}`)}
      ${state.withdrawn?`<p class="notice">訂正のため、検索の正答率の記事と付属の設問を取り下げました。</p>`:""}
      <div class="columns"><div id="reader">${reader()}</div><aside>
        <div class="sidetitle"><h3>この日の記事</h3><span>${num(editions.length)}</span></div>
        <div class="filters"><input type="search" id="search" aria-label="見出しと要約の検索" placeholder="記事を検索" value="${E(state.query)}">
        <select id="lecture" aria-label="講義回で絞り込む"><option value="">全講義</option>${[...numbers].sort((a,b)=>a-b).map(n=>`<option value="${n}" ${state.lecture==n?"selected":""}>第${n}回</option>`).join("")}</select></div>
        <div id="entries">${list()}</div>
        <div class="hint"><div class="small">復習のしくみ</div><strong>別のニュースで、もう一度。</strong>
        <p>判断か理由で迷った論点は、7日後に別の事例で練習できます。</p>${button("week","復習の予定を見る →","link")}</div>
      </aside></div>`;
  }

  function quiz(){
    const c=cards.get(state.current),q=c.quiz, answered=state.answers[c.key], response=answered?c.matrix[answered]:null;
    const selection=answered||state.draft[c.key]||"--";
    const field=(name,legend,arr,i)=>`<fieldset><legend><b>0${i+1}</b>${legend}</legend>${arr.map((v,n)=>{
      const current=selection[i]===String(n);
      const badge=answered?(q.answer[i]===n?"正解":current?"選択":""):"";
      return `<label class="option ${badge?"graded":""} ${badge==="正解"?"right":""}"><input type="radio" name="${name}" value="${n}" ${current?"checked":""} ${answered?"disabled":""}><span class="letter">${mark(n)}</span><span>${E(v)}</span>${badge?`<b>${badge}</b>`:""}</label>`;
    }).join("")}</fieldset>`;
    const grade=(pass,group)=>`<span class="${pass?"good":"wrong"}">${group}　${pass?"正解":"要確認"}</span>`;
    return `<div class="narrow">${button(c===original?"home":"week","← 記事に戻る","link back")}
      <div class="paper"><div class="kicker">${chip(c)}</div>
      <h2>${E(q.situation)}</h2>
      <form id="exercise">
       <div class="questions">${field("choice","判断を選ぶ",q.choices,0)}${field("reason","理由を選ぶ",q.reasons,1)}</div>
       ${!answered?`<div class="cta"><button type="submit" class="solid">答え合わせをする　→</button><span role="alert" id="validation">どちらも選んでから採点します。</span></div>`:""}
      </form>
      ${!answered?"":`<section id="result" tabindex="-1"><div class="badges">${grade(response.choice,"判断")}${grade(response.reason,"理由")}</div>
        <h3>正解は判断 ${mark(q.answer[0])} ・ 理由 ${mark(q.answer[1])}</h3><p>${E(q.rationale)}</p>
        <details><summary>ほかの選択肢が有効になる条件</summary>${q.conditions.map((text,i)=>`<p><b>${mark(i)}</b>　${E(text)}</p>`).join("")}</details>
        <div class="cta">${c===original?button("week","7日後の結果を見る　→"):button("home","今日の記事へ戻る　→")} ${button("again","もう一度解く","link",c.key)}</div>
        ${c===next?`<p>${response.after==="CLEARED"?"比較条件をそろえる練習は今回で完了です。":"次の確認は12月16日です。今はほかの事例がないため推薦は保留です。"}</p>`:""}</section>`}
      </div></div>`;
  }
  function week(){
    const answer=state.answers[original.key];
    const title=headline("架空プロフィール　/　復習の動作確認","7日後の復習","12月2日 08:30 に回答した想定");
    if(!answer||state.withdrawn){
      return `<div class="narrow">${title}<div class="paper quiet"><h2>${state.withdrawn?"元の設問が取り下げられました":"まずは今日の判断問題を試しましょう"}</h2><p>${state.withdrawn?"取り下げられた設問の回答は、復習予定から外れます。":"判断か理由のどちらかが違うと、同じ論点の別事例が7日後の同じ時刻から表示されます。"}</p>
        ${state.withdrawn?button("reset","はじめから試す"):button("quiz","判断問題を解く　→","solid",original.key)}</div></div>`;
    }
    if(state.answers[next.key]){
      const done=next.matrix[state.answers[next.key]].after==="CLEARED";
      return `<div class="narrow">${title}<div class="paper quiet"><h2>${done?"別の事例でも判断できました":"次の確認日は12月16日です"}</h2><p>${done?"判断と理由が両方正解だったので、この論点の復習は完了です。":"同じ論点の別の事例が掲載されるまで、新たな推薦は保留になります。"}</p>
        ${button("quiz","2回目の解説を見る　→","solid",next.key)} ${button("again","最初から練習する","link",original.key)}</div></div>`;
    }
    const row=original.matrix[answer],status=state.tick?row.after:row.before;
    const correct=status==="CLEARED", ready=status==="READY";
    const show=ready||correct&&state.tick;
    const second=cards.get(row.target)||next;
    return `<div class="narrow">${title}<div class="paper timeline">
        <div class="toggle">${button("before","直前　08:29:59",state.tick?"":"active")}${button("after","7日後　08:30:00",state.tick?"active":"")}</div>
        <div class="label">12月9日（水）　/　模擬時計</div>
        <h2>${correct?"両方正解。復習の予定はありません":ready?"同じ論点を、違う事例で":"次の確認まであと1秒"}</h2>
        <p>${correct?"次のニュースでも、自分で練習を続けられます。":ready?"前回は質問集、今回は同時処理数。比較したい要因を一つに絞れるか、もう一度判断してみましょう。":"まだ推薦は表示されません。上の時計で7日後の同じ時刻に進めてみましょう。"}</p>
        ${button("quiz","初回の回答を確認する","link",original.key)}
        </div>
        ${show?`${label(correct?"追加の練習（任意）":"今回の推薦　/　同じK04・別の出来事")}${story(second,true)}`:""}</div>`;
  }
  function log(){
    const approved=data.log.filter(t=>t.status==="READY").length;
    const stats=[[data.received,"架空RSSの項目"],[data.log.length,"統合後の出来事"],[approved,"検査を通過"],[visible().length,"模擬掲載中"]];
    const status={READY:"確認・承認",HELD:"保留",EXCLUDED:"対象外"};
    return `<div class="narrow">${headline("12月1日 18:00 収集　/　12月2日 07:00 配信","選定の記録","架空データ・固定したモデル応答")}
      <div class="stats">${stats.map(([v,t])=>`<div><b>${num(v)}</b><span>${t}</span></div>`).join("")}</div>
      <p class="sub">モデルの応答と運営の確認は模擬入力です。統合、出力の検査、掲載順位の決定には実装した処理を使っています。</p>
      <div class="paper log">${[...data.log].sort((a,b)=>["READY","HELD","EXCLUDED"].indexOf(a.status)-["READY","HELD","EXCLUDED"].indexOf(b.status)).map(t=>{
        const withdrawn=state.withdrawn&&t.title===original.title;
        return `<div class="item"><span class="tag ${t.status}">${withdrawn?"取り下げ":status[t.status]}</span>
          <div><strong>${E(t.title)}</strong><p>${t.reason==="NUMBER_MISMATCH"?"原文の20件が下書きで200件に変わったため、数値の検査で止めました。":E(t.why)}</p>
          <span class="meta">${t.urls>1?`同一発表の${t.urls}件を統合　`:""}関連の強さ　${E(t.strength)}　/　模擬応答 ${t.stages.length}回</span></div></div>`;
      }).join("")}</div>
      <div class="paper quiet"><h3>取り下げの動作確認</h3>
        <p>${state.withdrawn?"記事と設問を非表示にしました。元の誤答に基づく復習も止まります。":"検索の正答率の記事に誤りが見つかった想定で、記事、判断問題、復習が一緒に停止する様子を試せます。"}</p>
        ${state.withdrawn?button("home","掲載中の記事を見る →"):button("withdraw","この記事を取り下げてみる","outline")}</div></div>`;
  }

  function showSource(c){
    dialog.innerHTML=`<div class="dialogTop"><h2 id="source-title">架空の出典</h2>${button("close","閉じる ×","link")}</div>
      ${c.sources.map((s,i)=>`<section><span class="small">${i?"関連する報道":"発表元"}</span><h3>${E(s.title)}</h3><p>${s.facts.map(E).join(" ")}</p><code>${E(s.url)}</code></section>`).join("")}
      <p class="meta">自作の例です。外部サイトへは接続しません。</p>`;
    dialog.showModal();
  }
  function render(){
    const page=state.view==="quiz"?(state.current===original.key?"home":"week"):state.view;
    document.querySelectorAll("nav button").forEach(b=>b.setAttribute("aria-current",b.dataset.do===page?"page":"false"));
    main.innerHTML=({home,week,quiz,log})[state.view]();
    main.focus({preventScroll:true});window.scrollTo(0,0);
  }
  document.addEventListener("click",ev=>{
    const b=ev.target.closest("button[data-do]");
    if(!b)return;
    const {do:act,key}=b.dataset;
    if(act==="close"){dialog.close();return;}
    if(act==="jump"){document.getElementById("search").focus({preventScroll:true});document.querySelector("aside").scrollIntoView();return;}
    if(act==="source"){showSource(cards.get(key));return;}
    if(act==="reset"){state=initial();}
    if(act==="clear"){state.query="";state.lecture="";}
    if(act==="article"){state.current=key;}
    if(act==="before"||act==="after")state.tick=Number(act==="after");
    if(act==="quiz"){state.view="quiz";state.current=key;state.query="";state.lecture="";}
    if(act==="again"){
      state.current=key;state.view="quiz";delete state.answers[key];delete state.draft[key];
      if(key===original.key){state.answers={};state.draft={};state.tick=1;}
    }
    if(act==="withdraw"){state.withdrawn=true;state.current=visible()[0];state.answers={};state.draft={};state.query="";state.lecture="";}
    if(["home","log","week"].includes(act)){state.view=act;if(act==="home"&&state.current===next.key)state.current=visible()[0];}
    render();
  });
  document.addEventListener("input",ev=>{
    const t=ev.target;
    if(t.id==="search"||t.id==="lecture"){
      state[t.id==="search"?"query":"lecture"]=t.value;
      document.getElementById("reader").innerHTML=reader();
      document.getElementById("entries").innerHTML=list();
    }
    if(t.type==="radio"){
      const pair=(state.draft[state.current]||"--").split("");
      pair[t.name==="choice"?0:1]=t.value;state.draft[state.current]=pair.join("");
    }
  });
  document.addEventListener("submit",ev=>{
    ev.preventDefault();
    const c=cards.get(state.current),choice=state.draft[c.key];
    if(!choice||!c.matrix[choice]){document.getElementById("validation").textContent="判断と理由の両方を選んでください。";return;}
    state.answers[c.key]=choice;state.tick=1;render();
    document.getElementById("result").focus();
  });
  render();
})();
