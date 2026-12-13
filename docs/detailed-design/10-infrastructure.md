# 10 インフラ

対象 [F01](../requirements.md#f01)・[F05](../requirements.md#f05)・[N05](../requirements.md#n05)・[N06](../requirements.md#n06)　｜　基本設計 [02 構成](../basic-design.md#architecture)・[09 運用](../basic-design.md#operations)　｜　実装 `infra/terraform/`・`src/pjt03/entrypoints/`　｜　試験 [T05](../requirements.md#t05)・[T10](../requirements.md#t10)

<a name="deployment"></a>

## デプロイ方式と権限による分岐

**F01はTerraformでAWSの各サービスを直接構成し、収集用LambdaをZIPで配置する。** 第7回の演習と同じ手順で変更計画を確認できる。CloudFormationスタックの作成権限には依存しない。コンソールは設定の照合に使い、手作業の変更を残さない。

講座AWSの権限、リソースの利用期限、通信の可否は未確認。12月14〜20日に接続先と使える方式を確認し、[12月27日の判断](../requirements.md#checkpoints)に実測結果を残す。初回の `plan` だけでは作成・実行の成功と判定しない。

| 確認した権限と環境 | 採用する方式 |
| --- | --- |
| 必要なロールを講座から指定され、対象サービスに渡せる | `role_mode=existing`。指定済みの2ロールを参照し、信頼関係・許可範囲を確認する。権限は変更しない。 |
| 専用ロールの作成・ポリシー設定・引き渡しが許可される | `role_mode=managed`。下記の2ロールをTerraformで作成する。講座指定の制限を引き継ぐ。 |
| どちらも確認できない、または必要サービスが使用不可 | AWSへの適用を保留。架空RSSとDynamoDB Localで動作を確認し、講座AWSの未検証部分を分ける。O-5の実績にしない。 |

`role_mode` は必須、`enable_schedule=false` を初期値とする。講座指定のアカウントとリージョンを公開ファイルの外で指定し、実行先が一致しない場合は停止する。Terraformは1.10以上2未満を対象にし、プロバイダーの選択を[依存ロックファイル](https://developer.hashicorp.com/terraform/language/files/dependency-lock)に記録する。

[Terraformの状態と計画](https://developer.hashicorp.com/terraform/language/state/sensitive-data)は非公開で管理する。専用の非公開S3保存先を利用できる場合は[状態のロック](https://developer.hashicorp.com/terraform/language/backend/s3)を `use_lockfile=true` で有効にし、講義演習とは別のキーを使う。利用できない場合は[ローカルの保存先](https://developer.hashicorp.com/terraform/language/backend/local)を同期対象外に明示し、適用者を1人に限る。どちらも認証情報、状態、計画、実環境の変数、ZIP、作業キャッシュはGitに追加しない。

## 構成と権限

| 対象 | F01で使う設定 |
| --- | --- |
| 収集関数 | `pjt03-course-observe-collect`。ハンドラー `pjt03.entrypoints.collect.handler`、[01のPythonと設定](01-common.md)、メモリ256 MiB、[03の収集用タイムアウト](03-run-control.md)。関数URL・公開APIは作らない。 |
| 観測データ | [02の観測専用テーブル](02-database.md#purpose)。オンデマンド、`pk`・`sk` は文字列。GSIなし。 |
| Scheduler実行ロール | 信頼先 `scheduler.amazonaws.com`。[対象アカウントと専用スケジュールグループ](https://docs.aws.amazon.com/scheduler/latest/UserGuide/cross-service-confused-deputy-prevention.html)を条件とし、対象関数への `lambda:InvokeFunction` だけを許可する。 |
| Lambda実行ロール | 信頼先 [`lambda.amazonaws.com`](https://docs.aws.amazon.com/lambda/latest/dg/lambda-intro-execution-role.html)。対象テーブルへの `GetItem`、`Query`、`PutItem`、`UpdateItem`、`ConditionCheckItem` と対象ログへの書き込みだけ。 |
| 配置する主体 | 両ロールを対象サービスに渡す [`iam:PassRole`](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_use_passrole.html) と採用する構成の管理権限を確認する。実行ロールに配置権限を付与しない。 |

DynamoDBの権限は[トランザクション内の各操作](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis-iam.html)に合わせる。ロググループは配置時に作成し、関数側は当該グループの `logs:CreateLogStream` と `logs:PutLogEvents` に限定する。保持期間の初期値は30日。実行結果はDBにも残す。

**秘密情報**　F01の公開RSSに外部APIキーは使用しない。配置時は講座用の一時認証、実行時はロールを使う。後続機能のトークンは利用権限を確認した [AWS Secrets Manager](https://docs.aws.amazon.com/lambda/latest/dg/configuration-envvars.html) に保管し、対象関数には参照名だけを渡す。収集関数には秘密情報の参照・モデル呼び出し・記事投稿の権限を設けない。

<a name="schedule"></a>

## 起動時刻と取得枠

先行収集では、[EventBridge Scheduler](https://docs.aws.amazon.com/scheduler/latest/UserGuide/schedule-types.html)から1本の定期処理を起動する。新規取得と未完了枠の確認を同じ入口で振り分ける。時刻は `Asia/Tokyo`、配信時刻の分散は `OFF`。

| 項目 | 設計値 |
| --- | --- |
| 観測用の起動 | `cron(0,15,30,45 * 14-27 12 ? 2026)`。12月14日0時から27日23時45分まで。 |
| 新規取得 | `aws_jp` は0・6・12・18時、`aws_en` と `openai_news` は18時。許可済みの取得元に限る。 |
| その他の起動 | 元の枠の未起動・中断・一時失敗を確認。対象がなければ `NO_DUE_SLOT` で終了する。 |
| 再試行設定 | [Schedulerの配送](https://docs.aws.amazon.com/scheduler/latest/APIReference/API_RetryPolicy.html)と[Lambdaの非同期呼び出し](https://docs.aws.amazon.com/lambda/latest/api/API_PutFunctionEventInvokeConfig.html)は各 `MaximumRetryAttempts=0`、`MaximumEventAgeInSeconds=60`。HTTPクライアントの自動再送も無効。 |

スケジューラの入力は[予定日時](https://docs.aws.amazon.com/scheduler/latest/UserGuide/managing-schedule-context-attributes.html)だけ。実行先・用途・取得先URLは渡さない。

```json
{"scheduled_at": "<aws.scheduler.scheduled-time>"}
```

1. `handler(event, context) -> dict` は予定日時を検査する。欠落・不正は `INVALID_EVENT`。実際の到着日時で枠を作り直さない。
2. 取得元ごとに、予定日時以前で直近の新規取得枠を求める。有効化前・観測期間外の枠へ遡らない。有効化時刻は取得元別に記録し、それ以前は未観測とする。遅れて届いた過去枠の起動で、新しい枠の成功位置を巻き戻さない。
3. 例として6時15分の起動で6時の記録がなければ、6時枠で一度だけ開始する。すでに完了していれば送信しない。中断した場合は[03の手順](03-run-control.md#states)で引き継ぐ。次の取得枠に進むときは未解決の前枠を記録し、取得間隔を守る。
4. 18時は1回の取得結果を使う。観測用の関数は保存までで終了する。27日18時が最後の新規取得枠で、残りは同じ枠の完了確認だけに使う。28日以降の評価候補は別の用途・権限・テーブルで扱う。

14日間すべて有効なら予定起動は1日96回、計1,344回。日本語ブログの新規取得枠は56回、他の2取得元は各14回。起動回数、実際のHTTP要求数、再試行数を別々に記録して費用を試算する。朝の公開処理はこのスケジュールに含めない。

## 配置・検証・停止

| 段階 | 確認内容と合格条件 |
| --- | --- |
| 事前確認 | 講座用の認証を確認し、操作先・期限・費用条件を照合する。`terraform fmt -check`、`terraform init`、`terraform validate`、`terraform plan` で予定外の変更がないことを確認する。 |
| 初回配置 | 定期起動と実取得を無効にして配置。Lambdaの設定、実行ロール、ログ保存先、[許可項目](01-common.md#reasons)を照合する。架空データは実観測の集計に入れない。 |
| T05 設定照合 | `GetSchedule` と `GetFunctionEventInvokeConfig` で対象関数、時刻、再試行と期限を読み戻す。許可済みの取得元だけを登録し、実取得のスイッチと定期起動を有効にした後に同じ設定を再照合する。 |
| T10 稼働確認 | 予定日時→実行ID→保存枠を照合する。正常時に次の15分枠が追加送信しないこと、障害時に旧枠から再開し、監視に記録が残ることを確かめる。 |
| 引き継ぎ | 取得元ごとに稼働中の収集処理は一つに限定する。旧処理の停止を確認し、最終枠・成功位置・比較用URLハッシュ・未解決の欠落・次回取得可能時刻を引き継ぐ。移行先に保存済みの比較対象がなければ初回は条件なしで取得する。 |
| 後片付け | 保存が認められた記録の件数・復元を確認し、停止したスケジュールと不要なリソースを特定する。講座指定の共用資源は削除対象にしない。 |
