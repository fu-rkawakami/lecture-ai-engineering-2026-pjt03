AIエンジニアリング実践講座 2026 最終課題<br>
**PJT03 · AIE受講生向けニュース共有ツール**

# AIE Journal ｜ 講義で読むAIニュース

**話題のニュースをきっかけに訪れ、講義の学びを深めて帰る。**

AIE Journalは、AIエンジニアリング実践講座の受講生が、気になるAIニュースから講義を振り返れるWebアプリです。新しいモデルの発表や企業の活用事例、研究成果を日本語で要約し、講義で学んだ考え方がどこで役立つかを解説します。

論文も製品ニュースも、要約から「講義とのつながり」まで続けて読めます。一覧では中心となる講義を一つ示します。同じニュースをほかの講義からも読み解けるときは、記事の中で「別の視点」を一つ紹介します。もう少し考えてみたいときは、**「理解度チェック」**を開いてください。

本人限定の試験運転では、12月17〜20日の4日間で朝の新着は計4件、掲載できたのは2日でした。実原稿で照合AIと運営者の判断が一致したのは[7件中3件](docs/evaluation/llm-as-a-judge.md#early-seven)です。掲載前に人が出典を確認しています。

**[架空の記事でデモを試せます](#demo)。** 新着論文と話題の製品ニュースを、講義回や掲載日と一緒に同じ一覧で読めます。受講生への配信はまだ始めていません。

[記事の読み方](#screens) · [工夫した点](#features) · [検証状況](#verified) · [情報源と利用条件](#licenses) · [設計書と版管理](#versioning)

<a name="screens"></a>

## 記事の読み方

![AIE Journalのデモ。記事一覧に架空のニュースを2日分、計4件表示した画面](docs/images/daily.png)

1. **気になる話題から探す。** 記事は掲載日の新しい順に10件ずつ並びます。タイトルや要約の検索、掲載期間の絞り込みは全ページが対象です。授業を振り返りたいときは「講義一覧」から受講した回を選びます。
2. **何が変わったかをつかむ。** 一覧では出典名と短い要約を読み、気になった記事を開くと、研究の方法や製品の変更点を詳しく読めます。活用場面を想像しやすいよう、架空の例と、試すときの注意点も紹介します。気になる記事は「あとで読む」にまとめられます。リストは今のタブを再読み込みするまで有効です。読み終えたら、同じ講義に関わる別の記事や今日のニュースにも進めます。
3. **講義とつなげて考える。** 理解度チェックは任意です。[選択式の設問](docs/images/question.png)では、判断と理由を選ぶと、それぞれの正誤と解説が分かります。選択式の設問がない記事では、自分の考えを記事の着眼点と照らし合わせられます。
4. **誰が伝えた情報かを確かめる。** 記事の末尾に「出典」があります。公式発表、報道記事、モデルカード、公開記録、研究論文を文字で区別し、出典名・公開日・原文へのリンクをまとめています。複数の出典を使った記事では、すべての出典を確認できます。種類や公開日が分からない場合は「種別未確認」「公開日未確認」と表示し、ダミー記事には実在する出典がないことを明記します。

<a name="features"></a>

## 最終課題での取り組み

### 特に評価してほしいポイント

以下の3つの課題の解決を目指しています。

| 課題 | アプリでの工夫 |
| --- | --- |
| 1. Slackの投稿に埋もれてニュースを見逃す | 朝の新着を最大3件に絞り、過去の記事も講義回や日付で探せるようにしました。 |
| 2. 講義の知識をいつ使えばよいか分かりにくい | ニュースをもとに判断問題を作り、結論が合っていても、理由を見直す必要があるときに気づけるようにしました。 |
| 3. 運営が毎日記事を選び、解説を書くのに時間がかかる | AIが選定と下書きを手伝い、運営が出典と照らし合わせるべき箇所を示します。 |

**特に重視したのは、講義の知識を使う機会をつくることです（課題2）。** 新しい技術を知っても、自分の開発で採用するかを判断するには、発表の背景や条件を読み解く必要があります。たとえば、新しいモデルの性能を伝える記事なら、受講生が「何を、どんな条件で比べた結果か」にも目を向けられるようにします。

運営担当者は「原稿」タブで論文と製品ニュースをまとめて確認できます。最初に表示するのは確認待ちの原稿です。掲載中の記事や過去に却下した原稿も、タイトル・要約、種類、期間から探せます。原稿を開くと、下書きと出典を見比べて承認・却下できます。日次原稿は記事だけを先に承認することもできます。

本人限定の試験運転では、根拠不足や数値の不一致が見つかると、AIが一度だけ修正を試みます。製品ニュースに指摘が残った場合、運営担当者は出典と該当箇所を見比べ、自分で直して再照合を依頼できます。照合を通った原稿も、掲載には人の承認が必要です。

確認待ちの原稿には修正指示を添えてAIに差し戻せます。記事自体を見送る場合は「却下」を選ぶと、生成枠が残っていれば次の候補から原稿を用意します。

<details>
<summary>運営・学習機能と課題要件の対応</summary>

| 要件 | できることと確認範囲 |
| --- | --- |
| R-1 | 出典の確認、編集、承認、却下、掲載後の取り下げ。変更した版には再承認が必要です。 |
| O-1 | 閲覧と論点別の回答を匿名で集計します。受講生による利用は未測定です。 |
| O-2 | 架空プロフィールで、つまずいた論点を別の出来事で練習できるか検証しました。 |
| O-3 | 記事の内容を自分の状況に当てはめて考える問いを生成します。 |
| O-4 | 同じ発表を扱う記事をまとめ、重複掲載を防ぎます。 |
| O-5 | 講座AWSで本人限定の収集・編集・朝の掲載を試験しています。 |
| O-6 | デモ動画は未提出です。 |

[必須要件 M-1〜M-9 の実装状況](docs/evaluation/requirements-audit.md) · [要件と試験の対応表](docs/requirements.md#mapping)

</details>

<a name="demo"></a>

### デモを試す

公開デモは自作の講義例を使います。運用版は[指定の講義一覧とキーワードを組み込みます](docs/detailed-design/05-editorial.md#assigned-catalog)。

AWSアカウントやAIのAPIキーは不要です。Python 3.14、[uv](https://docs.astral.sh/uv/)、make を用意し、リポジトリ直下で実行します。初回は依存パッケージを取得します。

<a name="local-reader"></a>

**記事一覧から試す**　上の画像と同じNext.js版です。架空の4記事で、要約から詳しい内容、活用例、注意点、講義とのつながりまで読めます。[Node.js 26.14.0](web/.nvmrc)も必要です。

```sh
npm --prefix web ci --ignore-scripts
make check-web
make daily-reader
```

運営画面用の一時パスワード（半角英数字16文字以上）を入力し、[記事一覧](http://127.0.0.1:8767/)を開きます。「講義一覧」で第4回を選ぶと、設問付きの記事を試せます。[運営画面](http://127.0.0.1:8765/admin)には `admin` と一時パスワードでログインできます。終了は Ctrl+C です。

**設問と承認だけ試す**　Node.jsがなくても、`make preview` を実行して `preview/index.html` をブラウザで開けば、簡易版で回答と承認を試せます。

<a name="local-test"></a>

[その他のデモと自動試験の手順](docs/development.md)

<a name="verified"></a>

### 実装と検証の範囲

2026年12月22日時点。研究ニュースと製品ニュースで、実際のデータを使って確認できた範囲が異なります。

| 対象 | 確認できたこと |
| --- | --- |
| 新着論文 | arXivの新着から4件を下書きし、改稿と再照合を経て、操作テストで承認した3件を[12月17日朝に自動掲載](docs/detailed-design/11-testing.md#early)しました。 |
| 製品ニュース | [Web検索](infra/search-once/README.md)、モデル公開記録、注目・新着モデル一覧を実際に取得しました。公式発表をもとに、[最初の2件](docs/detailed-design/11-testing.md#product-check)を含む特集5件を本人限定で掲載しました。特集は記事と設問をまとめて承認すると、本人用の記事一覧にすぐに並びます。12月20日朝には、運営者が出典を指定して設問を補い、承認した製品ニュース1件を日次処理で自動掲載しました。 |
| 読者・運営画面 | 架空記事と[開発用の実論文から作った原稿](docs/detailed-design/11-testing.md#pilot-replay)で、検索・回答・採点・取り下げを確認しました。 |

ログイン後は、論文も製品ニュースも同じ一覧から読めます。運営者には、承認画面へのリンクとページ送りを試すためのダミー100件も表示します。ダミーは実記事の後ろに並び、掲載数や評価には含めません。

[要件別の実装状況と残る確認](docs/evaluation/requirements-audit.md) · [出典との照合を改善した記録](docs/evaluation/judge-comparison.md)

<a name="schedule"></a>

### 定期実行の設定

[講座AWS](infra/operations/README.md#early)では毎日の収集と掲載を自動で実行します。現在は12月27日まで運営者本人に閲覧を限定しています。受講生向けの配信はまだ始めていません。手元のデモは自動配信しません。

12月19〜26日は毎日16時に新着論文と製品発表の候補を探します。平日に論文のRSSが空なら17時に、まだ空なら18時03分に再確認します。18時の受付締切後、出典と利用条件を確認できた製品ニュースを論文と一緒に選定します。運営者が[出典の継続利用](docs/detailed-design/09-web-admin.md#feed-rules)を許可すると、同じ製品の新しい発表を自動で照合できます。運営者は出典と原稿を確認して、記事だけ、または記事と理解度チェックをまとめて承認できます。毎朝6時45分までに承認された記事から、7時に最大3件掲載します。12月20日以降の新規原稿は、確認が間に合わなかった場合も、出典の利用条件と鮮度を満たせば翌朝まで一度だけ繰り越せます。最終掲載日は12月27日です。時刻はすべて日本時間です。

[開発者向けガイド](docs/development.md#operations)に設定と停止の手順をまとめています。受講生向けの[通常配信](infra/operations/README.md)は開始前です。閲覧や試読には講座AWSの認証付きWebを使います。講義Slackは試読協力者の募集に限ります。

<a name="licenses"></a>

### 情報源・ライセンスと利用条件

Web検索やHugging Face Hubで見つけた候補のうち、[主要18社](docs/detailed-design/04-collection.md#publisher-hints)の新しいモデル発表を運営画面で優先して表示します。同じ発表の日本語版と他言語版が見つかったときは、優先枠を一つにまとめます。ほかの企業の発表も候補に残します。

公式発表が見つからないときは、[利用条件を確認した報道記事・モデルカード・公開記録](docs/requirements.md#source-policy)も原稿の根拠にできます。たとえば報道だけを出典にする場合、誰が何を報じたのかを明記します。検索結果の説明やリンクだけで記事を作ることはありません。

[モデルの更新を伝える短報](docs/detailed-design/04-collection.md#release-record)では、公開記録から確認できる変更点に絞って、講義とのつながりや議論の問いを添えます。複数のモデルに同じ機能が加わった場合は、対象のモデル名と共通の変更点を1本にまとめます。日次の取得から承認後の掲載までは架空データで検証しました。現在、実環境ではこの経路を有効にしていません。

説明付きの見出しも対象に含めて登録した報道RSSでは、提供元・製品名・版が分かる日英の見出しも照合します。[実際のRSSでは読み取りと候補の照合](docs/detailed-design/11-testing.md#report-replay)を、[架空資料では承認後の掲載まで](tests/test_secondary_sources.py)を確認しました。Hubの一覧や検索結果をそのまま生成AIに送る仕組みはありません。複数社のモデル公開記録を直接使う[短報](docs/requirements.md#release-brief)は[過去の3発表で試験](docs/detailed-design/11-testing.md#record-replay)しました。2本を原稿化し、どちらも数値の確認が必要なため保留しました。日次配信にはまだ使っていません。

| 情報源 | 用途と確認状況 | 利用条件 |
| --- | --- | --- |
| [OpenAI Web Search](https://developers.openai.com/api/docs/guides/tools-web-search) | 製品発表や導入事例を探す。製品発表で単発の実検索を確認 | 検索情報の表示には該当箇所に明瞭な引用リンクが必要です。[運営画面](docs/detailed-design/09-web-admin.md#search-citations)では引用元を開ける候補だけに検索由来の見出しを表示します。リンク先の利用条件は個別に確認します。 |
| [The Durability Curve](https://durabilitycurve.com/chart/) | モデルの公開日や更新を追う。公開記録を取得済み | [公開記録](https://durabilitycurve.com/chart/releases.json)の利用時は[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)に従い、提供元・基準日・リンク・変更内容を示します。 |
| [Hugging Face Hub](https://huggingface.co/docs/huggingface_hub/en/package_reference/hf_api) | 新着・注目モデルを探す。利用を許可した[モデルカード](docs/detailed-design/04-collection.md#hub-card)からは、公開日と仕様を確認して記事を作れます | [Hubの利用条件](https://huggingface.co/terms-of-service)と各リポジトリのライセンスを確認します。 |
| [BigQuery 公式フィード](https://docs.cloud.google.com/bigquery/docs/release-notes) | [日付別の候補調査](docs/evaluation/requirements-audit.md#official-probe)のみ。本文は保存せず、AI送信・掲載には使いません。 | [Googleのサイトポリシー](https://developers.google.com/terms/site-policies)と個別の例外を確認します。 |
| [Google Cloud リリースノート](https://docs.cloud.google.com/gemini-enterprise-agent-platform/release-notes) | Geminiの新機能の提供開始やプレビューを公式発表で確認 | [Googleのサイトポリシー](https://developers.google.com/terms/site-policies)に従い、[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)の対象段落に限って日本語に要約・編集し、記事に出典とライセンスを表示します |
| [arXiv RSS](https://info.arxiv.org/help/rss.html) | 新着論文を探す。12月は [cs.IR](https://rss.arxiv.org/rss/cs.IR) のみ | [API利用条件と脚注1](https://info.arxiv.org/help/api/tou.html)に基づき、要旨を含む記述メタデータをCC0 1.0として扱います。論文本文・PDFは対象外です。 |

自作コードのライセンスは [Apache License 2.0](LICENSE) です。実際の論文、配布教材、非公開の評価データ、APIキー、依存パッケージを含むLambda用ZIPは配布しません。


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
| 開発・試験 | [Moto](https://github.com/getmoto/moto) は Apache-2.0、[pytest](https://github.com/pytest-dev/pytest) と [Ruff](https://github.com/astral-sh/ruff) は MIT。ブラウザ試験の [Playwright](https://github.com/microsoft/playwright-python)、[DynamoDB Local](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/DynamoDBLocal.html)、環境構築用の [Terraform](https://github.com/hashicorp/terraform) と [AWS Provider](https://github.com/hashicorp/terraform-provider-aws) は別途取得し、使用版の条件を確認します。 |
| 外部API・クラウド | 生成・照合等には [OpenAI](https://openai.com/policies/)、[Gemini API](https://ai.google.dev/gemini-api/terms)、[Amazon Bedrockを含むAWS](https://aws.amazon.com/service-terms/) を利用する経路があります。契約、入力データの送信許可、保存条件、費用上限を実行前に確認します。講座のAWS環境は利用できる権限と期間の範囲で使う。 |

Pythonの依存関係は [pyproject.toml](pyproject.toml) と [uv.lock](uv.lock) を参照。上記のPythonライブラリのライセンス表記は開発環境の配布メタデータと同梱LICENSEに基づきます。別環境やパッケージを同梱する配布物では、実際に含む全依存の版・著作権表示・ライセンス文・NOTICEの有無を確認します。

</details>

<a name="versioning"></a>

## 設計書と版管理

2026年12月15日に全件レビューを経た設計書3種を、開発の基準 **v1.0.0** としました。アプリの版は [pyproject.toml](pyproject.toml) で別に管理します。

| 文書 | ここで管理する内容 | 初回の開発基準を示すGitタグ |
| --- | --- | --- |
| [要件定義書](docs/requirements.md) | 目的、要件、評価指標、受入条件 | `docs/requirements/v1.0.0` |
| [基本設計書](docs/basic-design.md) | 構成、処理の流れ、設計判断の理由 | `docs/basic-design/v1.0.0` |
| [詳細設計書](docs/detailed-design/README.md) | 入出力、保存形式、判定条件、試験手順 | `docs/detailed-design/v1.0.0` |

- **版の単位**　3文書の版はそれぞれ独立しています。変更した文書の冒頭に版と更新日を記します。詳細設計書は全章で1つの版を使い、索引にだけ記します。
- **番号の決め方**　`vMAJOR.MINOR.PATCH` の順です。`v1.0.0` を例にすると、誤字修正や意味を変えない補足は `v1.0.1`、既存の要件と両立する機能追加は `v1.1.0`、従来の設計や受入条件と両立しない変更は `v2.0.0`。複数に当てはまる場合は最も大きい区分を上げ、下位の番号を0に戻します。
- **変更履歴**　Gitに一本化しています。コミットに変更理由と関連する要件・試験IDを残し、`git log --oneline -- docs/` で確認します。設計書には現行の仕様と判断理由を記します。レビュー後に開発基準を確定するときは、表の形式で文書別にタグを付けます。
