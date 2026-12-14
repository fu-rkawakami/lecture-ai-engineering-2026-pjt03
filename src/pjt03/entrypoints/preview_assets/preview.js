(function preview(){
  "use strict";
  const data=JSON.parse(document.getElementById("sample").textContent);
  const main=document.getElementById("main"), dialog=document.getElementById("dialog");
  const cards=new Map(data.cards.map(c=>[c.key,c]));
  const original=cards.get(data.correction.key);
  const next=data.cards.find(c=>!data.first.includes(c.key));
  const initial=()=>({view:"home", current:original.key, answers:{}, draft:{}, review:null, withdrawn:false, tick:1, query:"", lecture:""});
  let state=initial();
  const E=x=>String(x).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const visible=()=>state.withdrawn?data.correction.visible:data.first;
  const chip=c=>`<span class="tag">第${c.lecture}回</span><span>${c.quiz&&!state.answers[c.key]?"判断問題あり":E(c.decision)}</span>`;
  const button=(name,label,cls="solid",target="")=>`<button type="button" data-do="${name}" data-key="${target}" class="${cls}">${label}</button>`;
  const num=i=>String(i).padStart(2,"0");
  const mark=(idx)=>["A","B","C"][idx];
  const label=(txt)=>`<div class="label">${txt}</div>`;
  function headline(small,title,sub){
    return `<div class="heading"><div>${label(small)}<h1>${title}</h1></div><span class="meta">${sub}</span></div>`;
  }

  function diagram(c) {
    const fig=c.figure;
    if(!fig)return "";
    return `<figure>
      <figcaption><strong>${E(fig.caption)}</strong><span>手作業の図解</span></figcaption>
      ${fig.rows.map(([k,n,context,width])=>`<div class="barrow"><strong>${E(k)}</strong><div class="track"><div class="fill" style="width:${width}%"></div></div><b>${E(n)}<small>${E(fig.unit)}</small></b><span>${E(context)}</span></div>`).join("")}
    </figure>`;
  }
  function lesson(c){
    return `<div class="idea"><h3>講義とのつながり</h3><p>${E(c.reason)}</p><p>${E(c.body.explanation)}</p><strong>${E(c.body.focus)}</strong></div>`;
  }
  function story(c, week=false){
    const answered=state.answers[c.key], reveal=!c.quiz||answered;
    return `<article class="paper">
      <div class="kicker">${chip(c)}<span class="relation">${E(c.relation)}</span></div>
      <h2>${E(c.title)}</h2>
      <div class="by">${E(c.issuer)} <span>·</span> ${E(c.announced)}発表
        ${button("source",`出典 ${c.sources.length}件を見る ↗`,"link",c.key)}
      </div>
      <p class="summary">${E(c.body.summary)}</p>
      ${diagram(c)}
      ${reveal?lesson(c):""}
      <div class="cta">
        ${c.quiz?button("quiz",answered?"回答と解説を見る　→":week?"別の事例で解く　→":"判断問題を解く　→","solid",c.key):"<span>この記事に公開中の設問はありません。</span>"}
        ${c.quiz&&!answered?'<span>約1分 ・ 回答後に講義の解説を表示</span>':""}
      </div>
      ${reveal?`<div class="discussion"><b>話し合うなら</b><span>${E(c.body.discussion)}</span></div>`:""}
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
    return `${headline(E(data.clock.edition)+" 配信","今日の記事",`<span class="count">第1日　/　${editions.length}件掲載</span>${button("jump","記事一覧へ ↓","link jump")}`)}
      ${state.withdrawn?`<p class="notice">訂正のため、「${E(original.title)}」と付属の設問を取り下げました。</p>`:""}
      <div class="columns"><div id="reader">${reader()}</div><aside>
        <div class="sidetitle"><h3>この日の記事</h3><span>${num(editions.length)}</span></div>
        <div class="filters"><input type="search" id="search" aria-label="見出しと要約の検索" placeholder="記事を検索" value="${E(state.query)}">
        <select id="lecture" aria-label="講義回で絞り込む"><option value="">全講義</option>${[...numbers].sort((a,b)=>a-b).map(n=>`<option value="${n}" ${state.lecture==n?"selected":""}>第${n}回</option>`).join("")}</select></div>
        <div id="entries">${list()}</div>
        <div class="hint"><div class="small">復習のしくみ</div><strong>別のニュースで、もう一度。</strong>
        <p>架空プロフィールで誤答したとき、7日後に別の事例があれば復習できます。</p>${button("week","復習の予定を見る →","link")}</div>
        <div class="hint editorlink"><div class="small">運営の体験</div><strong>掲載前に、出典と照合する</strong>
        <p>同じ発表の統合や、数値の誤りで記事を保留した例も確認できます。</p>${button("log","選定と承認を試す →","link")}</div>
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
       ${!answered?`<div class="cta"><button type="button" id="grade" class="solid">答え合わせをする　→</button><span role="alert" id="validation">どちらも選んでから採点します。</span></div>`:""}
      </form>
      ${!answered?"":`<section id="result" tabindex="-1"><div class="badges">${grade(response.choice,"判断")}${grade(response.reason,"理由")}</div>
        <h3>正解は判断 ${mark(q.answer[0])} ・ 理由 ${mark(q.answer[1])}</h3><p>${E(q.rationale)}</p>
        ${lesson(c)}
        <details><summary>各選択肢が有効になる条件</summary>${q.conditions.map((text,i)=>`<p><b>${mark(i)}</b>　${E(text)}</p>`).join("")}</details>
        <div class="cta">${c===original?button("week","7日後の結果を見る　→"):button("home","今日の記事へ戻る　→")} ${button("again","もう一度解く","link",c.key)}</div>
        ${c===next?`<p>${response.after==="CLEARED"?"この論点の練習は今回で完了です。":`次の確認は${E(data.clock.again)}です。今はほかの事例がないため推薦は保留です。`}</p>`:""}</section>`}
      </div></div>`;
  }
  function week(){
    const answer=state.answers[original.key];
    const title=headline("架空プロフィール　/　復習の動作確認","7日後の復習",E(data.clock.start)+" に回答した想定");
    if(!answer||state.withdrawn){
      return `<div class="narrow">${title}<div class="paper quiet"><h2>${state.withdrawn?"元の設問が取り下げられました":"まずは今日の判断問題を試しましょう"}</h2><p>${state.withdrawn?"取り下げられた設問の回答は、復習予定から外れます。":"判断か理由のどちらかが違うと、同じ論点の別事例が7日後の同じ時刻から表示されます。"}</p>
        ${state.withdrawn?button("reset","はじめから試す"):button("quiz","判断問題を解く　→","solid",original.key)}</div></div>`;
    }
    if(state.answers[next.key]){
      const done=next.matrix[state.answers[next.key]].after==="CLEARED";
      return `<div class="narrow">${title}<div class="paper quiet"><h2>${done?"別の事例でも判断できました":`次の確認日は${E(data.clock.again)}です`}</h2><p>${done?"判断と理由が両方正解だったので、この論点の復習は完了です。":"同じ論点の別の事例が掲載されるまで、新たな推薦は保留になります。"}</p>
        ${button("quiz","2回目の解説を見る　→","solid",next.key)} ${button("again","最初から練習する","link",original.key)}</div></div>`;
    }
    const row=original.matrix[answer],status=state.tick?row.after:row.before;
    const correct=status==="CLEARED", ready=status==="READY";
    const show=ready||correct&&state.tick;
    const second=cards.get(row.target)||next;
    return `<div class="narrow">${title}<div class="paper timeline">
        <div class="toggle">${button("before","直前　"+E(data.clock.before),state.tick?"":"active")}${button("after","7日後　"+E(data.clock.due),state.tick?"active":"")}</div>
        <div class="label">${E(data.clock.week)}　/　模擬時計</div>
        <h2>${correct?"両方正解。復習の予定はありません":ready?"同じ論点を、違う事例で":"次の確認まであと1秒"}</h2>
        <p>${correct?"次のニュースでも、自分で練習を続けられます。":ready?"新しい記事を読み、今回の状況に合う判断と理由を選んでください。":"まだ推薦は表示されません。上の時計で7日後の同じ時刻に進めてみましょう。"}</p>
        ${button("quiz","初回の回答を確認する","link",original.key)}
        </div>
        ${show?`${label(correct?"追加の練習（任意）":"今回の推薦　/　別の出来事")}${story(second,true)}`:""}</div>`;
  }
  function approvalPanel(){
    const c=original, trial=state.review;
    if(state.withdrawn||!c.approved)return "";
    const header=`<div class="small">運営の体験　/　記事1件</div><h2>${E(c.title)}</h2>`;
    if(!trial)return `<section class="paper approve">${header}
      <p>要約と解説を原文に照らして、掲載するか決めてください。確認にかかった時間を画面内だけで計ります。操作はデモの掲載結果に影響しません。</p>
      <div class="cta">${button("start","確認を開始　→")}</div></section>`;
    if(trial.result)return `<section class="paper approve" role="status">${header}
      <p><b>${trial.result}（模擬）</b>　確認時間 <strong class="seconds">${trial.elapsed}秒</strong></p>
      <p class="meta">対象は記事の版 ${E(c.version)} だけです。設問の承認は別に行います。実際の運営時間の評価には使いません。</p>
      ${button("retry","もう一度試す","link")}</section>`;
    const refs=i=>c.proof[i].map(n=>`[${n+1}]`).join(" ");
    return `<section class="paper approve">${header}
      <div class="kicker"><span class="tag">検査通過</span>記事の版 ${E(c.version)}　・　確認中</div>
      <div class="evidence"><h3>発表元の原文（架空）</h3>
      ${c.sources[0].facts.map((fact,i)=>`<p><b>[${i+1}]</b> ${E(fact)}</p>`).join("")}</div>
      <h3>要約案　<span>根拠 ${refs(0)}</span></h3><p>${E(c.body.summary)}</p>
      <h3>解説案　<span>根拠 ${refs(1)}</span></h3><p>${E(c.body.explanation)}</p>
      <p>${E(c.body.focus)}</p>
      <h3>議論の問い</h3><p>${E(c.body.discussion)}</p>
      <details class="evidence"><summary>主張ごとの照合を見る（${c.claims.length}件）</summary>
        <p class="meta">架空の原稿と固定判定です。角括弧の数字で出典を、主張の番号で考察の前提を示します。</p>
        ${c.claims.map((x,i)=>`<p><b>主張${i+1}　${x.kind==="fact"?"事実":"考察"}・${E(x.verdict)}</b><br>${E(x.text)}
        <br><span class="meta">${x.kind==="fact"?x.evidence.map(n=>"[ "+(n+1)+" ]").join(" "):"前提　"+x.premise_ids.map(n=>"主張"+(n+1)).join("、")}　${E(x.reason)}</span></p>`).join("")}
      </details>
      <div class="cta">${button("approve","記事を承認する")}${button("revise","修正を依頼する","outline")}</div>
      <p class="meta">操作は模擬です。確認時間は画面内だけに表示します。</p></section>`;
  }
  function log(){
    const approved=data.log.filter(t=>t.status==="READY").length;
    const stats=[[data.received,"架空RSSの項目"],[data.log.length,"統合後の出来事"],[approved,"検査を通過"],[visible().length,"模擬掲載中"]];
    const status={READY:"確認・承認",HELD:"保留",EXCLUDED:"対象外",DEFERRED:"未生成"};
    return `<div class="narrow">${headline(`${E(data.clock.collection)} 収集　/　${E(data.clock.edition)} 配信`,"選定の記録","架空データ・固定したモデル応答")}
      <div class="stats">${stats.map(([v,t])=>`<div><b>${num(v)}</b><span>${t}</span></div>`).join("")}</div>
      <p class="sub">モデルの応答と運営の確認は模擬入力です。統合、出力の検査、掲載順位の決定には実装した処理を使っています。</p>
      <details class="paper costs">
        <summary>この日の費用試算　<strong>${(data.fees.reduce((n,x)=>n+x.micros,0)/1e6).toFixed(5)} 米ドル</strong></summary>
        <p class="meta">模擬呼び出しの回数と仮のトークン数で計算しました。保留した原稿の費用を含みます。実際の課金はありません。</p>
        ${data.fees.map(x=>`<div><b>${E(x.label)}　${x.count}回</b><span>${E(x.model)}</span><strong>${(x.micros/1e6).toFixed(5)} 米ドル</strong></div>`).join("")}
      </details>
      ${approvalPanel()}
      <div class="paper log">${[...data.log].sort((a,b)=>["READY","HELD","EXCLUDED","DEFERRED"].indexOf(a.status)-["READY","HELD","EXCLUDED","DEFERRED"].indexOf(b.status)).map(t=>{
        const withdrawn=state.withdrawn&&t.title===original.title;
        return `<div class="item"><span class="tag ${t.status}">${withdrawn?"取り下げ":status[t.status]}</span>
          <div><strong>${E(t.title)}</strong><p>${E(t.detail)}</p>
          ${t.inspect?"<p class=spot>今日の点検対象　講義との接点を見落としていないか確認</p>":""}
          <span class="meta">${t.urls>1?`同一発表の${t.urls}件を統合　`:""}関連の強さ　${E(t.strength)}　/　模擬応答 ${t.stages.length}回</span></div></div>`;
      }).join("")}</div>
      <div class="paper quiet"><h3>取り下げの動作確認</h3>
        <p>${state.withdrawn?"記事と設問を非表示にしました。元の誤答に基づく復習も止まります。":"掲載済みの例に誤りが見つかった想定で、記事、判断問題、復習が一緒に停止する様子を試せます。"}</p>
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
    if (parent !== window && ev.target.closest('a[href="sources.html"]')) {
      ev.preventDefault();
      parent.postMessage("sources", "*");
      return;
    }
    const b=ev.target.closest("button[data-do]");
    if(!b)return;
    const {do:act,key}=b.dataset;
    if(act==="close"){dialog.close();return;}
    if(act==="jump"){document.getElementById("search").focus({preventScroll:true});document.querySelector("aside").scrollIntoView();return;}
    if(act==="source"){showSource(cards.get(key));return;}
    if(act==="reset"){state=initial();}
    if(act==="start"&&!state.review)state.review={start:performance.now()};
    if(act==="retry")state.review=null;
    if(["approve","revise"].includes(act)&&state.review&&!state.review.result){
      state.review.result=act==="approve"?"記事を承認しました":"修正を依頼しました";
      state.review.elapsed=((performance.now()-state.review.start)/1000).toFixed(1);
    }
    if(["home","week"].includes(act)&&!state.review?.result)state.review=null;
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
    if(["start","revise","approve","retry"].includes(act))document.querySelector(".approve")?.scrollIntoView({block:"start"});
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
  document.addEventListener("click",ev=>{
    if(!ev.target.closest("#grade"))return;
    ev.preventDefault();
    const c=cards.get(state.current),choice=state.draft[c.key];
    if(!choice||!c.matrix[choice]){document.getElementById("validation").textContent="判断と理由の両方を選んでください。";return;}
    state.answers[c.key]=choice;state.tick=1;render();
    document.getElementById("result").focus();
  });
  render();
})();
