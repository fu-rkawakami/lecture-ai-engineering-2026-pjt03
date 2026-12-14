# PJT03 AIE受講生向けニュース共有ツール

## 最終課題での取り組み

講義で学んだ判断を、別のニュースでも使えるか試す。手元では架空RSSから出典をまとめ、固定したモデル応答を検査して朝の3件を選び、判断問題の採点と7日後の復習まで再現できる。実ニュースを使う配信はまだ開始していない。

[要件定義書](docs/requirements.md) · [基本設計書](docs/basic-design.md) · [詳細設計書](docs/detailed-design/README.md) · [F01の入出力例](docs/detailed-design/04-collection.md#example)

**実論文での試運転**　講座AWSから開発用の過去の論文10件を処理し、9件で選定結果を得た。上位3件のうち2件が日本語の原稿・判断問題まで進み、1件は数値照合で保留となった。[実測結果と制約](docs/detailed-design/11-testing.md#paper-results)・[本人用の確認手順](infra/paper-pilot/README.md)。非公開の入力、出力、認証情報は同梱していない。

### まず試す　朝のニュースと過去記事の検索

Python 3.14、uv、make を用意し、リポジトリ直下で実行する。AWS接続・APIキー・Dockerは不要。初回は依存パッケージを取得する。

```sh
make daily-demo
make daily-web
```

最初のコマンドは架空の2日分で審査・掲載を体験するデモ。日次の起動、収集、課金制御、期限消去を含む結合試験は `make daily-test` で確認する。外部通信とモデル応答には固定の試験データを使う。2つ目は同じデータでローカルWebを起動する。運営用の一時パスワードを英数字16文字以上で入力し、[一覧](http://127.0.0.1:8765/)を開く。別の管理画面が同じポートを使っている場合は先に終了する。

1. 12月9日と2日の記事を検索する。語句「正答率」、第4回、期間を2026年12月2日だけに絞り、記事を開く。
2. 判断と理由を選ぶと、出典の結果をどんな条件で使えるか読める。架空の原文リンクは接続できない。
3. [運営画面](http://127.0.0.1:8765/admin) に admin と起動時のパスワードで入り、根拠を確認して掲載を取り下げる。古い画面から回答できなくなる。Ctrl+Cで終了すると、このデモの記録は消える。

**特に評価してほしい点**　講義で習った考え方をニュースで試し、別の事例でも使えるかを測れるようにした。要約の事実と考察を分けて根拠を確認でき、記事だけを承認して設問を保留することもできる。

**実際の運転**　[日次処理の設定、定期起動と停止](docs/detailed-design/10-infrastructure.md#daily-local)を参照。通常配信は arXiv cs.CL の新着のうち、用途・鮮度・重複の検査を通過した全候補を選定する。原稿は補充込みで最大4件、朝7時に同一端末のWebへ掲載する承認済み記事は最大3件。評価候補は専用表に隔離する。実行には別途許可が必要で、今回の試験では外部取得とモデル応答を模擬した。講座AWSで稼働を確認した範囲は観測、接続、過去の論文での手動試験。Slack送信・受講生への公開・学習効果の測定は未実施。

### 1. 架空のニュースで7日後の復習を試す

Python 3.14、[uv](https://docs.astral.sh/uv/) と make を用意し、リポジトリ直下で実行する。初回はロックされた依存パッケージを取得する。仮想環境の既定の保存先は `~/.cache/pjt03/venv`。デモと通常のテストには、AWSの認証情報もDockerも必要ない。

```sh
make preview
```

生成した `preview/index.html` をブラウザで開く。サーバーの起動は不要。自作の架空記事、固定したモデル応答、架空プロフィールだけを使う。授業の試読用問題や実ユーザーのデータは含まない。ページの再読み込みで回答が消える。

1. **今日の記事**　出典2件を見比べ、同じ発表が1件にまとまったことを確かめる。設問版ごとに選択肢と理由を並べ替えている。判断と理由を一つずつ選ぶと、講義とのつながりや各案が成立する条件を確認できる。
2. **7日後の復習**　時計を直前と7日後で切り替える。同じ「比較条件をそろえる」という判断を、検索の正答率から分類モデルの応答時間に題材を変えて練習する。初回が両方正解なら任意の追加練習として表示する。
3. **選定の記録**　7項目から2媒体の同一発表をまとめ、対象外2件と数値不一致の1件を除いて3件を模擬掲載。「この日の費用試算」で仮の単価と使用量から計算した工程別の金額を確認する。「確認を開始」から「主張ごとの照合を見る」を開き、事実の出典と考察の前提を見比べ、模擬承認か修正依頼を選ぶ。確認時間は画面内だけで表示する。別の操作で記事を取り下げ、設問と復習が同時に止まることも試せる。
4. **情報源の管理**　`preview/sources.html` で4媒体の関連率と掲載率を見比べる。「情報源を追加」→「架空RSSの例を入力」→「保存して確認」→「接続テスト」→「有効化」で追加できる。実際の接続も保存も行わない。再読み込みすると初期状態に戻る。

Chromeがある環境では、任意の `make verify-preview` で[画面テスト](scripts/verify_preview.py)を実行できる。初回はテスト専用のPlaywrightを取得する。テストは空のプロファイルを使い、オフラインで5通りの画面幅を確認する。PC幅とスマートフォン幅の結果は `preview/screenshots/` に出力する。生成したHTMLと画像はGit管理外。

[編集の判定](docs/detailed-design/05-editorial.md) · [費用管理](docs/detailed-design/03-run-control.md#model-cost) · [公開前の確認](docs/detailed-design/06-delivery.md) · [復習の判定](docs/detailed-design/07-learning.md) · [結合試験](docs/detailed-design/11-testing.md)

### ブラウザから本人だけで試す

[本人用プレビューの構成と手順](infra/preview/README.md)を用意した。CloudFrontでログイン案内を配信し、Cognitoで認証した開発者本人にだけ、専用APIから架空の2画面を返す。本人以外の操作や通常配信・試読の測定には使わない。

`make verify-login` でCognitoとAPIの応答を模擬し、Chromeでログインからログアウトまで確認できる。AWSへの配置や招待メールの送信は行わない。実際の管理画面と観測データはデモから利用できない。

### 2. 収集だけを架空の4件で試す

```sh
make demo
```

[架空の入力](tests/fixtures/boundary.xml)を順に処理し、3行の結果を表示する。日時は日本時間。毎回、Motoで独立した空のテーブルを作り、デモ終了時に破棄する。

| 操作 | 模擬GET | 今回の新規 | 確認できること |
| --- | ---: | ---: | --- |
| 12月29日18時の初回 | 1 | 2 | 4件から期間外1件と同じ応答内の重複1件を除く |
| 同じ枠を再実行 | 0 | 0 | `ALREADY_DONE` で初回の集計を返す |
| 翌日18時に同じRSSを受信 | 1 | 0 | 保存済み2件を `known` として区別する |

「枠の確定件数」は保存済みの実行記録。「今回の新規」だけが今回増えた件数を示す。

### 3. 試験とレビュー

```sh
make test   # 外部接続を禁止したテスト
make check  # 静的検査、書式、テスト、デモ
make model-probe  # 自作例1件で3社の担当工程と費用計算を再現。モデルへの接続なし
```

[DynamoDB Local](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/DynamoDBLocal.DownloadingAndRunning.html) で保存処理を確認する場合は、初回だけ `docker pull amazon/dynamodb-local@sha256:6ada631ec7aa5fc83446855eb17233e3dad184fec47477e8140c6c569cfe0c86` で固定版を取得する。8000番が空いた環境で `make test-local` を使う。[試験スクリプト](scripts/test_local.sh)が一時DBをループバックに起動し、終了時に停止する。既存DBがポートを使用中なら試験を開始しない。書式検査と収集デモも一緒に試すなら `make check-local` を使う。DBの試験には毎回ランダムな接尾辞を持つテーブルを作成し、自分で作成したテーブルだけを終了時に削除する。デモの試験は引き続きMotoを使う。実際の観測用DBとは分ける。

| 注目点 | 実装 | 試験 |
| --- | --- | --- |
| 情報源の登録・接続テスト、取得の停止と再開、出典別の集計 | [台帳](src/pjt03/administration/registry.py)・[運営画面](src/pjt03/entrypoints/sources.py) | [入力と取得の試験](tests/test_sources.py)・[画面操作](scripts/verify_sources.py) |
| 時刻の境界、正規化、XMLの拒否、許可した項目の照合、arXivの版識別・日別休配判定 | [RSSの解析](src/pjt03/collection/feed.py)・[日別の欠落判定](src/pjt03/collection/snapshot.py) | [T01・T11](tests/test_feed.py)・[arXiv形式の試験](tests/test_arxiv.py) |
| 実行権の競合、記事ごとの保存、中断後の復旧 | [トランザクション](src/pjt03/adapters/dynamo.py)・[保存処理](src/pjt03/collection/persistence.py) | [T01・T05](tests/test_progress.py) |
| 取得元の停止、再試行、次の定時取得を優先する条件 | [実行管理](src/pjt03/run_control/job.py)・[再試行](src/pjt03/run_control/policy.py) | [T05](tests/test_retry.py)・[追加の境界例](tests/test_edge_cases.py)・[版の変更と並行実行](tests/test_revision_recovery.py) |
| 費用予約・精算・日次上限と超過額の記録 | [費用管理](src/pjt03/run_control/costs.py) | [費用予約と精算](tests/test_costs.py) |
| 架空記事で3社の応答形式とエラー処理を検証 | [接続処理](src/pjt03/adapters/models.py)・[接続試験](src/pjt03/editorial/probe.py) | [送受信](tests/test_model_adapters.py)・[停止条件](tests/test_model_policy.py)・[精算](tests/test_model_probe.py) |
| 過去の論文を選定し、上位3件まで原稿と根拠を照合する | [選定と検査](src/pjt03/editorial/paper_pilot.py)・[専用関数](src/pjt03/entrypoints/paper_pilot.py) | [架空の10件による再現試験](tests/test_paper_pilot.py) |
| 用途・接続先を制限し、記事や例外の内容を出力しない | [共通設定](src/pjt03/common/config.py)・[実行入口](src/pjt03/entrypoints/collect.py) | [設定と例外](tests/test_boundaries.py) |
| 接続テストから観測への引き継ぎ、講座AWSの取得元・時刻・保存範囲 | [講座AWSの構成と停止方法](infra/terraform/README.md)・[収集関数](src/pjt03/entrypoints/collect.py) | [初回の待機](tests/test_observe_start.py)・[講座AWS用の模擬試験](tests/test_course_collect.py) |
| 最終成功枠、未起動、未取得、未解消の欠落を別々に数える | [稼働確認](src/pjt03/collection/monitor.py) | [14日間の模擬運転](tests/test_observation.py) |
| 観測した件数と要旨の保管状況を分ける | [日次レポート](infra/terraform/README.md#report)・[保管と消去](docs/detailed-design/02-database.md#materials) | [日次集計](tests/test_report.py)・[版の固定](tests/test_materials.py)・[期限と撤回](tests/test_cleanup_materials.py) |
| 観測と評価候補の切り替え | [取得制限の引き継ぎ](src/pjt03/collection/handover.py) | [T05・T11](tests/test_handover.py) |
| 同一発表の判定、選定、出典と生成結果の主張別照合、送信許可 | [編集処理](src/pjt03/editorial/workflow.py)・[主張の照合](src/pjt03/editorial/claims.py)・[送信許可](src/pjt03/editorial/permissions.py) | [T02・T04・T09](tests/test_editorial.py) |
| 版別の承認、掲載順、別事例の推薦 | [掲載](src/pjt03/delivery/edition.py)・[復習](src/pjt03/learning/practice.py) | [T03・T06・T08](tests/test_practice.py) |
| 模擬掲載、採点と推薦の組み合わせ、取り下げ | [デモ生成](src/pjt03/entrypoints/preview.py) | [出力と用途の検査](tests/test_preview.py) |

**2026年12月14日の検証記録**　Python 3.14.11で架空データを使い、次の結果を確認した。

| 確認方法 | 結果 |
| --- | --- |
| `make check`（Moto 5.2.7） | 678件成功。DynamoDB Local専用の同時書き込み試験1件をスキップ。 |
| `make check-local`（DynamoDB Local 3.3.2） | 同時書き込みを含む679件すべて成功。講座AWS用のテストは両方の実行でMotoと架空のRSSを使用。両環境でRuffと収集デモも通過。 |
| `make verify-sources`・`make verify-preview` | Chromeの幅320・390・830・1,024・1,392pxで、架空の情報源の管理、採点、復習、承認、修正依頼、取り下げを確認。外部への要求は0件。 |

実機での試読と学習効果の測定は未実施。

### 4. 定期実行の検証範囲

入口の `dispatch` は予定日時と、呼び出し元から渡した取得処理・取得元一覧を使う。イベントから接続先や用途を変更できない。1回の起動で全取得元が10分の処理時間を共有する。未取得の枠があれば次のGETから条件を付けず、範囲を確認する。条件を付けずに304を受けた場合は成功位置を進めない。実行中に版が変わったときは、[旧枠の終了と照合](docs/detailed-design/03-run-control.md#states)に従う。

[模擬運転](tests/test_observation.py)では2026年12月14〜27日の時計を15分ごとに進める。初回の取得に成功し、その後に変更がない場合の例で、1,344回の起動に対し、6時間ごとの取得元が56回、日次の2取得元が各14回、合計84回の模擬GETになる。待機中の確認をGETとして数えない。この試験結果は講座AWSでの連続運用の実績には含めない。

### 5. 情報源と利用範囲

**運営端末で設定を保存する場合**　`make sources` を実行し、ブラウザで `http://127.0.0.1:8765/` を開く。終了は Ctrl+C。表示名、公開RSS 2.0のURL、時刻、許可の根拠と確認日を入力する。下書き保存では通信しない。「接続テスト」は登録した外部サイトへ1回アクセスするため、利用条件の確認後だけ実行する。観測・評価対象になり得る記事は見出しを隠す。URLを変更すると旧IDの履歴が残り、新URLの利用条件は未確認に戻る。

設定はGit管理外の `config/sources.local.json` に保存する。同期フォルダに置く場合は同期先にも反映される。秘密情報は入力しない。接続結果と表示用の件数だけを設定に添える。[情報源別の集計](docs/detailed-design/09-web-admin.md#metrics)は公開記事の実績が入るまで未集計。ブラウザ操作の試験には `make verify-sources` を使う。通常の設定とは別の一時ファイルと架空応答で試す。

**収集を起動する場合**　有効化後に[代替観測の前提](docs/detailed-design/10-infrastructure.md#observation)がそろった環境で `make observe-once` が現在の取得枠を1回処理する。専用のDynamoDB Localと既存の観測テーブルが必要。定期実行の登録やAWSへの反映は行わない。

[初期設定](config/sources.json)は空。手元の設定変更はAWSに自動反映されない。[講座AWSの先行観測](infra/terraform/README.md)は、2026年12月14日から27日までの `cs.CL` だけを対象にする。毎日日本時間18時の取得枠を15分間隔で確認し、完了済みの枠では再取得しない。同じ取得元を手元で同時に稼働させない。

- 12月14日18時枠は講座AWSで受信149件・新規149件。初回は見出し・論文URL・告知日時・分野・版などを保存。要旨の保存は0件で、過去分を取り直さない。
- [架空のarXiv形式の試験](tests/test_arxiv.py)では、論文IDと出典、改訂、別分野での再掲、休配と欠落の判定を確認する。登録したRSSのホスト名で[解析規則](docs/detailed-design/04-collection.md#arxiv)を選ぶため、一般RSSにarXivの識別子が混ざっても他の記事を扱える。
- [arXivの利用条件](https://info.arxiv.org/help/api/tou.html)を確認したうえで、専用の保存許可を指定した場合のみ、同じ応答に含まれる要旨を観測表から分離する。比較終了・撤回・2027年2月12日0時（日本時間）のうち最も早い時点で利用を止める。論文本文・PDF・RSS全文の保存やAI送信は行わない。
- 通信を始める前に、利用条件、取得間隔、実行環境、対象期間を確認する。保存・生成・外部送信・配信の判断は[取得元の管理方針](docs/requirements.md#n01)に従い、別々に行う。
- 既存の一覧を順次更新するRSSと、日別の更新で項目が入れ替わるRSSを区別する。日別の試験では米国東部の配信日を使う。休配日の例外、発行元固有の書式は実取得前に検証する。

### 6. 実環境で確かめる項目

[原稿検査用の架空20例](tests/fixtures/news/checks.json)では、通過12件、数値不一致4件、判断見送り2件、書式不正2件が想定どおりになった。検査の境界を試すために件数を決めた例で、Bedrockの保留率や評価用20件の測定値には使わない。

選定内容、要約、独立した照合結果、設問は[固定応答](tests/fixtures/news/synthetic.json)。入力との照合、保留、順位、承認の版管理、採点、推薦はPythonで行う。静的な `make preview` の運営操作は模擬入力で、ブラウザには事前計算した結果と例題の正解も含まれる。日次Webの一般閲覧では正解を回答後に返す。実配信や試読実験には使わない。

通常のデモと `make model-probe` は固定応答と模擬費用を使う。[手動の接続試験](docs/detailed-design/10-infrastructure.md#model-probe)は自作した架空記事1件だけを扱う。観測・比較用の要旨は使わない。

2026年12月14日、講座AWSの[接続確認用Lambda](infra/editorial-check/README.md)から、GPT-6 LunaとGemini 4 Neonのモデル情報を取得した。両社ともHTTP 200でモデル名が一致した。実論文の推論は[別の関数](infra/paper-pilot/README.md)で行った。別途行った架空記事の試験では、手元から呼んだGeminiの原稿は形式検査に合格し、講座AWSのNova Liteの原稿は保留となった。[検証結果と未確認の範囲](docs/detailed-design/11-testing.md#auth-results)を参照。

今後は先行観測の継続性と欠落、実際の要旨の保存率・比較終了後の消去、実モデルによる関連判定・生成・検査の精度、承認履歴の運用と匿名集計の永続化、別端末からの通常閲覧・試読用WebとSlack送達を個別に検証する。

### 7. 評価手順を再現する（M-7）

リポジトリ直下で実行する。初回の開発環境構築後は、APIキーやAWS接続を使わずに試せる。

```sh
export UV_PROJECT_ENVIRONMENT="$HOME/.cache/pjt03/venv"
PYTHONPATH=src uv run --locked python -m pjt03.evaluation demo
uv run --locked python -m pytest -q tests/test_evaluation.py
```

デモは架空の観測14日分から比較用の6日分を決め、別の候補を最終評価40件と調整20件に分ける。結果は `mode=synthetic` と表示する。例えば、取得元が一部停止しても別の記事が定刻に届けば、システム成功率では失敗、承認込み配信率では成功となる。分母0の率や判定を保留した目標は `null` と表示する。

実測には[非公開JSONを使った抽出・採点手順](docs/detailed-design/08-trial-evaluation.md)を使う。承認前後の正確さ、誤り検知、設問、作業時間、費用、7日後の正答率の差などを記録から再計算する。架空の回答や稼働ログで確認したのは抽出と計算の再現性まで。受講生の学習効果、運営の時間短縮、14日間の稼働目標の達成は実測後に判断する。

### 8. ライセンスと利用条件（M-9）

本プロジェクトで作成したソースコードは [Apache License 2.0](LICENSE) で公開する。リポジトリには架空の試験データ、設定例、依存関係の定義を含める。実際の論文・教材、試読用の問題と正解、非公開の観測・評価記録、APIキー、依存パッケージを組み込んだLambda用ZIPは配布対象から外す。

| 区分 | 利用するものと確認先 |
| --- | --- |
| Python実行時の直接依存 | [Boto3](https://github.com/boto/boto3) は Apache-2.0、[defusedxml](https://github.com/tiran/defusedxml) は Python Software Foundation License v2。 |
| AWS SDKの間接依存 | botocore・s3transfer は Apache-2.0、jmespath・six・urllib3 は MIT。[python-dateutil](https://github.com/dateutil/dateutil) は同梱のBSD条項と、対象の寄与分に適用されるApache-2.0の記載を参照。 |
| 開発・試験 | [Moto](https://github.com/getmoto/moto) は Apache-2.0、[pytest](https://github.com/pytest-dev/pytest) と [Ruff](https://github.com/astral-sh/ruff) は MIT。ブラウザ試験の [Playwright](https://github.com/microsoft/playwright-python)、[DynamoDB Local](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/DynamoDBLocal.html)、環境構築用の [Terraform](https://github.com/hashicorp/terraform) と [AWS Provider](https://github.com/hashicorp/terraform-provider-aws) は別途取得し、使用版の条件を確認する。 |
| 外部API・クラウド | 生成・照合等には [OpenAI](https://openai.com/policies/)、[Gemini API](https://ai.google.dev/gemini-api/terms)、[Amazon Bedrockを含むAWS](https://aws.amazon.com/service-terms/) を利用する経路がある。契約、入力データの送信許可、保存条件、費用上限を実行前に確認する。講座のAWS環境は利用できる権限と期間の範囲で使う。 |
| 情報源 | [arXivのAPI利用条件と脚注1](https://info.arxiv.org/help/api/tou.html)に基づき、要旨を含む記述メタデータをCC0 1.0の対象として扱う。本文・PDFの権利は個別に扱い、記事には出典と要旨ページへのリンクを添える。AWSブログやOpenAI Newsは候補であり、RSSの公開だけで自動取得・保存・モデル入力・再配信の許可を判断しない。[取得元別の方針](docs/requirements.md#n01)を参照。 |

Pythonの依存関係は [pyproject.toml](pyproject.toml) と [uv.lock](uv.lock) を参照。上記のPythonライブラリのライセンス表記は開発環境の配布メタデータと同梱LICENSEに基づく。別環境やパッケージを同梱する配布物では、実際に含む全依存の版・著作権表示・ライセンス文・NOTICEの有無を確認する。
