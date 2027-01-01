# AIE Journal ｜ 講義で読むAIニュース

AIエンジニアリング実践講座 2026 最終課題 · PJT03 受講生向けニュース共有ツール

**ニュースで知った技術を、自分の現場ならどう評価するか。** AIE Journal はニュースや論文を全13回の講義テーマに結び付け、出典、解説、考える問いを一緒に読める受講生向けのWebアプリです。

「検索を加えると正答率が上がった」という発表を、評価の回なら「両方式で同じ問題を解いたか」、検索の回なら「必要な資料が見つからないときはどうなるか」という視点で読み解きます。

**[架空の4記事を試す](#demo)** · [使い方ガイド（Wiki）](https://github.com/fu-rkawakami/lecture-ai-engineering-2026-pjt03/wiki) · [検証状況](#verified) · [定期実行](#schedule) · [情報源と利用条件](#licenses) · [設計と開発](#development)

<a name="screens"></a>

![AIE Journalのデモ。記事一覧に架空の記事を2日分、計4件表示した画面](docs/images/daily.png)

[記事の読み方](https://github.com/fu-rkawakami/lecture-ai-engineering-2026-pjt03/wiki/Reading) · [警告と保留の違い](https://github.com/fu-rkawakami/lecture-ai-engineering-2026-pjt03/wiki/Editorial) · [開発と運用の案内](https://github.com/fu-rkawakami/lecture-ai-engineering-2026-pjt03/wiki/Development)

## 最終課題での取り組み

<a name="features"></a>

### 工夫したポイント

重点は、受講生が記事をきっかけに講義の判断方法を使えることです。運営者が日々の選定・執筆・確認にかける手間も減らします。

- **見逃しを減らす。** 通常配信は朝最大3件。以前の記事も講義回・期間・キーワードで探せます。
- **事実と考察を分ける。** 見出し、要約、詳しい内容に続き、講義とのつながり、着目ポイント、考える問いを示します。新しい記事に選択式の設問は付けません。
- **根拠を見比べる。** 例えば「40人」と「40件」の取り違えは数字だけでは分かりません。AIが下書きと照合を分担し、運営者が原文と原稿の警告箇所を比較します。「考える問い」は運営者が確認します。修正後は再照合し、承認した版だけを掲載します。

<a name="demo"></a>

### デモを試す

AWSアカウントとAIのAPIキーは不要です。Python 3.14、[uv](https://docs.astral.sh/uv/)、make、[指定版のNode.js](web/.nvmrc)、npm を用意し、リポジトリ直下で実行します。

<a name="local-reader"></a>

```sh
npm --prefix web ci --ignore-scripts
make check-web
make daily-reader
```

端末で半角英数字16文字以上の一時パスワードを設定します。[読者画面](http://127.0.0.1:8767/)の「講義一覧」で「第4回 評価」を選ぶと、4件が3件に絞られます。[運営画面](http://127.0.0.1:8765/admin)では `admin` と設定したパスワードでログインします。終了は Ctrl+C です。

<a name="local-test"></a>

Node.js がない場合は `make preview` 後に `preview/index.html` を開きます。デモには旧形式の選択式設問も含みます。[その他のデモと試験方法](docs/development.md)

<a name="verified"></a>

### 実装と検証の範囲

受講生向けの通常配信は開始前です。記事の検索、♡による関心の記録、運営画面での原稿確認と承認、掲載・取り下げを実装しました。

| 対象 | 確認できたこと | 残る確認 |
| --- | --- | --- |
| 記事の掲載 | 2026年12月17〜20日の本人限定試験で、4日中2日の朝に計4件を掲載した。[17日の論文3件](docs/detailed-design/11-testing.md#early)は操作試験で承認し、20日のニュース1件は運営者が出典を指定して設問を補った。 | 通常配信で14日間の運転を測る。手動操作や[別枠の特集](docs/detailed-design/11-testing.md#product-check)は日次の実績と分ける。 |
| 原稿の照合 | [12月15日の旧方式の試験](docs/evaluation/judge-comparison.md)では、架空の誤り10件をすべて保留し、正しい10件の誤保留は0件。調整に使った例を含む。 | [実際の原稿での検出精度](docs/evaluation/llm-as-a-judge.md#early-seven)は未測定。新方式では警告のうち実際に修正が必要な割合も調べる。 |
| 読者・運営画面 | 架空記事と[開発用の実論文から作った原稿](docs/detailed-design/11-testing.md#pilot-replay)で検索、旧設問の回答・採点、取り下げを確認した。 | 受講生の利用状況と、7日後に別の事例へ応用できるかは未測定。 |

[要件別の実装状況](docs/evaluation/requirements-audit.md) · [開発評価150件の使い分け](docs/evaluation/README.md#article-quality) · [未確認の項目](docs/detailed-design/README.md#open-gaps)

<a name="schedule"></a>

### 定期実行の設定

デモは自動実行しません。通常配信では前日18時から収集し、翌朝6時45分までに承認した版を7時に掲載する計画です。7時5分・10分に未完了の処理を再開し、7時15分・18分に掲載結果とWebの応答を確認します（日本時間）。

1. [配置手順](infra/operations/README.md)に従い、許可された終了時刻をUTCで `TF_VAR_until` に指定する。通常配信用の構成は `early=false`、`enabled=false` で準備する。設定の上限は提出期限の2027年3月1日正午（日本時間）。各情報源の利用許可や保存期限は個別に確認する。
2. 取得元の利用条件、外部送信の許可、費用上限、閲覧権限を確認する。[切替時の確認](infra/operations/README.md#通常配信への切替時に確認すること)を済ませてから定期実行を有効にする。
3. 停止時は運営画面で一時停止し、`TF_VAR_enabled=false` を反映してスケジュールと秘密情報へのアクセスが停止したことを確認する。

<a name="licenses"></a>

### 情報源・ライセンスと利用条件

自作コードには [Apache License 2.0](LICENSE) を適用する。実際の論文、配布教材、非公開の評価データ、APIキー、依存パッケージを含むLambda用ZIPは配布しない。

12月の本人限定試験に使った5媒体です。CC BY 4.0 の対象には提供元、原文リンク、ライセンス、日本語への要約・編集を明記します。本文の取得・保存・AI入力・掲載は個別に許可を確認します。

| 情報源 | 記事で扱う内容 | 利用条件 |
| --- | --- | --- |
| [arXiv](https://info.arxiv.org/help/rss.html) | 情報検索分野の[新着論文](https://rss.arxiv.org/rss/cs.IR) | [API利用条件と脚注1](https://info.arxiv.org/help/api/tou.html)に基づき、要旨を含む記述メタデータをCC0 1.0として扱う。論文本文・PDFは対象外。 |
| [Google Cloud](https://docs.cloud.google.com/release-notes) | [製品別](https://docs.cloud.google.com/gemini-enterprise-agent-platform/release-notes)のGeminiやClaudeの提供情報と、総合リリースノートのAI関連の更新 | [Googleのサイトポリシー](https://developers.google.com/terms/site-policies)でCC BY 4.0の対象となる説明文に限る。 |
| [Cloudflare](https://developers.cloudflare.com/fundamentals/new-features/available-rss-feeds/) | [Workers AI](https://developers.cloudflare.com/changelog/rss/workers-ai.xml)と[AI Gateway](https://developers.cloudflare.com/changelog/rss/ai-gateway.xml)の新機能や変更 | [公式文書の利用条件](https://github.com/cloudflare/cloudflare-docs#license-and-legal-notices)に従い、CC BY 4.0の対象となる文章のみを使う。コード例は除く。 |
| [Kubernetes](https://kubernetes.io/blog/) | [公式ブログのRSS](https://kubernetes.io/feed.xml)から、GPUやモデルの推論などAIに関わる話題 | [公式サイトのライセンス](https://github.com/kubernetes/website/blob/main/LICENSE)に基づき、CC BY 4.0の対象となる文章に限る。 |
| [The Durability Curve](https://durabilitycurve.com/chart/) | 新しいモデルの公開や更新を伝える[短報](docs/requirements.md#release-brief) | [公開記録](https://durabilitycurve.com/chart/releases.json)のCC BY 4.0に従い、データの基準日も示す。リンク先の資料は別に確認する。 |

<details>
<summary>候補の発見と追加調査に使った情報源・利用条件</summary>

| 情報源 | 用途と確認状況 | 利用条件 |
| --- | --- | --- |
| [OpenAI Web Search](https://developers.openai.com/api/docs/guides/tools-web-search) | 製品発表や導入事例を探す。製品発表で単発の実検索を確認 | 検索情報の表示には該当箇所に明瞭な引用リンクが必要。[運営画面](docs/detailed-design/09-web-admin.md#search-citations)では引用元を開ける候補だけに検索由来の見出しを表示する。リンク先の利用条件は個別に確認する。 |
| [Hugging Face Hub](https://huggingface.co/docs/huggingface_hub/en/package_reference/hf_api) | 新着・注目モデルを探す。利用を許可した[モデルカード](docs/detailed-design/04-collection.md#hub-card)からは、公開日と仕様を確認して記事を作れる | [Hubの利用条件](https://huggingface.co/terms-of-service)と各リポジトリのライセンスを確認する。 |
| [BigQuery 公式フィード](https://docs.cloud.google.com/bigquery/docs/release-notes) | [日付別の候補調査](docs/evaluation/requirements-audit.md#official-probe)のみ。本文は保存せず、AI送信・掲載には使わない。 | [Googleのサイトポリシー](https://developers.google.com/terms/site-policies)と個別の例外を確認する。 |

[対象と許可条件](docs/requirements.md#source-policy) · [公式本文の取得範囲](docs/detailed-design/04-collection.md#official-body)

</details>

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

## 設計と開発

[要件定義](docs/requirements.md) · [基本設計](docs/basic-design.md) · [詳細設計](docs/detailed-design/README.md) · [開発と試験](docs/development.md) · [AWSの配置と停止](infra/operations/README.md)

人が方針と受入条件を決め、AIエージェントが実装と検証を分担し、レビューとCIを経て統合します。

<a name="versioning"></a>

### 設計書の版管理

- **版の単位**　3文書の版は個別に管理する。変更した文書の冒頭に版と更新日を記す。詳細設計書は全章で1つの版を使い、索引にだけ記す。
- **番号の決め方**　`vMAJOR.MINOR.PATCH` の順で表す。`v1.0.0` を例にすると、誤字修正や意味を変えない補足は `v1.0.1`、既存の要件と両立する機能追加は `v1.1.0`、従来の設計や受入条件と両立しない変更は `v2.0.0`。複数に当てはまる場合は最も大きい区分を上げ、下位の番号を0に戻す。
- **変更履歴**　Gitに一本化する。コミットに変更理由と関連する要件・試験IDを残し、`git log --oneline -- docs/` で確認する。設計書には現行の仕様と判断理由を記す。レビュー後に開発基準を確定するときは、文書別にタグを付ける（例 `docs/requirements/v1.0.0`）。
