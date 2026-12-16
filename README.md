AIエンジニアリング実践講座 2026 最終課題<br>
**PJT03 · AIE受講生向けニュース共有ツール**

# AIE Journal ｜ 講義で読むAIニュース

**話題のニュースをきっかけに訪れ、講義の学びを深めて帰る。**

AIE Journalは、AIニュースを日本語で要約し、講義で学んだ考え方がどこで役立つかを解説するWebアプリです。設問付きの記事では、解説を読む前に「自分ならどう判断するか」を考えられます。

ニュースの収集から記事の下書きまでを自動化し、講座の運営担当者が出典を確認して承認した記事だけを掲載します。

**現在の公開範囲**　架空の記事を使った[デモを手元で試せます](#demo)。開発者本人限定の先行運転では、arXivの情報検索分野（cs.IR）の新着論文だけを扱います。受講生への配信はまだ始めていません。

**次の開発で扱うニュース**　[4つの情報源](#licenses)から、新モデルの発表や企業のAI導入事例、研究成果を幅広く探します。たとえばモデルの高速化が話題になったら、「自分のアプリでも速くなるだろうか？」という疑問から、第10回で学ぶ応答時間の考え方を振り返れるようにします。

[画面を見る](#screens) · [デモを試す](#demo) · [実装と検証の範囲](#verified) · [定期実行](#schedule) · [情報源と利用条件](#licenses) · [設計書と版管理](#versioning)

<a name="screens"></a>

## 記事の探し方と読み方

![AIE Journalの記事一覧。架空のニュース2日分、計4件を表示したデモ画面。](docs/images/daily.png)

1. **記事を探す**　「記事一覧」でタイトルや要約を検索し、配信日で絞り込めます。講義から探すときは「講義一覧」で受講した回を選びます。
2. **要約を読む**　記事を開いて、ニュースの要点と出典を確認します。「あとで読む」に入れた記事は、今のタブで見返せます。再読み込みするとリストは消えます。
3. **判断を試す**　[設問付きの記事](docs/images/question.png)では、判断とその理由を一つずつ選び、「採点して解説を読む」を押します。解説では、講義で学んだどの考え方を使うか、どんな条件なら別の選択肢も有効かを確認できます。

## 最終課題での取り組み

以下の3つの課題の解決を目指します。

| 課題 | AIE Journalで目指すこと |
| --- | --- |
| 1. Slackでニュースが他の投稿に埋もれ、見逃しやすい | 毎朝の新着をWebにまとめ、過去の記事も講義回やキーワードから探せるようにします。 |
| 2. 講義で学んだ知識が実際の場面でどう役立つか分かりにくい | 記事ごとに講義との接点を解説し、題材に応じて判断を問う設問を添えます。 |
| 3. 運営が毎日ニュースを選び、解説を書くのに時間がかかる | AIが講義に関連するニュースを選び、運営は原稿の確認と必要な修正に集中できるようにします。 |

**最も重視したのは課題2です。** 「何が変わったのか」という興味から一歩進んで、講義で学んだ知識を自分の開発にどう生かせるかまで考えてほしいからです。

### 工夫した点

- **気になるニュースから、講義で学んだ考え方へ。** たとえば検索技術の研究を読むときは、「どれだけ精度が上がったか」に加えて「どんな条件で比べたか」にも注目します。第4回で学ぶ評価の考え方を使うと、その結果が自分の用途にも当てはまるかを考えられます。
- **判断と理由を別々に尋ねる。** 設問では、結論が合っていても、根拠のどこを見直せばよいかが分かります。
- **運営が確認すべき箇所を示す。** 誰が実施したか、同じ条件で比較したか、因果関係まで言えるかなど、AIが見落としやすい記述を強調します。指摘された箇所は、運営が出典を確認して記録を残すまで承認できません。

<a name="demo"></a>

### デモを試す

記事一覧から試すなら **Next.js版**、設問と承認を手軽に試すなら **静的デモ** がおすすめです。Node.jsを使わずに検索・採点まで試せる **Python版** もあります。

AWSアカウントやAIのAPIキーは不要です。Python 3.14、[uv](https://docs.astral.sh/uv/)、make を用意し、リポジトリ直下で実行してください。初回は依存パッケージを取得します。仮想環境の既定の保存先は `~/.cache/pjt03/venv` です。

<a name="local-reader"></a>

#### 記事一覧から読んでみる（上の画像と同じNext.js版）

[指定のNode.js](web/.nvmrc)も必要です。

```sh
npm --prefix web ci --ignore-scripts
make check-web
make daily-reader
```

1. 運営画面用の一時パスワード（半角英数字16文字以上）を入力します。読者用と運営用のサーバーが同時に起動するので、まず[記事一覧](http://127.0.0.1:8767/)を開きます。
2. 「講義一覧」で第4回を選び、設問付きの記事を開いて、判断と理由を選びます。採点後に「各案が有効になる条件」も開いてみてください。
3. [運営画面](http://127.0.0.1:8765/admin)に `admin` と一時パスワードでログインすると、記事を取り下げたときの一覧の変化も確認できます。終了は Ctrl+C です。

#### 設問と承認を手軽に試す（静的デモ）

Node.jsは不要です。画面構成は記事一覧の画像と異なります。

```sh
make preview
```

生成された `preview/index.html` をブラウザで開きます。「今日の記事」で問題に答え、「選定の記録」で運営側の出典確認・承認・修正依頼を試せます。再読み込みすると回答は消えます。

<details>
<summary>静的デモで復習の仕組みや情報源の追加を試す</summary>

「7日後の復習」で時計を進めると、判断か理由を間違えた場合に、同じ考え方を使う別の問題が表示されます。両方正解した場合は「追加の練習（任意）」を選べます。架空のプロフィールで動きを確かめる機能で、先行運転では個人の回答履歴を使った推薦は行いません。

`preview/sources.html` では架空のRSSを追加できます。接続と保存は模擬操作です。

</details>

<details>
<summary>Node.jsを使わずに検索・採点・取り下げを試す（Python版）</summary>

```sh
make daily-demo
make daily-web
```

1. 1行目で架空の2日分を処理し、掲載が各日3件・1件で、再実行しても重複しないことを確認します。
2. 2行目で一時パスワード（ASCII英数字16文字以上）を入力します。[記事一覧](http://127.0.0.1:8765/)の検索欄に「正答率」と入力します。講義回を第4回、配信日を2026年12月2日に絞り、記事を開いて判断と理由を選びます。架空の出典リンクには接続できません。
3. [運営画面](http://127.0.0.1:8765/admin) に `admin` と一時パスワードで入り、記事を取り下げます。古い画面からも回答できなくなります。Ctrl+Cで終了するとデモの記録は消えます。

Google Chromeがあれば `make verify-daily-web` で上記の検索・採点と取り下げを自動確認できます。初回はPlaywrightを取得します。一時サーバーを自動で起動・停止するので、手動の起動やパスワードの入力は不要。

</details>

<details>
<summary>開発者向けに未承認原稿を確認する（非公開の入力が必要）</summary>

Next.js版のビルド後、開発用の入力10件と、その実行の完了報告を指定します。どちらもリポジトリ外に保管しています。保存済みの原稿を再検査するため、新しい取得や推論は行いません。

```sh
make reader PAPERS=/path/to/input.json REPORT=/path/to/completed-report.json
```

同じ端末で [AIE Journal](http://127.0.0.1:8766/) を開きます。終了は Ctrl+C。別のターミナルで `make verify-reader` を実行すると、起動中の画面をChromeで検証できます。操作IDの有効期間は15分。

同じ入力で `make verify-daily-papers PAPERS=/path/to/input.json REPORT=/path/to/completed-report.json` を実行すると、[一時DBでの承認・掲載・採点](docs/detailed-design/11-testing.md#daily-test)も検証できます。モデルを再度呼び出すことはありません。

未承認原稿の確認画面には認証がありません。端末内の他のプロセスを信頼できる環境でのみ使い、ポート転送や外部公開は避けてください。[試験範囲と制約](docs/detailed-design/11-testing.md#web-test)を参照。

</details>

<a name="verified"></a>

### 実装と検証の範囲

| 機能 | 確認できたこと |
| --- | --- |
| ニュースの選定・要約・出題 | [開発用の実論文10件](docs/detailed-design/11-testing.md#paper-results)のうち、講義に関連する8件から上位3件の原稿を生成しました。数値の照合で不一致と判定された1件を保留し、残る2件に設問を作成しました。 |
| 原稿の確認・掲載 | [実論文の原稿2件](docs/detailed-design/11-testing.md#pilot-replay)を使い、手元のテスト環境で承認から掲載・採点まで確認しました。 |
| 記事の検索・取り下げ | [架空記事のデモ](#local-reader)で検索・採点と、運営が取り下げた記事に回答できなくなることを確認しました。 |
| 定期実行と復旧 | [講座のAWS環境での復旧試験](docs/detailed-design/11-testing.md#drill-results)には架空記事を使いました。実際の新着論文での連続稼働率、運営の作業時間の短縮、学習効果は未測定です。 |

<details>
<summary>照合AIが誤りを見逃したときの保留・注意表示の検証結果</summary>

原稿の内容を出典と照合するAI（LLM-as-a-Judge）が、誤りをすべて見逃す状況を再現しました。誤りを1か所ずつ加えた原稿を各条件で10件ずつ使い、プログラムが自動で掲載を保留した件数と、運営に確認を促した件数を分けて集計しました。矢印は確認手順の改善前と改善後です。

| 試験条件 | 自動保留 | 運営への注意表示のみ | どちらもなし |
| --- | ---: | ---: | ---: |
| [架空の原稿](docs/evaluation/judge-comparison.md)に全件合格の応答を使用 | 4 → 4 | 4 → 6 | 2 → 0 |
| [実論文の原稿2件から作った各5例](docs/detailed-design/11-testing.md#pilot-replay)に、誤りを加える前の照合結果を使用 | 4 → 4 | 0 → 6 | 6 → 0 |

この比較で測ったのは注意表示の変化です。運営が実際に誤りを見抜いた件数は未測定です。

別途、[実際の照合AIによる検査](docs/evaluation/judge-comparison.md)では、誤りを含む架空の10件すべてを保留し、正しい10件の誤保留はありませんでした。20件は同じ架空事例から作っており、実際のニュースでの精度はこの結果から推定できません。

</details>

[要件別の実装状況と残る確認](docs/evaluation/requirements-audit.md) · [受入試験の記録](docs/detailed-design/11-testing.md#must-check) · [運営画面での除外点検](docs/detailed-design/09-web-admin.md#exclusion-check)

<a name="local-test"></a>

<details>
<summary>開発者向けの自動試験と評価の再現手順</summary>

| コマンド | 確認する内容 |
| --- | --- |
| `make verify-daily-reader` | Next.jsのビルド後、Chromeで記事の検索・採点・取り下げを確認します。 |
| `make verify-submission` | ステージ済みのファイルとGit履歴に含まれる既知の鍵形式、READMEの必須項目を確認します。 |
| `make check` | 静的検査、通常試験（`make test`）、収集デモ（`make demo`）。[架空の4項目](docs/detailed-design/04-collection.md#example)から初回2件、再実行時0件を追加します。 |
| `make check-contract` | [契約試験](docs/detailed-design/11-testing.md#web-test)、型の再生成差分、回答前と採点後の型の区別。事前に [Node.jsの指定版](web/.nvmrc) で `npm --prefix web ci --ignore-scripts` を実行します。定義を変更したときは `npm --prefix web run generate` で型を更新します。 |
| `make daily-test` | 収集・掲載・費用管理を含む[日次処理の結合試験](docs/detailed-design/11-testing.md#daily-test)。 |
| `make model-probe` | 3社のモデルAPIへの接続を固定応答で再現します。 |
| `make verify-preview verify-sources verify-login` | Chromeで画面と模擬認証を検査します。初回はPlaywrightを取得します。 |

[GitHub ActionsのCI](.github/workflows/ci.yml) は `main` へのpush・プルリクエストと手動実行で起動します。Python側は全履歴を使い、`make check-local` と `make verify-submission` を実行します。Web側はロックファイルから依存を導入し、OpenAPIから生成した型の差分、TypeScript、運営画面を含む静的ビルドを検査します。AWSへの配置、実モデルの呼び出し、Chromeでの操作試験はCIの対象外とします。

DynamoDB Localを含めて試す場合はDockerを用意し、8000番ポートを空けます。[試験スクリプト](scripts/test_local.sh)が一時DBを起動・停止します。静的検査と収集デモも含める場合は `make check-local` を使います。

```sh
docker pull amazon/dynamodb-local@sha256:6ada631ec7aa5fc83446855eb17233e3dad184fec47477e8140c6c569cfe0c86
make test-local
```

架空20例を使った照合試験の現行版は `UV_PROJECT_ENVIRONMENT="$HOME/.cache/pjt03/venv" PYTHONPATH=src uv run --locked python scripts/compare_judge.py` で再現できます。AIは呼び出しません。旧版は [eb500fe](https://github.com/fu-rkawakami/lecture-ai-engineering-2026-pjt03/commit/eb500fe) で同じコマンドを実行します。実論文を加工した試験と実測結果の再集計には非公開の記録が必要です。

[評価用データの抽出と採点](docs/detailed-design/08-trial-evaluation.md)は次のコマンドで再現できます。出力の `mode` が `synthetic` なら架空データの集計結果。

```sh
UV_PROJECT_ENVIRONMENT="$HOME/.cache/pjt03/venv" PYTHONPATH=src uv run --locked python -m pjt03.evaluation demo
```

</details>

<a name="schedule"></a>

### 定期実行の設定

先行運転では、**14時30分に新着を集め、運営が翌朝6時45分までに承認した記事を、7時に最大3件掲載**します。時刻はすべて日本時間です。手元のデモではAWSの定期実行は始まりません。

- **開発者本人向けの先行運転**　2026年12月16〜26日にarXivの新着論文を取得し、17〜27日の朝に掲載する設定です。12月28日0時に終了します。[AWSでの設定と停止方法](infra/operations/README.md#early)を参照してください。
- **受講生向けの通常配信**　現在は停止中です。Slackへの投稿も行っていません。通常配信を始める際は[専用のAWS環境の設定手順](infra/operations/README.md)に従います。先行運転中は初期化しません。

<details>
<summary>運営・開発者向けの設定手順と注意事項</summary>

実際の運転では外部通信が発生し、AWSやAIの利用料がかかる場合があります。手元のデモとはデータと認証情報を分けてください。

- **先行運転**　[運転手順](infra/operations/README.md#early)に従い、Terraformで `early=true`、`keep_early=true`、`enabled=true` を設定します。適用後は起動時刻・権限・停止期限を確認します。
- **比較用の観測**　記事作成とは別に、[観測用の環境](infra/terraform/README.md)でarXivの言語処理分野（cs.CL）の新着情報を取得します。`enable_schedule=false`、`fetch_enabled=false` で配置し、権限と動作を確認後に両方を有効化します。12月14〜27日は15分ごとに起動し、毎日18時の未完了分だけを取得します。このデータはAIに送信せず、掲載にも使いません。同じ情報源を手元で並行取得しないでください。
- **端末内での再現試験・代替運転**　[Next.jsをビルド](#local-reader)してから、[日次運転の手順](docs/detailed-design/10-infrastructure.md#daily-local)に沿って専用のDynamoDB Localとリポジトリ外の許可・除外記録を用意します。手順にある `init daily` コマンドで初期化し、同じ許可ファイルを指定して `schedule daily` と `serve daily` を別々のターミナルで起動します。18時に選定を始め、翌朝6時45分までに承認した記事を7時に最大3件掲載します。ブラウザを閉じても両プロセスは起動したままにします。`status daily` でWebの表示確認と7時15分の再確認を点検します。終了は各端末でCtrl+C。
- **端末内の情報源設定**　日次Webを終了してから `make sources` で[管理画面](http://127.0.0.1:8765/)を開きます。`config/sources.local.json` はGit管理外だが同期され得るため、秘密情報は入れません。「接続テスト」は外部へ1回アクセスします。設定はAWSに自動反映されません。[代替観測の条件](docs/detailed-design/10-infrastructure.md#observation)を満たした場合は `make observe-once` で手元の取得枠を1回処理できます。

</details>

<a name="licenses"></a>

### 情報源・ライセンスと利用条件

自作のソースコードは [Apache License 2.0](LICENSE) で公開しています。実際の論文・教材、学習効果の検証用に作成した問題と正解、非公開の観測・評価記録、APIキー、依存パッケージを含むLambda用ZIPは配布していません。

観測・評価候補・通常配信用の [arXiv cs.CL](https://rss.arxiv.org/rss/cs.CL) と先行運転用の [cs.IR](https://rss.arxiv.org/rss/cs.IR) を分けて新着論文の情報を取得します。[arXivのAPI利用条件と脚注1](https://info.arxiv.org/help/api/tou.html)に基づき、要旨を含む記述メタデータをCC0 1.0の対象として扱います。論文本文・PDFの権利は別途確認し、記事には出典と要旨ページへのリンクを添えます。取得・保存・モデル入力・再配信の可否は[情報源ごとに確認](docs/requirements.md#n01)します。

#### ニュースを探す4つの経路

| 情報源 | 探すもの | 開発状況 |
| --- | --- | --- |
| [OpenAI Web Search](https://developers.openai.com/api/docs/guides/tools-web-search) | 企業を限定せず、製品発表や導入事例、業界の動きを探す | 日英の検索・引用抽出・予算管理を模擬試験 |
| [The Durability Curve](https://durabilitycurve.com/chart/) | モデルの公開日や版を調べ、発表元をたどる | 新規と訂正の識別・出典確認を模擬試験 |
| [Hugging Face Hub](https://huggingface.co/docs/huggingface_hub/en/package_reference/hf_api) | 新たに公開されたモデルや注目を集めているモデルを見つける | 新着・人気の各20件の取り込みと重複処理を模擬試験 |
| [arXiv RSS](https://info.arxiv.org/help/rss.html) | 新着論文から研究の動向を読む | 実装済み。本人用のcs.IRは運転中、通常配信のcs.CLは停止中 |

同じ製品発表を検索とモデルの公開記録で見つけた場合、運営者が公式発表との対応を確認すると、候補一覧で1件にまとまります。公式資料の利用条件を確認した製品ニュースは、原稿と設問の作成、承認、朝の掲載、撤回まで[模擬試験](tests/test_operations_discovery.py)で確認しました。製品ニュースの実配信はまだ行っていません。AWSでは[検証用の2関数](infra/discovery-check/)を停止状態で配置し、本人用の先行運転はarXivのみで継続しています。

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
