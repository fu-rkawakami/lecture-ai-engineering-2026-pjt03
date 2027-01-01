AIエンジニアリング実践講座 2026 最終課題<br>
**PJT03 · AIE受講生向けニュース共有ツール**

# AIE Journal ｜ 講義で読むAIニュース

**話題のニュースをきっかけに訪れ、講義の学びを深めて帰る。**

AIE Journalは、AIのニュースと新着論文を、全13回の講義テーマから読み解く受講生向けのWebアプリだ。記事ごとに主な講義を一つ選び、要約と解説の最後に、自分の仕事や開発に当てはめて考える問いを置く。

たとえば「検索を加えると正答率が上がった」という発表を読むとき、評価の回なら「両方式で質問と採点基準は同じか」、検索の回なら「必要な資料を見つけられなかったときに何が起きるか」に着目する。

**[架空の4記事でデモを試す](#demo)**　AWSアカウントやAIのAPIキーは不要。デモでは旧形式の選択式設問も試せる。新しい記事は採点のない「考える問い」で結ぶ。

受講生向けの通常配信は開始前。本人限定の試験で確認できた範囲と、まだ測れていないことを[検証状況](#verified)にまとめた。

[記事の読み方](#screens) · [工夫したポイント](#features) · [定期実行](#schedule) · [情報源と利用条件](#licenses) · [開発体制](#development) · [設計書と版管理](#versioning)

<a name="screens"></a>

## 記事の読み方

![AIE Journalのデモ。記事一覧に架空の記事を2日分、計4件表示した画面](docs/images/daily.png)

1. **記事を探す。** タイトル・要約を検索し、講義回や掲載期間で絞り込む。結果は新しい順に10件ずつ表示する。「あとで読む」に入れた記事は、今のタブを再読み込みするまで見返せる。
2. **発表の内容と解釈を読み分ける。** 新しい記事は「見出し」「要約」「詳しい内容」「講義とのつながり」「着目ポイント」「考える問い」の6項目。前半で発表の内容をつかみ、後半で適用条件や限界を考える。
3. **原文を確認する。** 記事末尾の「出典」から、発表元・公開日・原文リンクを確認する。複数の出典を使った場合はすべて表示する。分からない項目は「種別未確認」「公開日未確認」と明示する。

<details>
<summary>旧形式の理解度チェックの画面例を見る</summary>

![理解度チェックの選択式設問。状況説明と判断・理由の3択を表示した画面](docs/images/question.png)

</details>

## 最終課題での取り組み

<a name="demo"></a>

### デモを試す

Python 3.14、[uv](https://docs.astral.sh/uv/)、make を用意し、リポジトリ直下で実行する。初回は依存パッケージを取得する。公開デモは自作の講義例と架空の記事を使う。運用版では[指定の講義一覧](docs/detailed-design/05-editorial.md#assigned-catalog)を使う。

<a name="local-reader"></a>

**記事一覧から試す**　[Node.js 26.14.0](web/.nvmrc) と npm も必要。

```sh
npm --prefix web ci --ignore-scripts
make check-web
make daily-reader
```

1. 端末で運営画面用の一時パスワードを設定する。半角英数字で16文字以上にする。
2. [記事一覧](http://127.0.0.1:8767/)に2日分、計4件が並ぶ。「講義一覧」で「第4回 評価」を選ぶと、関連する記事を含めて3件に絞り込める。記事を開いて「講義とのつながり」と旧形式の理解度チェックを試す。
3. [運営画面](http://127.0.0.1:8765/admin)にはユーザー名 `admin` と手順1のパスワードでログインする。終了時は端末で Ctrl+C を押す。

<a name="local-test"></a>

**Node.jsなしで試す**　`make preview` で作った `preview/index.html` をブラウザで開くと、簡易版で回答と承認を試せる。端末で処理件数だけ確かめるなら `make daily-demo` を実行する。模擬掲載は1日目が3件、2日目が1件で、同じ処理を再実行しても重複しない。

[その他のデモと自動試験の手順](docs/development.md)

<a name="features"></a>

### 工夫したポイント

**特に評価してほしいのは、ニュースを読んだ後に、講義で学んだ判断のしかたを試せる点だ。** その前提として、記事のどこまでが出典に書かれた事実で、どこからが考察かを運営者が確かめられるようにした。

| 課題 | アプリでの工夫 |
| --- | --- |
| 1. Slackの投稿に埋もれてニュースを見逃す | 通常は朝の新着を最大3件に絞り、過去の記事も講義回や日付で探せるようにした。 |
| 2. 講義の知識をいつ使えばよいか分かりにくい | 発表のどこに注目し、どの講義の考え方で判断できるかを示す。 |
| 3. 運営が毎日記事を選び、解説を書くのに時間がかかる | AIが選定と下書きを手伝い、運営が出典と照らし合わせるべき箇所を示す。 |
| 4. AIが書いた記事には、もっともらしい誤りが残りうる | 生成とは独立した照合AIと機械検査で原稿を確かめ、運営者が承認するまで掲載しない。 |

#### 記事精度の検証

たとえば、原文の「40人」を「40件」と書いても、数値だけでは誤りを見抜けない。そこで、照合AI、機械検査、運営者がそれぞれ次の点を確認する。

| 関門 | 確かめること | 通らないとき |
| --- | --- | --- |
| [独立した照合AI](src/pjt03/editorial/claims.py) | 新しい6項目の記事では「考える問い」を除く5項目を文ごとに調べる。事実は出典の文に、考察は記事中の事実に結び付ける。 | 矛盾・飛躍、判定の欠落、不正な参照は保留する。根拠や前提の不足は運営者に警告する。 |
| [機械検査](src/pjt03/editorial/checks.py) | 数値・単位・日付・価格とその条件を調べ、原文の長い連続一致やURL・HTMLの混入も検査する。 | 6項目の記事で数値が一致しない場合は、警告とともに生成文と出典を並べ、引用がなければ明示する。転載や危険な表示につながる違反は保留する。 |
| 運営者の承認 | 問いの妥当性を確認し、警告があれば一つずつ判定する。 | 未確認や要修正が残る版は承認できない。修正後は再照合し、改めてその版を承認する。 |

**警告と保留を分ける。** 警告が出た文は原文と並べて該当箇所を強調する。運営者は表記の違いか、実際の誤りかを判断する。矛盾や参照先の誤りで保留になった原稿は、警告の確認だけでは掲載できない。

#### 全体の流れ

候補を集めて同じ発表をまとめ、講義のテーマに合う題材を選ぶ。AIが初稿を作り、照合結果とともに「原稿」タブに表示する。運営者が承認した版だけを[翌朝の掲載](#schedule)の対象にする。

![収集から選定・生成、照合、運営審査、翌朝のWeb掲載と監視までの流れ。図中の理解度チェックは旧形式の記事用。](docs/images/article-flow.png)

- **修正と再照合**　運営者は出典と原稿を見比べ、承認・却下・差し戻しを選ぶ。本人限定の試験では、対象のニュースを直接編集したり、AIの修正案を項目ごとに選んだりできる。修正した版は再照合し、改めて承認する。
- **運転実績**　収集から掲載までの件数、見送り理由、確認時間、修正率、推論費用を確認できる。

<details>
<summary>運営・学習機能と課題要件の対応</summary>

| 要件 | できることと確認範囲 |
| --- | --- |
| R-1 | 出典の確認、編集、承認、却下、掲載後の取り下げ。変更した版には再承認が必要。 |
| O-1 | 記事詳細の「♡ 興味あり」で読者が関心を伝えられる。運営は記事別・主講義別の件数を確認できる。受講生による利用は未測定。 |
| O-2 | 旧形式の設問で、架空プロフィールを使った復習推薦を検証した。 |
| O-3 | 記事の内容を自分の状況に当てはめて考える問いを生成する。 |
| O-4 | 同じ発表を扱う記事をまとめ、重複掲載を防ぐ。 |
| O-5 | 講座AWSで本人限定の収集・編集・朝の掲載を試験した。 |
| O-6 | デモ動画は未提出。 |

[必須要件 M-1〜M-9 の実装状況](docs/evaluation/requirements-audit.md) · [要件と試験の対応表](docs/requirements.md#mapping)

</details>

<a name="verified"></a>

### 実装と検証の範囲

| 対象 | 確認できたこと | 残る確認 |
| --- | --- | --- |
| 記事の掲載 | 2026年12月17〜20日の本人限定試験で、4日中2日の朝に計4件を掲載した。[17日の論文3件](docs/detailed-design/11-testing.md#early)は操作試験で承認し、20日のニュース1件は運営者が出典を指定して設問を補った。 | 通常配信で14日間の運転を測る。手動操作や[別枠の特集](docs/detailed-design/11-testing.md#product-check)は日次の実績と分ける。 |
| 原稿の照合 | [12月15日の旧方式の試験](docs/evaluation/judge-comparison.md)では、架空の誤り10件をすべて保留し、正しい10件の誤保留は0件。調整に使った例を含む。 | [実際の原稿での検出精度](docs/evaluation/llm-as-a-judge.md#early-seven)は未測定。新方式では警告のうち実際に修正が必要な割合も調べる。 |
| 読者・運営画面 | 架空記事と[開発用の実論文から作った原稿](docs/detailed-design/11-testing.md#pilot-replay)で検索、旧設問の回答・採点、取り下げを確認した。 | 受講生の利用状況と、7日後に別の事例へ応用できるかは未測定。 |

**新しい記事の改善に使うデータ**　[開発用の150件](docs/evaluation/README.md#article-quality)を、改善用、変更前後の比較用、最終確認用の3組に分けた。各組は論文10件とニュース40件。すでに試した題材も含むため、正式評価や試読には流用しない。

<details>
<summary>講義とのつながりと照合方法を比較した過去の試験</summary>

12月27〜28日に架空の8題材で生成指示と照合方法を比較した。評価第5回で講義とのつながりと自由記述は各15/16件で成立したが、事実照合を通過したのは3/16件（短報3/6、詳細記事0/10）。通過しなかった13件のうち9件は出力上限に達していた。第6回でも製品名の根拠不足を見逃したため、文の区切りを補助する案は採用しなかった。[全6回の評価記録](docs/evaluation/lecture-mechanisms.md)に条件と判断をまとめた。

</details>

[要件別の実装状況](docs/evaluation/requirements-audit.md) · [評価データと判定基準](docs/evaluation/README.md) · [設計と実装の差](docs/detailed-design/README.md#open-gaps)

<a name="schedule"></a>

### 定期実行の設定

手元のデモでは定期実行しない。通常配信は、講座AWSの認証付きWebに承認済みの記事を朝最大3件掲載する計画だ。講義Slackは試読協力者の募集に限る。

1. [配置手順](infra/operations/README.md)に従い、許可された終了時刻をUTCで `TF_VAR_until` に指定する。通常配信用の構成は `early=false`、`enabled=false` で準備する。設定の上限は提出期限の2027年3月1日正午（日本時間）。各情報源の利用許可や保存期限は個別に確認する。
2. 取得元の利用条件、外部送信の許可、費用上限、閲覧権限を確認する。[切替時の確認](infra/operations/README.md#通常配信への切替時に確認すること)を済ませてから定期実行を有効にする。
3. 停止時は運営画面で一時停止し、`TF_VAR_enabled=false` を反映してスケジュールと秘密情報へのアクセスが停止したことを確認する。

| 日本時間 | 通常配信の処理 |
| --- | --- |
| 前日18時から | 論文とニュースの候補を収集し、選定・原稿生成・照合を進める。 |
| 当日6時45分 | この時刻までに承認を記録した版を当日分の候補とする。 |
| 7時 | 出典の利用許可や鮮度を再確認し、Webに掲載する。 |
| 7時5分・10分 | 未完了の朝の処理を再開する。 |
| 7時15分・18分 | 掲載結果とWebの応答を確認し、監視記録も点検する。 |

[12月の本人限定試験](infra/operations/README.md#early)では、16時に収集を開始し、12月23〜27日配信分の掲載上限を5件に広げた。通常配信とは期間・件数・閲覧範囲が異なる。

<a name="licenses"></a>

### 情報源・ライセンスと利用条件

12月24〜27日配信分の本人限定試験では、[原稿の根拠に使う情報源](docs/detailed-design/04-collection.md#bulletins)を次の5媒体に広げた。同じ媒体の複数のフィードはまとめて数える。[固定セットと7日分での検証結果](docs/evaluation/bulletin-supply.md)を公開している。

| 情報源 | 記事で扱う内容 | 利用条件 |
| --- | --- | --- |
| [arXiv](https://info.arxiv.org/help/rss.html) | 情報検索分野の[新着論文](https://rss.arxiv.org/rss/cs.IR) | [API利用条件と脚注1](https://info.arxiv.org/help/api/tou.html)に基づき、要旨を含む記述メタデータをCC0 1.0として扱う。論文本文・PDFは対象外。 |
| [Google Cloud](https://docs.cloud.google.com/release-notes) | [製品別](https://docs.cloud.google.com/gemini-enterprise-agent-platform/release-notes)のGeminiやClaudeの提供情報と、総合リリースノートのAI関連の更新 | [Googleのサイトポリシー](https://developers.google.com/terms/site-policies)でCC BY 4.0の対象となる説明文に限る。 |
| [Cloudflare](https://developers.cloudflare.com/fundamentals/new-features/available-rss-feeds/) | [Workers AI](https://developers.cloudflare.com/changelog/rss/workers-ai.xml)と[AI Gateway](https://developers.cloudflare.com/changelog/rss/ai-gateway.xml)の新機能や変更 | [公式文書の利用条件](https://github.com/cloudflare/cloudflare-docs#license-and-legal-notices)に従い、CC BY 4.0の対象となる文章のみを使う。コード例は除く。 |
| [Kubernetes](https://kubernetes.io/blog/) | [公式ブログのRSS](https://kubernetes.io/feed.xml)から、GPUやモデルの推論などAIに関わる話題 | [公式サイトのライセンス](https://github.com/kubernetes/website/blob/main/LICENSE)に基づき、CC BY 4.0の対象となる文章に限る。 |
| [The Durability Curve](https://durabilitycurve.com/chart/) | 新しいモデルの公開や更新を伝える[短報](docs/requirements.md#release-brief) | [公開記録](https://durabilitycurve.com/chart/releases.json)のCC BY 4.0に従い、データの基準日も示す。リンク先の資料は別に確認する。 |

[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)の出典には提供元と原文へのリンクを添え、ライセンスと日本語に要約・編集した旨を表示する。たとえば、あるサービスで新しいモデルが使えるようになった場合は、どのサービスでの発表かを明記する。

[公式ページの説明本文の取得](docs/detailed-design/04-collection.md#official-body)は本人限定の運転で既定では無効。Google Cloud、Cloudflare、Kubernetesの対象ページについて、発表とURLの対応を確認し、取得・保存・AIへの入力・掲載を個別に許可した場合に限る。

[掲載時の鮮度](docs/detailed-design/06-delivery.md)は新版で原則7日以内。本人限定で有効な繰越許可がある場合も翌朝までの1回に限る。旧方式や事実の再利用には72時間の条件がある。出典ごとの利用期限が先に来れば掲載を見送る。

#### ほかの話題を見つける方法

- Web検索やHugging Face Hubで見つけた候補のうち、[主要18社](docs/detailed-design/04-collection.md#publisher-hints)の新しいモデル発表を運営画面で優先表示する（日本語版・他言語版は優先枠を1つにまとめ、他社の発表も候補に残す）。
- OpenAI、Anthropic、Google DeepMind、GitHub、CodeZine、Publickeyの[公開情報を調査](docs/evaluation/release-replay.md#media-gaps)し、記事の候補が少ない日に別の媒体で発表があったかを調べた。確認できた発表から原稿を作る試行も行い、終了後に専用の処理を削除した。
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

<a name="development"></a>

### AIエージェントによる開発体制

開発者が方針を決め、PMが仕様と受入条件をまとめる。開発リーダーが画面とサーバーの作業を分け、各担当はGit worktreeで並行して実装・試験する。権限、費用、掲載判定などに関わる変更は独立レビューを経て、PMが差分とCIの結果を確認してから統合する。

<details>
<summary>開発体制とブランチの分け方を見る（2026年12月の例）</summary>

この時期は、PMにGPT-6.3 Astra High、画面（FE）とサーバー（BE）の各担当にAntigravityのOrchestratorを使った。Neonが計画、Heliumが実装と試験を担当し、Claude Opus 5.6 Highが仕様案と変更差分を独立して確認した。

![開発者の方針を受け、PMがFEとBEに作業を分ける。仕様案と実装を独立レビューし、PMが各PRの差分とCIを確認する。](docs/images/development-team.png)

FEは `fe/*`、BEは `be/*` で作業する。各担当が指摘に対応して再試験した後、PMが依存関係に合わせてプルリクエスト（PR）を一つずつ `main` に統合する。

![mainからFEとBEの作業ブランチが分かれ、実装・試験とレビューを経てFE、BEの順で合流する例。](docs/images/development-branches.png)

</details>

[開発者向けガイド](docs/development.md)

<a name="versioning"></a>

## 設計書と版管理

<details>
<summary>リポジトリ構成</summary>

| パス | 役割 |
| --- | --- |
| `src/pjt03/` | 収集・選定・生成・照合・配信・運営APIのPython実装 |
| `web/` | 読者画面・運営画面のNext.js（静的出力）と型検査・E2E試験 |
| `prompts/` | 選定・記事生成・照合・改稿・設問生成のプロンプト |
| `config/` | デモ用の講義表、旧形式の互換性確認や試験に使う定義 |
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
