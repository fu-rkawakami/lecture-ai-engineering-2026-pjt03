# 10 インフラ

対象 [F01](../requirements.md#f01)・[F05](../requirements.md#f05)・[N05](../requirements.md#n05)・[N06](../requirements.md#n06)・[N07](../requirements.md#n07)　｜　基本設計 [02 構成](../basic-design.md#architecture)・[09 運用](../basic-design.md#operations)　｜　実装 `infra/terraform/`・`infra/preview/`・`src/pjt03/entrypoints/`　｜　試験 [T05](../requirements.md#t05)・[T10](../requirements.md#t10)

<a name="deployment"></a>

## デプロイ方式と権限による分岐

**F01はTerraformでAWSの各サービスを直接構成し、収集用LambdaをZIPで配置する。** 第7回の演習と同じ手順で変更計画を確認できる。CloudFormationスタックの作成権限には依存しない。コンソールは設定の照合に使い、手作業の変更を残さない。

**12月14日の確認結果**　講座AWSに [Terraform](../../infra/terraform/README.md) の `managed` 方式で観測専用の表・収集関数・ロール・ログ・定期起動を配置。A04の待機期限後に `cs.CL` の18時枠が18時45分に完了した。HTTP 200、受信・新規とも149件、未解消の欠落0件。初回は要旨を保存していない。日別の継続性・比較用の集合は[12月27日の判断](../requirements.md#checkpoints)で別途確認する。

| 確認した権限と環境 | 採用する方式 |
| --- | --- |
| 必要なロールを講座から指定され、対象サービスに渡せる | `role_mode=existing`。指定済みの2ロールを参照し、信頼関係・許可範囲を確認する。権限は変更しない。 |
| 専用ロールの作成・ポリシー設定・引き渡しが許可される | `role_mode=managed`。下記の2ロールをTerraformで作成する。講座指定の制限を引き継ぐ。 |
| どちらも確認できない、または必要サービスが使用不可 | AWSへの適用を保留。[代替観測](#observation)の条件を満たす場合はローカルで収集する。満たさなければ架空RSSで試験し、実観測は未確認とする。いずれもO-5の実績に含めない。 |

`role_mode` は必須、`enable_schedule=false` を初期値とする。講座指定のアカウントとリージョンを公開ファイルの外で指定し、実行先が一致しない場合は停止する。Terraformは[S3の状態ロックが正式提供された1.11](https://github.com/hashicorp/terraform/releases/tag/v1.11.0)を下限とし、`>= 1.11, < 2.0` を指定する。プロバイダーの選択を[依存ロックファイル](https://developer.hashicorp.com/terraform/language/files/dependency-lock)に記録する。

[Terraformの状態と計画](https://developer.hashicorp.com/terraform/language/state/sensitive-data)は非公開で管理する。専用の非公開S3保存先を利用できる場合は[状態のロック](https://developer.hashicorp.com/terraform/language/backend/s3)を `use_lockfile=true` で有効にし、講義演習とは別のキーを使う。利用できない場合は[ローカルの保存先](https://developer.hashicorp.com/terraform/language/backend/local)を同期対象外に明示し、適用者を1人に限る。どちらも認証情報、状態、計画、実環境の変数、ZIP、作業キャッシュはGitに追加しない。

初回の `terraform init` 前に[除外設定](../../.gitignore)を `git check-ignore` で確認する。保存する計画は拡張子を `.tfplan` にそろえ、`.terraform.lock.hcl` は差分を確認してGitで管理する。

## 構成と権限

| 対象 | F01で使う設定 |
| --- | --- |
| 収集関数 | `pjt03-course-observe-collect`。ハンドラー `pjt03.entrypoints.collect.handler`、[01のPythonと設定](01-common.md)、メモリ256 MiB、[03の収集用タイムアウト](03-run-control.md)。関数URL・公開APIは作らない。 |
| 観測データ | [02の観測専用テーブル](02-database.md#purpose)。オンデマンド、`pk`・`sk` は文字列。GSIなし。 |
| 比較資料を保存する場合のみ | [02の別表](02-database.md#materials)を非公開で用意。収集ロールにはこの表の `PutItem` だけを追加し、読み取りと期限管理・削除は別の権限に分ける。保存場所・削除手段を確保できない場合は資料保存を無効にする。 |
| Scheduler実行ロール | 信頼先 `scheduler.amazonaws.com`。[対象アカウントと専用スケジュールグループ](https://docs.aws.amazon.com/scheduler/latest/UserGuide/cross-service-confused-deputy-prevention.html)を条件とし、対象関数への `lambda:InvokeFunction` だけを許可する。 |
| Lambda実行ロール | 信頼先 [`lambda.amazonaws.com`](https://docs.aws.amazon.com/lambda/latest/dg/lambda-intro-execution-role.html)。対象テーブルへの `GetItem`、`Query`、`PutItem`、`UpdateItem`、`ConditionCheckItem` と対象ログへの書き込みだけ。 |
| 配置する主体 | 両ロールを対象サービスに渡す [`iam:PassRole`](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_use_passrole.html) と採用する構成の管理権限を確認する。実行ロールに配置権限を付与しない。 |

[要旨を保管する手順](../../infra/terraform/README.md)では、表の作成と保管許可の有効化を別の計画にする。期限後に残っている項目も読み出せないようにする。日次集計と消去処理は収集用Lambdaから分離し、運営端末でアカウントを照合してから実行する。

DynamoDBの権限は[トランザクション内の各操作](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis-iam.html)に合わせる。ロググループは配置時に作成し、関数側は当該グループの `logs:CreateLogStream` と `logs:PutLogEvents` に限定する。保持期間の初期値は30日。実行結果はDBにも残す。

**秘密情報**　F01の公開RSSに外部APIキーは使用しない。配置時は講座用の一時認証、実行時はロールを使う。後続機能のトークンは利用権限を確認した [AWS Secrets Manager](https://docs.aws.amazon.com/lambda/latest/dg/configuration-envvars.html) に保管し、対象関数には参照名だけを渡す。収集関数には秘密情報の参照・モデル呼び出し・記事投稿の権限を設けない。

<a name="material-cleanup"></a>

### 比較資料の消去前の確認

[消去用CLI](../../src/pjt03/entrypoints/cleanup_materials.py)は既定で件数だけを確認する。削除するには講座アカウント、許可ID、収集停止の明示が必要。比較の基準日を再現する時計は使わない。

| 理由 | 対象と追加条件 |
| --- | --- |
| `completed` | [終了記録](../../infra/terraform/README.md#completion)のアカウント・許可ID・照合完了を確認し、2月9日0時 ≦ 開始 ＜ 終了 ≦ 実時刻、かつ終了 ＜ 2月12日0時（日本時間）を満たすこと。記録なしの件数確認では該当件数を表示しても削除対象は0件。削除時は記録を読み直し、不正・未完了ならAWSに接続しない。 |
| `revoked` | 許可撤回時に当該許可の全件。比較の進捗は問わない。 |
| `expired` | 実時刻が各行の `expires_at` 以上のものだけ。未到達の行が残れば未完了。 |

`completed` で削除対象がある場合だけ、削除開始前に運営用の同一セッションで [GetSchedule](https://docs.aws.amazon.com/scheduler/latest/APIReference/API_GetSchedule.html) を実行する。所定のリージョン、アカウント、グループとスケジュールのARNを照合する。`DISABLED` または定期起動の `cron` で `EndDate` が観測終了境界（2026年12月28日0時、日本時間）以前の場合だけ許可する。確認できなければ `COLLECTOR_UNVERIFIED`、停止条件を満たさなければ `SCHEDULE_NOT_STOPPED` で止める。定期起動の確認だけでは手動実行や処理中の書き込みは判別できない。

専用表の各行を許可ID・期限・TTLの一致を条件に削除し、改めて件数を取る。終了記録のパス、アカウントID、資料本文は出力しない。

<a name="owner-stack"></a>

## 本人用プレビューの配置

[専用ルート](../../infra/preview/README.md)で管理し、観測・編集とは状態、IAM、関数を共有しない。実環境のアドレス、ユーザー識別子、認証情報、計画・状態をGitや同期領域へ入れない。

| 対象 | 設定と確認 |
| --- | --- |
| ログイン案内 | S3の公開を全面ブロック。[CloudFront OAC](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-restricting-access-to-s3.html)で当該配信からの3ファイルの読み取りだけを許可する。キャッシュと閲覧ログは無効。記事と設問は置かない。 |
| Cognito | 本人用プールは自己登録禁止。講座SSOとは独立した利用者を1名だけ招待する。認可コード方式、公開クライアント、戻り先は当該CloudFrontのHTTPSルートのみ。仮パスワードはCognitoが発行する。 |
| API | HTTP APIの許可元は当該CloudFrontのみ。読み取り経路にJWT認証を必須とし、[HTTP API v2の認証済み情報](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-develop-integrations-lambda.html)を参照する。CORSや配信URLを知っていることだけではアクセスを許可しない。 |
| Lambda | Python 3.14、128 MB、5秒。ZIPは専用ハンドラーと生成した架空の2画面だけ。ログ出力権限は専用グループに限定し7日で削除する。DB、秘密情報、モデル、Slackへの権限や定時起動は付けない。 |
| 緊急停止 | `owner_enabled=false` でCognito利用者を無効化し、Lambdaの許可IDも無効値にする。変更反映後に発行済みトークンでも新規取得を拒否する。既に端末に渡した内容を遠隔消去できるとはみなさない。 |

試読・通常閲覧や機械間認証の資源は含めない。実際の招待、署名付きトークンでの成功、別端末での確認は[模擬試験](11-testing.md#owner-test)と区別する。

<a name="api-access"></a>

## 外部APIに接続する前の確認

1. 講座の自分専用のアカウントと対象リージョンを確認する。演習中の共有ロールは最終課題に使わない。編集の実行ロールだけに[必要な鍵の取得](https://docs.aws.amazon.com/secretsmanager/latest/userguide/retrieving-secrets_lambda.html)を許す。収集・閲覧・公開・試読・通常CIは推論用の鍵を取得できない構成にする。
2. 読取権限のほか、編集関数のコード・設定、実行ロールの引き渡し、信頼関係と権限を変更できる主体を確認する。[シミュレーション](https://docs.aws.amazon.com/IAM/latest/UserGuide/access_policies_testing-policies.html)とダミー値での確認だけでは、他の利用者からの隔離を証明できない。未確認なら講座AWSに個人キーを配置しない。
3. 事業者ごとに専用プロジェクトとキーを使い、[OpenAIの上限](https://help.openai.com/en/articles/9186755-managing-projects-in-the-api-platform)と[Googleの支出制御](https://aistudio.google.com/docs/billing#project-spend-caps)の適用範囲、通知だけか、反映遅延を確認する。[日次上限](03-run-control.md#model-cost)を別途設定する。金額未設定のまま有料経路を起動しない。
4. 許可済みの環境で架空1件を通し、使用量、応答、失敗時の停止、料金区分、下表の設定を確認する。朝の経路ではモデルへの接続を遮断した状態で公開を試す。講座AWSでのNova Liteの接続確認とは別に記録する。

| 対象 | 必要な設定と確認資料 |
| --- | --- |
| 共通 | 毎回 `store=false` の新しい要求とし、前の会話・ツール・外部検索を使わない。応答の保存、キャッシュ、不正利用監視の保持条件を個別に確認する。契約や設定と台帳が合わなければ送信を止める。 |
| OpenAI Responses | `prompt_cache_options.mode=explicit`、明示的な書込位置を指定しない。[キャッシュ仕様](https://developers.openai.com/api/docs/guides/prompt-caching)と[データ管理](https://developers.openai.com/api/docs/guides/your-data)で確認する。標準の不正利用監視ログは原則最長30日を見込む。 |
| Gemini Interactions | 有効な請求設定の[有料サービス](https://aistudio.google.com/docs/terms#paid-services)に限定し、[Interaction保存](https://aistudio.google.com/docs/interactions-overview#data-storage-retention)を無効化する。特典適用後の自己負担額から料金区分を判定しない。 |
| Gemini 4のキャッシュ | 毎回 `cache_control={"mode":"off"}`。新しい書込の停止は[2027年1月12日から有効](https://aistudio.google.com/docs/caching#opt-out-cache-writes)。開始前は[最長12時間の保存](https://aistudio.google.com/docs/zdr)を見込む。既存分の読取とは区別する。書込が有効なら対象入力への1.25倍の単価を適用開始日から見積もりに含め、保持条件と上限を確認するまで止める。 |

<a name="editorial-check"></a>

### 講座AWSからの認証確認

[独立したTerraform構成](../../infra/editorial-check/README.md)と[専用関数](../../src/pjt03/entrypoints/editorial_check.py)を使い、同期呼び出し1回につき1社だけに接続する。受け付けるキーは `provider` だけ。送信先とモデルは固定し、呼び出し側から指定できない。

| provider | Secrets Managerの名前 | GET先と照合条件 |
| --- | --- | --- |
| `openai` | `pjt03-course-editorial/openai-api-key` | [OpenAI](https://developers.openai.com/api/reference/resources/models/methods/retrieve) の `/v1/models/gpt-6-luna` で `id` が `gpt-6-luna` |
| `google` | `pjt03-course-editorial/gemini-api-key` | [Google](https://ai.google.dev/api/models) の `/v1beta/models/gemini-4-neon` で `name` が `models/gemini-4-neon` |

- 既定の権限は専用ログストリームへの書き込みだけ。試験時に限り対象2件の完全なARN、[起動元の関数ARN](https://docs.aws.amazon.com/lambda/latest/dg/permissions-source-function-arn.html)、`AWSCURRENT`、期限を指定して読み取りを許可する。キーを環境変数、Terraform、応答、ログへ出さない。
- 不正環境は `CONFIG_INVALID`、入力違反は `INVALID_EVENT`。権限拒否は `SECRET_DENIED`、取得不能は `SECRET_UNAVAILABLE`、形式違反は `SECRET_INVALID` とし外部に送らない。
- HTTP 200かつモデル名一致だけを `OK` とする。200でも本文が65,536バイト超、解析不可、不一致なら `MODEL_UNVERIFIED`。他のステータスは `HTTP_ERROR`、通信例外は `REQUEST_FAILED`。結果コードと取得できたHTTPステータスだけを返す。再送、転送、別事業者への切り替え、推論台帳の停止解除をしない。

<a name="paper-stack"></a>

### 実論文の試運転用リソース

[独立したTerraform構成](../../infra/paper-pilot/README.md)で、専用の手動Lambdaとロール、インラインポリシー、DynamoDB、7日間のログ、非同期再試行を0にする設定を管理する。予定起動と関数URLは設けない。Lambdaは256 MB、720秒。鍵の参照は既定で無効。実測時だけ編集用2件の現行版に限定し、呼び出し元の関数と期限を指定する。手動実行のたびに[費用台帳の条件](03-run-control.md#paper-budget)を確認する。

論文は同期要求で渡し、出力は手元の非公開領域に保存する。テンプレートやZIPには入れない。終了後は期限の設定を外し、IAMの読み戻しと残りの差分を確認する。費用台帳は未精算分と重複起動の照合に残す。

<a name="model-probe"></a>

### 架空記事1件の接続確認

`make model-probe` は3社の[担当工程](05-editorial.md#probe)を固定応答とMotoで再現する。出力の `simulated` は全行で `true`。端末にキーがあってもモデルを呼ばない。

**手動で実接続するとき**　1回に1社だけ選ぶ。通常のCIや収集用Lambdaからは起動しない。リポジトリ直下で次の順に準備する。

1. 同期対象外のディスクを使うDynamoDB Localを `127.0.0.1:8000` に限定して起動する。再起動しても同じ台帳を参照できるようにする。試験用のインメモリDBとは分離する。
2. `PJT03_ENV=local`、`PJT03_PURPOSE=dev`、`PJT03_DDB_ENDPOINT=http://127.0.0.1:8000` を環境に設定し、RSS取得・観測・要旨保存用の設定は外す。初回だけ `PYTHONPATH=src uv run --locked python -m pjt03.entrypoints.model_probe --init-ledger` で表を作成する。既存の表は置き換えない。
3. 日次上限 `PJT03_DAILY_LIMIT_MICRO_USD` を正の整数で指定する。3社で日次上限を共有し、当日中は変更できない。事業者に対応する認証だけをプロセスへ渡す。Bedrockは講座の自分用SSOプロファイルと `us-east-1` を使う。
4. `PYTHONPATH=src uv run --locked python -m pjt03.entrypoints.model_probe --live PROVIDER` の `PROVIDER` を `openai`、`google`、`bedrock` のいずれかに置き換える。HTTPの自動再送、リダイレクト追従、別の事業者への切り替えはしない。保留や費用未確定も終了コード1となる。自動で再実行せず、[台帳](02-database.md#probe-cost)と照合する。

| 事業者 | 入力の予約数 | 出力の上限 | 予約額（マイクロ米ドル） |
| --- | ---: | ---: | ---: |
| [OpenAI](https://developers.openai.com/api/docs/pricing) | 8,192 | 4,096 | 2,868 |
| [Google](https://aistudio.google.com/docs/pricing#gemini-4-neon) | 8,192 | 4,096 | 86,016 |
| [Amazon Bedrock](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonBedrock/current/us-east-1/index.json) | 8,192 | 1,024 | 738 |

2026年12月14日の単価で、推論を出力に含めた試験用の予約額。入力は固定した資料と指示文のUTF-8合計を8,192バイト以内に制限し、余裕を持って8,192トークン分を予約する。実測の入力数や事業者の請求上限とは区別する。

<a name="observation"></a>

## 代替観測と稼働確認

`make sources` は[運営端末の設定画面](09-web-admin.md#registry)だけを起動する。個別の接続テスト以外でRSSを要求しない。定期実行の登録、AWSへの反映、DBの作成は行わない。

`make observe-once` は運営が明示的に起動したときだけ、その時点の1回分を処理する。`PJT03_ENV=local`、`PJT03_PURPOSE=observe`、`PJT03_DDB_ENDPOINT=http://127.0.0.1:8000`、`PJT03_LOCAL_OBSERVE=true`、`PJT03_FETCH_ENABLED=true` をすべて要求する。専用の既存テーブル `pjt03-local-observe`（文字列キー `pk`・`sk`）を使う。実行中の取得先ごとに許可版を照合する。講座AWSで同じ取得元が動いている間は代替観測を開始しない。

1. **起動前**　講座AWSを優先する。利用が間に合わない場合だけ、取得元ごとにAWS側の起動がないことを確認し、[ローカル観測用の設定](01-common.md)を明示する。拒否された取得元を別経路で試さない。試験・実観測のDBファイルは別々の `-dbPath` に置き、どちらもGitとクラウド同期の対象外にする。
2. **ローカル実行**　同じ予定日時を使い、同じ入口で[取得枠](#schedule)を判定する。許可済みRSSと端末内のDynamoDB Localだけに接続する。AWSへの自動切替、モデル・投稿・通知の呼び出しは禁止。端末休止中の枠を成功にしない。
3. **12月14〜27日、毎朝7時15分（日本時間）**　担当者が取得元別の `last_success_slot`・`last_success_at`、未取得枠数、未確認区間、停止状態を調べる。A04で有効にした時刻表から直近予定を求める。`cs.CL` は前日18時枠の[日次集計](04-collection.md#daily-report)を確認する。有効化前・初回予定前は区別する。枠の遅れや記録なしは当日中に原因と復旧状況を記入する。個別記事は表示しない。
4. **切替・終了**　引き継ぎ時と27日18時までの最後の設定枠の処理終了後にも同じ確認を行う。ローカルのまま終了した場合も、定期起動を停止し実取得を無効にする。未解決分は成功扱いにしない。

<a name="schedule"></a>

## 起動時刻と取得枠

先行収集では、[EventBridge Scheduler](https://docs.aws.amazon.com/scheduler/latest/UserGuide/schedule-types.html)から1本の定期処理を起動する。新規取得と未完了枠の確認を同じ入口で振り分ける。時刻は `Asia/Tokyo`、配信時刻の分散は `OFF`。

| 項目 | 設計値 |
| --- | --- |
| 観測用の起動 | `cron(0,15,30,45 * 14-27 12 ? 2026)`。12月14日0時から27日23時45分まで。 |
| 新規取得 | 有効な取得元の `hours_jst` で指定する。初期案は日本語ブログが0・6・12・18時、英語ブログとOpenAI Newsが18時。 |
| その他の起動 | 元の枠の未起動・中断・一時失敗を確認。対象がなければ `NO_DUE_SLOT` で終了する。 |
| 再試行設定 | [Schedulerの配送](https://docs.aws.amazon.com/scheduler/latest/APIReference/API_RetryPolicy.html)と[Lambdaの非同期呼び出し](https://docs.aws.amazon.com/lambda/latest/api/API_PutFunctionEventInvokeConfig.html)は各 `MaximumRetryAttempts=0`、`MaximumEventAgeInSeconds=60`。HTTPクライアントの自動再送も無効。 |

講座AWSのスケジューラの入力は[予定日時](https://docs.aws.amazon.com/scheduler/latest/UserGuide/managing-schedule-context-attributes.html)だけ。実行先・用途・取得先URLは渡さない。

```json
{"scheduled_at": "<aws.scheduler.scheduled-time>"}
```

1. 配置時の入口 `handler(event, context) -> dict` から `dispatch(event, service, sources)` を呼ぶ設計。手元で実装した `dispatch` が予定日時を検査する。欠落・不正は `INVALID_EVENT`。実際の到着日時で枠を作り直さない。
2. 取得元ごとに、予定日時以前で直近の新規取得枠を求める。有効化前・観測期間外の枠へ遡らない。有効化時刻は取得元別に記録し、それ以前は未観測とする。遅れて届いた過去枠の起動で、新しい枠の成功位置を巻き戻さない。
3. 例として6時15分の起動で6時の記録がなければ、6時枠で一度だけ開始する。すでに完了していれば送信しない。中断した場合は[03の手順](03-run-control.md#states)で引き継ぐ。次の取得枠に進むときは未解決の前枠を記録し、取得間隔を守る。
4. 18時は1回の取得結果を使う。観測用の関数は保存までで終了する。最初の新規枠は14日0時以降、最後は27日18時以前の設定時刻とする。残りは最後の枠の完了確認に使う。例えば10・18・21時を指定しても27日21時に新規枠を作らない。28日0時以降は旧枠で新たに取得しない。28日以降の評価候補は別の用途・権限・テーブルで扱う。

初期案の3件を14日間すべて有効にした場合の予定起動は1日96回、計1,344回。日本語ブログの新規取得枠は56回、他の2取得元は各14回。起動回数、実際のHTTP要求数、再試行数を別々に記録して費用を試算する。朝の公開処理はこのスケジュールに含めない。

## 配置・検証・停止

| 段階 | 確認内容と合格条件 |
| --- | --- |
| 事前確認 | 講座用の認証を確認し、操作先・期限・費用条件を照合する。`terraform fmt -check`、`terraform init`、`terraform validate`、`terraform plan` で予定外の変更がないことを確認する。 |
| 初回配置 | 定期起動と実取得を無効にして配置。Lambdaの設定、実行ロール、ログ保存先、[許可項目](01-common.md#reasons)を照合する。架空データは実観測の集計に入れない。 |
| T05 設定照合 | `GetSchedule` と `GetFunctionEventInvokeConfig` で対象関数、時刻、再試行と期限を読み戻す。許可済みの取得元だけを登録し、実取得のスイッチと定期起動を有効にした後に同じ設定を再照合する。 |
| T10 稼働確認 | 予定日時→実行ID→保存枠を照合する。正常時に次の15分枠が追加送信しないこと、障害時に旧枠から再開し、監視に記録が残ることを確かめる。 |
| 引き継ぎ | 旧処理を停止し、稼働を取得元ごとに一つに限定する。同じ用途では確定済みの枠・記事・比較記録を許可範囲で移し、件数とハッシュを照合する。未完了の試行と固定入力の保存位置も引き継ぐ。用途変更時は記事を混ぜず、取得元の停止状態・待機期限を維持する。移行先に比較対象がなければ初回は条件なしで取得する。 |
| 後片付け | 保存が認められた記録の件数・復元を確認し、停止したスケジュールと不要なリソースを特定する。講座指定の共用資源は削除対象にしない。 |
