AIエンジニアリング実践講座 2026 最終課題<br>
**PJT03 · AIE受講生向けニュース共有ツール**

# AIE Journal ｜ 講義で読むAIニュース

**話題のニュースをきっかけに訪れ、講義の学びを深めて帰る。**

AIE Journalは、AIエンジニアリング実践講座の受講生が、気になる記事から講義を振り返れるWebアプリだ。新しいモデルの発表や企業の活用事例、研究成果を日本語で要約し、講義で学んだ考え方がどこで役立つかを解説する。

論文もニュースも、要約から「講義とのつながり」まで続けて読める。一覧には最も関連の深い講義を一つ表示する。ほかの講義からも読み解ける場合は、記事の中で「別の視点」を一つ紹介する。さらに考えを深めたいときは、「理解度チェック」で自分の判断を試せる。

**[架空の記事でデモを試す](#demo)**　新着論文と話題のニュースが、講義回や掲載日とともに一つの一覧に並ぶ。受講生への配信はまだ始めていない。本人限定の試験段階で、掲載実績と照合精度の課題は[検証状況](#verified)にまとめている。

[記事の読み方](#screens) · [工夫したポイント](#features) · [開発体制](#development) · [検証状況](#verified) · [定期実行](#schedule) · [情報源と利用条件](#licenses) · [設計書と版管理](#versioning)

<a name="screens"></a>

## 記事の読み方

![AIE Journalのデモ。記事一覧に架空の記事を2日分、計4件表示した画面](docs/images/daily.png)

1. **気になる話題から探す。** 記事は掲載日の新しい順に10件ずつ並ぶ。タイトルや要約の検索、掲載期間の絞り込みは全ページが対象。講義を振り返りたいときは「講義一覧」から受講した回を選ぶ。
2. **何が変わったかをつかむ。** 一覧で出典名と短い要約を確認し、気になった記事を開く。記事では研究の方法や製品の変更点を詳しく解説し、架空の活用例や試すときの注意点も紹介する。気になる記事は「あとで読む」にまとめられる。リストは今のタブを再読み込みするまで有効。読み終えたら、同じ講義に関わる別の記事や今日のニュースにも進める。
3. **講義とつなげて考える。** 理解度チェックへの回答は任意。選択式の設問では、判断と理由を選ぶと、それぞれの正誤・根拠に続けて「解説 → 議論の問い → 折りたたみの着眼点」を確認できる。選択式の設問がない記事では、講義とのつながりの解説に続けて、議論の問いと折りたたみの着眼点で自分の考えを自己確認できる。
4. **誰が伝えた情報かを確かめる。** 記事の末尾にある「出典」を見る。公式発表、報道記事、モデルカード、公開記録、研究論文を文字で区別し、出典名・公開日・原文へのリンクをまとめている。複数の出典を使った記事では、すべての出典を確認できる。種類や公開日が分からない場合は「種別未確認」「公開日未確認」と表示する。

<details>
<summary>理解度チェックの画面例を見る</summary>

![理解度チェックの選択式設問。状況説明と判断・理由の3択を表示した画面](docs/images/question.png)

</details>

## 最終課題での取り組み

<a name="features"></a>

### 工夫したポイント

以下の4つの課題の解決を目指す。

| 課題 | アプリでの工夫 |
| --- | --- |
| 1. Slackの投稿に埋もれてニュースを見逃す | 通常は朝の新着を最大3件に絞り、過去の記事も講義回や日付で探せるようにした。 |
| 2. 講義の知識をいつ使えばよいか分かりにくい | ニュースをもとに判断問題を作り、結論と理由を別々に採点する。結論が合っていても、理由に誤りがあれば気づける。 |
| 3. 運営が毎日記事を選び、解説を書くのに時間がかかる | AIが選定と下書きを手伝い、運営が出典と照らし合わせるべき箇所を示す。 |
| 4. AIが書いた記事には、もっともらしい誤りが残りうる | 生成とは独立した照合AIと機械検査で原稿を確かめ、運営者が承認するまで掲載しない。 |

**目的の中心は、講義の知識を使う機会をつくることだ（課題2）。** 新しい技術を自分の開発に採用するかを判断するには、発表の背景や条件を読み解く必要がある。たとえば、新しいモデルの性能を伝える記事なら、受講生が「何を、どんな条件で比べた結果か」にも目を向けられるようにする。**開発で最も時間をかけたのは、その土台となる記事精度の検証だ（課題4）。**

#### 記事精度の検証

AIの判定だけに頼らず、性質の異なる3つの関門を重ねた。

| 関門 | 確かめること | 通らないとき |
| --- | --- | --- |
| [独立した照合AI](src/pjt03/editorial/claims.py) | 原稿生成とは別の照合AIが記事全文を「事実」と「考察」に分ける。事実は出典の根拠番号に、考察は先に一致を確認した事実に結び付ける。 | 根拠不足や矛盾があれば保留する。1文字の抜け・重複や数値途中の分断がある応答は、判定として採用しない。 |
| [機械検査](src/pjt03/editorial/checks.py) | 数値・単位・日付・金額・通貨の不一致、入力単価と出力単価の取り違え、原文の長い連続一致（日本語40文字以上・英語20語以上）、URLやHTMLの混入をプログラムで調べる。 | AIの判定にかかわらず保留し、確認が必要な項目は運営画面に要注意を表示する。 |
| 運営者の承認 | 原稿と出典を見比べる。 | 掲載しない。照合を通った原稿やAIの修正案を採用した原稿も、承認が必要だ。 |

機械検査は、照合AIの見逃しに備える保険と位置付ける。開発用の架空例では、照合AIが全件を通したと仮定しても誤り10件中4件を保留し、残る6件に要注意を表示した。一方、12月15日の架空20例で照合AIを実際に動かしたところ、機械検査だけによる追加の保留はなかった（[比較記録](docs/evaluation/judge-comparison.md)）。

生成や照合の指示変更は、固定した架空題材での比較試験を見て採否を決める。良くなった項目があっても、別の項目が悪化した案や根拠不足を見逃した案は採用しない。実際の原稿での精度や詳細記事の照合完了率にはまだ課題があり、結果は[検証状況](#verified)にまとめた。

#### 全体の流れ

```mermaid
flowchart LR
  C["収集（根拠5媒体・探索経路）"] --> E["選定・初稿生成"]
  E --> V["独立照合AI＋機械検査"]
  V --> R["運営審査（原稿・AI修正案）"]
  R --> P["朝7時の掲載・独立監視"]
  P --> W["読者画面（一覧・理解度チェック）"]
  C --> I["運転実績"]
  E --> I
  V --> I
  R --> I
```

- **運営の審査フロー**　「原稿」タブは論文とニュースを5つの表示切り替え（確認待ち・要修正・掲載・非掲載・すべて）でまとめ、最初に確認待ちを表示する。運営者は下書きと出典を見比べて承認・却下・AIへの差し戻しを選べ、主張ごとの照合判定も折りたたみで確認できる。日次原稿は記事だけを先に承認することもでき、却下して生成枠が残っていれば次の候補を用意する。
- **AI修正案と独立再照合**　本人限定の試験運転では、根拠不足や数値の不一致が見つかるとAIが一度だけ修正を試みる。ニュースに指摘が残れば、運営者は出典と見比べて修正案を項目ごとに採用・見送りするか直接編集し、再照合を依頼できる（Issue #11、実装・配備済み）。
- **運転実績の可視化**　「運転実績」タブで、上部に当日の状況・時刻の節目・現在公開中件数をまとめ、「選定と照合の内訳」（4段階の推移、3グループの見送り・未完了内訳、選定前に対象外となった素材の注記）を常時表示する。「情報源別の取得結果」や「確認時間・修正率・推論費用」は必要に応じて展開できる。

<details>
<summary>運営・学習機能と課題要件の対応</summary>

| 要件 | できることと確認範囲 |
| --- | --- |
| R-1 | 出典の確認、編集、承認、却下、掲載後の取り下げ。変更した版には再承認が必要。 |
| O-1 | 閲覧と論点別の回答を匿名で集計する。受講生による利用は未測定。 |
| O-2 | 架空プロフィールで、つまずいた論点を別の出来事で練習できるか検証した。 |
| O-3 | 記事の内容を自分の状況に当てはめて考える問いを生成する。 |
| O-4 | 同じ発表を扱う記事をまとめ、重複掲載を防ぐ。 |
| O-5 | 講座AWSで本人限定の収集・編集・朝の掲載を試験している。 |
| O-6 | デモ動画は未提出。 |

[必須要件 M-1〜M-9 の実装状況](docs/evaluation/requirements-audit.md) · [要件と試験の対応表](docs/requirements.md#mapping)

</details>

<a name="development"></a>

### AIエージェントによる開発体制

開発者はT3 CodeでPMに方針を伝える。PMは仕様をまとめ、フロントエンド（FE）とバックエンド（BE）に作業を割り振る。Git worktreeで担当ごとに作業フォルダを分けているため、互いの編集中のファイルに触れずに並行して作業できる。

2026年12月時点では、FE・BEともにAntigravityのOrchestratorを使い、Neonが作業を計画し、Heliumが実装と試験を進める。PMは仕様を確定する前と、各担当がプルリクエスト（PR）を作る前に、Claude Opus 5.6 Highに独立レビューを依頼する。

```mermaid
flowchart TD
  Owner(["開発者が方針を決定"]) --> PM["PM · GPT-6.3 Astra High<br/>pjt03 · main<br/>仕様案を作成"]
  PM --> Spec["① 仕様案の独立レビュー<br/>Claude Opus 5.6 High"]
  Spec --> Assign["PMが仕様と担当を確定"]
  Assign --> FE["FE · 画面と操作<br/>pjt03-fe · fe/*<br/>Neon が計画<br/>Helium が実装・試験"]
  Assign --> BE["BE · APIと記事生成<br/>pjt03-be · be/*<br/>Neon が計画<br/>Helium が実装・試験"]
  FE --> ReviewFE["② FE差分の独立レビュー"]
  BE --> ReviewBE["② BE差分の独立レビュー"]
  ReviewFE -->|FE の PR| Merge["PMが差分とCIを確認<br/>PRごとに main に統合"]
  ReviewBE -->|BE の PR| Merge
  classDef frontend fill:#eaf4ff,stroke:#2472ae,color:#123d60
  classDef backend fill:#e6f7f2,stroke:#18826c,color:#104c40
  classDef review fill:#f5edff,stroke:#8654b0,color:#512777
  class FE frontend
  class BE backend
  class Spec,ReviewFE,ReviewBE review
```

<details>
<summary>Gitブランチの分岐と統合を見る</summary>

PMは `pjt03` で `main` を管理する。FEは `fe/*`、BEは `be/*` のブランチで作業し、それぞれレビューの指摘に対応して再試験を終えてからPRを作る。下図のブランチ名と統合順は一例で、実際には変更の依存関係に応じてPMが統合順を決める。

```mermaid
gitGraph
  commit id: "基点"
  branch fe/ui
  commit id: "画面"
  checkout main
  branch be/api
  commit id: "API"
  checkout fe/ui
  commit id: "表示試験"
  checkout be/api
  commit id: "API試験"
  checkout main
  merge fe/ui id: "FEのPR"
  merge be/api id: "BEのPR"
```

</details>

<a name="demo"></a>

### デモを試す

公開デモには自作の講義例を使う。運用版には[指定の講義一覧とキーワード](docs/detailed-design/05-editorial.md#assigned-catalog)を組み込む。

AWSアカウントやAIのAPIキーは不要。Python 3.14、[uv](https://docs.astral.sh/uv/)、make を用意し、リポジトリ直下で実行する。初回は依存パッケージを取得する。

<a name="local-reader"></a>

**記事一覧から試す**　上の画像と同じNext.js版を起動する。架空の4記事で、要約から詳しい内容、活用例、注意点、講義とのつながりまで読める。[Node.js 26.14.0](web/.nvmrc)も必要。

```sh
npm --prefix web ci --ignore-scripts
make check-web
make daily-reader
```

運営画面用の一時パスワード（半角英数字16文字以上）を入力し、[記事一覧](http://127.0.0.1:8767/)を開く。「講義一覧」で第4回を選ぶと、設問付きの記事を試せる。[運営画面](http://127.0.0.1:8765/admin)には `admin` と一時パスワードでログインできる。終了するには Ctrl+C を押す。

**設問と承認だけ試す**　Node.jsがなくても、`make preview` を実行して `preview/index.html` をブラウザで開けば、簡易版で回答と承認を試せる。

<a name="local-test"></a>

[その他のデモと自動試験の手順](docs/development.md)

<a name="verified"></a>

### 実装と検証の範囲

[評価データ管理台帳](docs/evaluation/README.md)で、各試験の対象、判定基準、実績と不足を確認できる。

本人限定の検証では、日次処理と同じ仕組みで原稿の審査から翌朝の掲載、理解度チェックまでを一日ずつ試せる。閲覧数と回答数は通常運転と分けて集計する。

- **照合の開発用比較（12月15日・架空20例）**: 照合に `gpt-6.2-sol（medium）` を用いた実測で誤り10件をすべて保留し、正しい対照10件の誤保留は0件だった。調整に使った例を含むため、[この結果](docs/evaluation/judge-comparison.md)から実際の原稿での精度は推定できない。
- **初期の本人限定試験（12月17〜20日）**: 4日間で朝の新着記事を計4件掲載した（掲載できたのは2日）。実際の原稿で照合AIと運営者の判断が一致したのは[7件中3件](docs/evaluation/llm-as-a-judge.md#early-seven)にとどまり、誤りのある2件は両方見逃し、問題のない5件のうち2件を誤って保留した。このため、掲載前には運営者が必ず出典を確認する。
- **実データで確認した範囲（2026年12月22日時点）**:

| 対象 | 確認できたこと |
| --- | --- |
| 新着論文 | arXivの新着から4件を下書きし、改稿と再照合を経て、操作テストで承認した3件を[12月17日朝に自動掲載](docs/detailed-design/11-testing.md#early)した。 |
| ニュース | [Web検索](infra/search-once/README.md)、モデル公開記録、注目・新着モデル一覧を実際に取得した。公式発表をもとに、[最初の2件](docs/detailed-design/11-testing.md#product-check)を含む特集5件を本人限定で掲載した。特集は記事と設問をまとめて承認すると、本人用の記事一覧にすぐに並ぶ。12月20日朝には、運営者が出典を指定して設問を補い、承認したニュース1件を日次処理で自動掲載した。 |
| 読者・運営画面 | 架空記事と[開発用の実論文から作った原稿](docs/detailed-design/11-testing.md#pilot-replay)で、検索・回答・採点・取り下げを確認した。 |

- **講義の仕組みを判断に結び付ける比較試験（12月27〜28日・評価第1〜6回）**: 講義の概念を、ニュースを読むときの判断に結び付ける生成指示と照合方法を架空8題材で比較し、版名を伏せたCodexとOpus 5.6 Highが独立に点検した。**通常運転への採用は保留している。** 評価基準は回ごとに異なる。照合モデルは、通常構成の既定が `gpt-6.2-sol（high）`、下表の評価第5〜6回が `gpt-6-luna`（思考量は各回で明記）である。

| 評価回 | 結果（矢印は現行指示 → 変更案） | 判断 |
| --- | --- | --- |
| 評価第1回 | 概念・仕組み・判断影響がそろう原稿は 2/16 → 12/16。予定形式（詳細5題・短報3題）との両立は 0/16 → 4/16 で、うち2件は成立条件が欠けていた。 | 採用保留 |
| 評価第4回 | 講義とのつながり（[#40](https://github.com/fu-rkawakami/lecture-ai-engineering-2026-pjt03/issues/40)）と自由記述（[#41](https://github.com/fu-rkawakami/lecture-ai-engineering-2026-pjt03/issues/41)）は各16/16。選択式設問（[#42](https://github.com/fu-rkawakami/lecture-ai-engineering-2026-pjt03/issues/42)）は第3回の固定原稿で7/8組が成立した（調整に繰り返し使った架空8題材）。 | 採用保留（汎用性未確認） |
| 評価第5回 | 初稿の講義とのつながりと自由記述は各15/16。`gpt-6-luna（high）` による事実照合の通過は3/16（短報3/6、詳細記事0/10）。 | 採用保留 |
| 評価第6回 | 文の区切り位置を補助すると、補助なしの通過例が思考量 High・Medium とも1件ずつ悪化した。Medium の補助あり詳細記事で製品名の根拠不足を2件見逃した。 | 補助は不採用 |

評価第2〜3回の経過は評価記録を参照。評価第5回で照合を通らなかった13件の内訳は、出力上限への到達9件（うち7件は本文が空）、応答の形式・参照の不備3件、原文一致による保留1件だった。現在の主な課題は詳細記事の照合を最後まで完了させることで、生成前の名称根拠チェックや前提参照方式の改善、未使用題材での検証を残している（[全6回の評価記録](docs/evaluation/lecture-mechanisms.md)）。

ログイン後は、論文もニュースも同じ一覧から読める。一覧と検索には掲載中の記事だけが並ぶ。運営者は一覧から承認画面へ移動できる。

[要件別の実装状況と残る確認](docs/evaluation/requirements-audit.md) · [出典との照合を改善した記録](docs/evaluation/judge-comparison.md)

<a name="schedule"></a>

### 定期実行の設定

[講座AWS](infra/operations/README.md#early)では、本人限定試験の収集と掲載を自動化する構成を用いている。受講生向けの[通常配信](infra/operations/README.md)は開始前で、手元のデモは自動配信しない。時刻はすべて日本時間。

| 時刻（JST） | 処理内容 |
| --- | --- |
| 16:00 | 新着論文とニュース候補の収集を開始（平日に論文RSSが空なら17:00、まだ空なら18:03に再確認） |
| 18:00締切後 | ニュース候補の受付を締め切り、出典と利用条件を確認できた候補を論文と一緒に選定し、原稿生成・照合を実施 |
| 翌 06:45 | 運営者の承認締切（記事だけ、または記事と理解度チェックをまとめて承認可能） |
| 翌 07:00 | 承認済み記事を掲載 |
| 翌 07:15 | 独立監視で掲載結果・起動漏れを確認 |

- **12月19〜26日収集分の運用（本人限定試験、最終掲載日12月27日）**:
  - 閲覧は運営者本人のみ。
  - 運営者が[出典の継続利用](docs/detailed-design/09-web-admin.md#feed-rules)を許可すると、同じ製品の新しい発表を自動で照合できる。
  - 12月23〜27日配信分の上限は3件から5件に広げ、実際の掲載件数を確かめる設定とした。
  - 12月25日配信分からは、上位原稿の保留・却下時に予算と期限の範囲で次候補を試す。
  - 12月20日以降の新規原稿は、確認が間に合わなかった場合も、出典の利用条件と鮮度を満たせば翌朝まで一度だけ繰り越せる。

[開発者向けガイド](docs/development.md#operations)に設定と停止の手順をまとめている。閲覧や試読には講座AWSの認証付きWebを使い、講義Slackは試読協力者の募集に限る。

<a name="licenses"></a>

### 情報源・ライセンスと利用条件

12月24〜27日配信分の本人限定テストでは、[原稿の根拠に使う情報源](docs/detailed-design/04-collection.md#bulletins)を次の5媒体に広げる。同じ媒体の複数のフィードはまとめて数える。[固定セットと7日分での検証結果](docs/evaluation/bulletin-supply.md)を公開している。

| 情報源 | 記事で扱う内容 | 利用条件 |
| --- | --- | --- |
| [arXiv](https://info.arxiv.org/help/rss.html) | 情報検索分野の[新着論文](https://rss.arxiv.org/rss/cs.IR) | [API利用条件と脚注1](https://info.arxiv.org/help/api/tou.html)に基づき、要旨を含む記述メタデータをCC0 1.0として扱う。論文本文・PDFは対象外。 |
| [Google Cloud](https://docs.cloud.google.com/release-notes) | [製品別](https://docs.cloud.google.com/gemini-enterprise-agent-platform/release-notes)のGeminiやClaudeの提供情報と、総合リリースノートのAI関連の更新 | [Googleのサイトポリシー](https://developers.google.com/terms/site-policies)でCC BY 4.0の対象となる説明文に限る。 |
| [Cloudflare](https://developers.cloudflare.com/fundamentals/new-features/available-rss-feeds/) | [Workers AI](https://developers.cloudflare.com/changelog/rss/workers-ai.xml)と[AI Gateway](https://developers.cloudflare.com/changelog/rss/ai-gateway.xml)の新機能や変更 | [公式文書の利用条件](https://github.com/cloudflare/cloudflare-docs#license-and-legal-notices)に従い、CC BY 4.0の対象となる文章のみを使う。コード例は除く。 |
| [Kubernetes](https://kubernetes.io/blog/) | [公式ブログのRSS](https://kubernetes.io/feed.xml)から、GPUやモデルの推論などAIに関わる話題 | [公式サイトのライセンス](https://github.com/kubernetes/website/blob/main/LICENSE)に基づき、CC BY 4.0の対象となる文章に限る。 |
| [The Durability Curve](https://durabilitycurve.com/chart/) | 新しいモデルの公開や更新を伝える[短報](docs/requirements.md#release-brief) | [公開記録](https://durabilitycurve.com/chart/releases.json)のCC BY 4.0に従い、データの基準日も示す。リンク先の資料は別に確認する。 |

[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)の出典には提供元と原文へのリンクを添え、ライセンスと日本語に要約・編集した旨を表示する。たとえば、あるサービスで新しいモデルが使えるようになった場合は、どのサービスでの発表かを明記する。

12月24日配信分から、新規記事の初回掲載は出典の公開から7日以内とする。本人限定の運転で翌朝に一度だけ繰り越す場合も、翌朝7時15分までに公開から7日を超えないことを確認する。[過去の発表を使った検証](docs/evaluation/release-replay.md#age-comparison)では、初回の期間を広げると候補のある日が増えた。確認できる根拠が足りないときは掲載を見送る。

#### ほかの話題を見つける方法

- Web検索やHugging Face Hubで見つけた候補のうち、[主要18社](docs/detailed-design/04-collection.md#publisher-hints)の新しいモデル発表を運営画面で優先表示する（日本語版・他言語版は優先枠を1つにまとめ、他社の発表も候補に残す）。
- OpenAI、Anthropic、Google DeepMind、GitHub、CodeZine、Publickeyの[公開情報を調査](docs/evaluation/release-replay.md#media-gaps)し、記事の候補が少ない日に別の媒体で発表があったかを調べた。記事ごとに利用条件と事実を確認できた発表は、[選定・原稿作成・照合を経て運営画面の確認待ちに加える](docs/detailed-design/04-collection.md#press-intake)。記事本文やRSSの説明文はAIへ送らない。
- 製品の公式発表のほか、[利用条件を確認した報道記事・モデルカード・公開記録](docs/requirements.md#source-policy)も原稿の根拠にできる。運営者が確認した[報道RSS](docs/detailed-design/04-collection.md#media-intake)からは複数社の発表を拾い、誰が何を報じたかを明記する。検索結果の説明やHubの一覧だけで記事は作らない。

| 情報源 | 用途と確認状況 | 利用条件 |
| --- | --- | --- |
| [OpenAI Web Search](https://developers.openai.com/api/docs/guides/tools-web-search) | 製品発表や導入事例を探す。製品発表で単発の実検索を確認 | 検索情報の表示には該当箇所に明瞭な引用リンクが必要。[運営画面](docs/detailed-design/09-web-admin.md#search-citations)では引用元を開ける候補だけに検索由来の見出しを表示する。リンク先の利用条件は個別に確認する。 |
| [Hugging Face Hub](https://huggingface.co/docs/huggingface_hub/en/package_reference/hf_api) | 新着・注目モデルを探す。利用を許可した[モデルカード](docs/detailed-design/04-collection.md#hub-card)からは、公開日と仕様を確認して記事を作れる | [Hubの利用条件](https://huggingface.co/terms-of-service)と各リポジトリのライセンスを確認する。 |
| [BigQuery 公式フィード](https://docs.cloud.google.com/bigquery/docs/release-notes) | [日付別の候補調査](docs/evaluation/requirements-audit.md#official-probe)のみ。本文は保存せず、AI送信・掲載には使わない。 | [Googleのサイトポリシー](https://developers.google.com/terms/site-policies)と個別の例外を確認する。 |

[実際の報道RSSでの照合](docs/detailed-design/11-testing.md#report-replay)・[架空の報道RSSでの承認と撤回](tests/test_media_feed.py)・[モデル公開記録の短報の試験](docs/detailed-design/11-testing.md#record-replay)は、日々の掲載実績と分けて記録している。

自作コードには [Apache License 2.0](LICENSE) を適用する。実際の論文、配布教材、非公開の評価データ、APIキー、依存パッケージを含むLambda用ZIPは配布しない。

<details>
<summary>外部ライブラリ・APIのライセンスと利用条件</summary>

| 区分 | 利用するものと確認先 |
| --- | --- |
| Python実行時の直接依存 | [Boto3](https://github.com/boto/boto3) は Apache-2.0、[defusedxml](https://github.com/tiran/defusedxml) は Python Software Foundation License v2。 |
| APIの入出力検査 | jsonschema・referencing・PyYAML と関連する attrs・jsonschema-specifications・rpds-py は MIT。Pythonの[ロックファイル](uv.lock)に版を記録。 |
| Webの実装 | Next.js・React・Radix UI・Tailwind CSS・PostCSS・clsx・tailwind-merge は MIT、class-variance-authority は Apache-2.0、lucide-react は ISC。 |
| 題字の書体 | [Newsreader](https://github.com/productiontype/Newsreader)（@fontsource-variable/newsreader 5.3.1 の Latin・標準可変フォント）を同一サイトから配信。[SIL Open Font License 1.1 と著作権表示](web/public/newsreader-OFL.txt)を同梱。 |
| Webの型生成・検査 | openapi-typescript は MIT、TypeScript は Apache-2.0。[npmのロックファイル](web/package-lock.json)に開発用依存の版とライセンスを記録。 |
| AWS SDKの間接依存 | botocore・s3transfer は Apache-2.0、jmespath・six・urllib3 は MIT。[python-dateutil](https://github.com/dateutil/dateutil) は同梱のBSD条項と、対象の寄与分に適用されるApache-2.0の記載を参照。 |
| 開発・試験 | [Moto](https://github.com/getmoto/moto) は Apache-2.0、[pytest](https://github.com/pytest-dev/pytest) と [Ruff](https://github.com/astral-sh/ruff) は MIT。ブラウザ試験の [Playwright](https://github.com/microsoft/playwright-python)、[DynamoDB Local](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/DynamoDBLocal.html)、環境構築用の [Terraform](https://github.com/hashicorp/terraform) と [AWS Provider](https://github.com/hashicorp/terraform-provider-aws) は別途取得し、使用版の条件を確認する。 |
| 外部API・クラウド | 生成・照合等には [OpenAI](https://openai.com/policies/)、[Gemini API](https://ai.google.dev/gemini-api/terms)、[Amazon Bedrockを含むAWS](https://aws.amazon.com/service-terms/) を利用する経路がある。契約、入力データの送信許可、保存条件、費用上限を実行前に確認する。講座のAWS環境は利用できる権限と期間の範囲で使う。 |

Pythonの依存関係は [pyproject.toml](pyproject.toml) と [uv.lock](uv.lock) を参照。上記のPythonライブラリのライセンス表記は開発環境の配布メタデータと同梱LICENSEに基づく。別環境やパッケージを同梱する配布物では、実際に含む全依存の版・著作権表示・ライセンス文・NOTICEの有無を確認する。

</details>

<a name="versioning"></a>

## 設計書と版管理

<details>
<summary>リポジトリ構成</summary>

| パス | 役割 |
| --- | --- |
| `src/pjt03/` | 収集・選定・生成・照合・配信・運営APIのPython実装 |
| `web/` | 読者画面・運営画面のNext.js（静的出力）と型検査・E2E試験 |
| `prompts/` | 選定・記事生成・照合・改稿・設問生成のプロンプト |
| `config/` | 論点カタログと、試験用の仕組み定義（採用保留中） |
| `contracts/` | 読者向け・運営向けOpenAPI契約（Web型定義の正本） |
| `infra/` | Terraform構成とAWS配置手順 |
| `scripts/` | ローカル起動・ビルド・提出物検査スクリプト |
| `tests/` | Python単体・結合・契約試験および架空題材 |
| `docs/` | 要件定義・基本設計・詳細設計・評価記録・画面画像 |

</details>

2026年12月15日に全件レビューを経た設計書3種を、開発の基準 **v1.0.0** とした。アプリの版は [pyproject.toml](pyproject.toml) で別に管理する。

| 文書 | ここで管理する内容 | 初回の開発基準を示すGitタグ |
| --- | --- | --- |
| [要件定義書](docs/requirements.md) | 目的、要件、評価指標、受入条件 | `docs/requirements/v1.0.0` |
| [基本設計書](docs/basic-design.md) | 構成、処理の流れ、設計判断の理由 | `docs/basic-design/v1.0.0` |
| [詳細設計書](docs/detailed-design/README.md) | 入出力、保存形式、判定条件、試験手順 | `docs/detailed-design/v1.0.0` |

- **版の単位**　3文書の版は個別に管理する。変更した文書の冒頭に版と更新日を記す。詳細設計書は全章で1つの版を使い、索引にだけ記す。
- **番号の決め方**　`vMAJOR.MINOR.PATCH` の順で表す。`v1.0.0` を例にすると、誤字修正や意味を変えない補足は `v1.0.1`、既存の要件と両立する機能追加は `v1.1.0`、従来の設計や受入条件と両立しない変更は `v2.0.0`。複数に当てはまる場合は最も大きい区分を上げ、下位の番号を0に戻す。
- **変更履歴**　Gitに一本化する。コミットに変更理由と関連する要件・試験IDを残し、`git log --oneline -- docs/` で確認する。設計書には現行の仕様と判断理由を記す。レビュー後に開発基準を確定するときは、表の形式で文書別にタグを付ける。
