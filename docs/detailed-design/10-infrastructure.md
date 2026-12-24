# 10 インフラ

対象 [F01](../requirements.md#f01)・[F05](../requirements.md#f05)・[N05](../requirements.md#n05)・[N06](../requirements.md#n06)・[N07](../requirements.md#n07)　｜　基本設計 [02 構成](../basic-design.md#architecture)・[09 運用](../basic-design.md#operations)　｜　実装 `infra/operations/`・`infra/terraform/`・`infra/preview/`・`src/pjt03/entrypoints/`　｜　試験 [T05](../requirements.md#t05)・[T10](../requirements.md#t10)

<a name="deployment"></a>

## デプロイ方式と権限による分岐

[通常配信](#web-stack)はAWSで実行する。先行観測、評価候補の収集、本人用デモと通常配信はそれぞれ別のTerraform構成とし、状態ファイルを共有しない。

<a name="course-layer"></a>

### 非公開の教材インデックスを使う場合

- 配布物は課題内だけで使用する。再配布、Git管理、Webへの同梱、通常のビルドや共有キャッシュへの持ち込みを禁止する。利用前に担当者が収録回、対象コース、配布元の版、アクセスできる主体、選定APIの学習利用無効設定、期限と費用を確認する。確認の記録は非公開で保管する。
- [運用構成](../../infra/operations/runtime.tf)の `course_index_layer_arn` は空を既定とする。利用時は講座AWSの同一アカウント・us-east-1の非公開レイヤー `pjt03-course-index` の版番号付きARNを指定する。Terraformは教材の作成・公開を行わない。別アカウントや共有先の権限がないことは担当者が別途点検する。取り付け先は `job` だけで、`PJT03_COURSE_INDEX=enabled` も同じ関数に限定する。
- `/opt/pjt03-course/` に `index.sqlite` と `policy.private.json` を置く。後者は `purpose="PJT03"`、`private=true`、`provider="openai"`、`training_disabled=true`、`course`（コースのslug）、`lectures`（講義slugから整数1〜8への一対一対応）、`sha256`（ファイルの小文字16進ダイジェスト）、`until`（タイムゾーン付きISO日時）を必須とする。フラグだけでは実際の権限や提供者側設定を証明できない。
- **期限前の解除**　期限までにARNを空に戻して反映し、`job` のレイヤーと環境変数が外れたことを読み戻す。利用終了時は不要な関数版・教材レイヤー版・作業用コピーも削除する。有効にしたまま期限を過ぎた場合は[選定を保留](05-editorial.md#course-index)する。利用撤回時も直ちに停止し、取り外しの確認後に教材なしで再開する。

**先行観測のF01**　TerraformでAWSの各サービスを直接構成し、収集用LambdaをZIPで配置する。 第7回の演習と同じ手順で変更計画を確認できる。CloudFormationスタックの作成権限には依存しない。コンソールは設定の照合に使い、手作業の変更を残さない。

**12月14日の確認結果**　講座AWSに [Terraform](../../infra/terraform/README.md) の `managed` 方式で観測専用の表・収集関数・ロール・ログ・定期起動を配置。A04の待機期限後に `cs.CL` の18時枠が18時45分に完了した。HTTP 200、受信・新規とも149件、未解消の欠落0件。初回は要旨を保存していない。日別の継続性・比較用の集合は[12月27日の判断](../requirements.md#checkpoints)で別途確認する。

| 確認した権限と環境 | 採用する方式 |
| --- | --- |
| 必要なロールを講座から指定され、対象サービスに渡せる | `role_mode=existing`。指定済みの2ロールを参照し、信頼関係・許可範囲を確認する。権限は変更しない。 |
| 専用ロールの作成・ポリシー設定・引き渡しが許可される | `role_mode=managed`。下記の2ロールをTerraformで作成する。講座指定の制限を引き継ぐ。 |
| どちらも確認できない、または必要サービスが使用不可 | AWSへの適用を保留。[代替観測](#observation)の条件を満たす場合はローカルで収集する。満たさなければ架空RSSで試験し、実観測は未確認とする。いずれもO-5の実績に含めない。 |

先行観測では `role_mode` は必須、`enable_schedule=false` を初期値とする。講座指定のアカウントとリージョンを公開ファイルの外で指定し、実行先が一致しない場合は停止する。Terraformは[S3の状態ロックが正式提供された1.11](https://github.com/hashicorp/terraform/releases/tag/v1.11.0)を下限とし、`>= 1.11, < 2.0` を指定する。プロバイダーの選択を[依存ロックファイル](https://developer.hashicorp.com/terraform/language/files/dependency-lock)に記録する。

[Terraformの状態と計画](https://developer.hashicorp.com/terraform/language/state/sensitive-data)は非公開で管理する。専用の非公開S3保存先を利用できる場合は[状態のロック](https://developer.hashicorp.com/terraform/language/backend/s3)を `use_lockfile=true` で有効にし、講義演習とは別のキーを使う。利用できない場合は[ローカルの保存先](https://developer.hashicorp.com/terraform/language/backend/local)を同期対象外に明示し、適用者を1人に限る。どちらも認証情報、状態、計画、実環境の変数、ZIP、作業キャッシュはGitに追加しない。

初回の `terraform init` 前に[除外設定](../../.gitignore)を `git check-ignore` で確認する。保存する計画は拡張子を `.tfplan` にそろえ、`.terraform.lock.hcl` は差分を確認してGitで管理する。

## 先行観測の構成と権限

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

<a name="intake-watch"></a>

### 先行観測の監視と評価候補への移行

[収集・監視用のビルド](../../scripts/build_intake.py)では、評価候補の収集に号の欠落検査と先行運転の期間定義を含める。監視用のZIPには収集処理を含めない。[配布物の起動試験](../../tests/test_lambda_bundles.py)では、収集・監視・論文検証の各ZIPを展開し、リポジトリのソースを検索パスから外してハンドラーを読み込む。依存ライブラリもZIPに同梱したものだけを使う。

| 処理 | 権限と判定 |
| --- | --- |
| [先行観測の監視](../../infra/observation-watch/README.md) | 収集と別のSchedulerとLambdaで観測表の状態・件数を読み、CloudWatch Logsに対象枠と判定を残す。毎日18時15分と翌朝7時15分の監視後に日次報告と照合する。最終判定は12月28日7時15分。初回の要旨0件は正常。 |
| [評価候補の初期化](../../infra/candidate/README.md) | 12月28日0時13分以降、運営が観測終了・停止理由・比較群と除外対象を確認する。候補表の `SETUP / READY` と `INBOX#cs.CL / STATE` を一括で新規作成する。取得元の待機期限を引き継ぎ、観測の要旨と実行履歴は移さない。 |
| [評価候補の収集](../../src/pjt03/entrypoints/candidate.py) | 候補表の2区画だけを読み、取得と保存の前に許可を再確認する。書き込みは `INBOX#cs.CL` のみ。12月28日〜1月24日分と翌0時台の最終補完を扱う。対象期間の延長・許可更新は講座AWS版に含めない。 |

12月15日、講座AWSで監視を有効にし、初回枠を `OK` と照合した。監視ロールは指定取得元の集計属性の読み取りと専用ログへの書き込みに限定する。監視に外部通知や再取得を任せない。評価候補用の環境は別のTerraform状態に分けて停止配置済み。許可ファイルを設定せず、定期起動とLambdaの両方で停止を確認した。

<a name="material-cleanup"></a>

### 比較資料の消去前の確認

[消去用CLI](../../src/pjt03/entrypoints/cleanup_materials.py)は既定で件数だけを確認する。削除するには講座アカウント、許可ID、収集停止の明示が必要。比較の基準日を再現する時計は使わない。

| 理由 | 対象と追加条件 |
| --- | --- |
| `completed` | [終了記録](../../infra/terraform/README.md#completion)のアカウント・許可ID・照合完了を確認し、2月9日0時 ≦ 開始 ＜ 終了 ≦ 実時刻、かつ終了 ＜ 2月12日0時（日本時間）を満たすこと。記録なしの件数確認では該当件数を表示しても削除対象は0件。削除時は記録を読み直し、不正・未完了ならAWSに接続しない。 |
| `revoked` | 許可撤回時に当該許可の全件。比較の進捗は問わない。 |
| `expired` | 実時刻が各行の `expires_at` 以上のものだけ。未到達の行が残れば未完了。 |

撤回時はスケジュールを無効にし、収集用Lambdaの取得を無効にするか要旨保存の設定を取り除く。更新の成功後、最終変更から13分以上空け、実行中の書き込みが終わったことを確認する。撤回の削除では件数が0でも、GetScheduleとGetFunctionConfigurationで停止・対象・設定・経過時間を照合する。確認できない間は利用・再起動を禁止し、運営へ連絡して書き込み権限を停止、残件を再確認する。確認後に消去処理を再実行する。環境変数や取得応答は出力しない。

`completed` で削除対象がある場合は、削除開始前に運営用の同一セッションで [GetSchedule](https://docs.aws.amazon.com/scheduler/latest/APIReference/API_GetSchedule.html) を実行する。所定のリージョン、アカウント、グループとスケジュールのARNを照合する。`DISABLED` または定期起動の `cron` で `EndDate` が観測終了境界（2026年12月28日0時、日本時間）以前の場合だけ許可する。確認できなければ `COLLECTOR_UNVERIFIED`、停止条件を満たさなければ `SCHEDULE_NOT_STOPPED` で止める。定期起動の確認だけでは手動実行や処理中の書き込みは判別できない。

専用表の各行を許可ID・期限・TTLの一致を条件に削除し、改めて件数を取る。終了記録のパス、アカウントID、資料本文は出力しない。

<a name="owner-journal"></a>

## 本人限定のAIE Journal（日次デモ）

[専用構成と停止手順](../../infra/journal/README.md)に従う。旧静的プレビューと通常配信の構成から独立させる。HTTP APIの既定経路ではログイン画面と静的ファイル、公開クライアント設定を返す。API GatewayからLambdaへの許可は[既定経路のARN](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-troubleshooting-lambda.html)とメソッド付きの経路を分ける。`/api/{proxy+}` はCognitoのJWTと `openid` を必須とし、Lambdaも発行者・クライアント・トークン用途・本人の識別子を照合する。

日次Lambdaは固定の架空RSSを読み、通常と同じ判定関数を固定応答で実行する。模擬承認を行えるのはこの架空データの処理だけ。実行日の区画に模擬時刻で2日分を記録し、両方の掲載を確認してから参照先を切り替える。Web用ロールの書き込みは操作ID用の区画だけ。採点時に操作IDのハッシュで1件を条件付き削除し、日付・期限・版を検査する。別リクエストで同じ操作を使うと409。回答そのものは保存しない。

<a name="discovery"></a>

## 通常配信を4経路へ拡張するときの配置条件

[検索1回の検証環境](../../infra/search-once/)は通常配信・先行運転・停止検証と別に管理する。定期起動は設定しない。手動実行者が当日の残額を確認し、専用関数は専用台帳に実行権を記録してから専用キーだけを読む。成否不明時も再送しない。候補は掲載処理に渡さない。

定期検索の出力上限を変更するときは、対象用途の停止・失効、許可期限、旧 `SearchPolicy.fingerprint` を照合し、`SETUP/READY` の版が一致する場合に `web_search` だけを更新する。取得計画の再登録は行わず、既存の出典許可、予約済み要求、過去の利用記録を維持する。新設定が一致するまでは新しい検索を実行しない。

[経路ID](04-collection.md#discovery)ごとの有効フラグを用途別の設定で持つ。現行のarXiv用許可で他経路を起動しない。追加経路を初めて有効化する前に、接続先と取得方法、許可版、期限、事業者別の予算、ログの許可項目、[試験結果](11-testing.md#discovery)を確認する。公開一覧のためにHubの個人トークンを配布しない。

**停止検証**　[専用構成](../../infra/discovery-check/)は朝夜の2関数に個別の実行ロール、インラインポリシー、保持1日のログを割り当てる。定期起動やAPI経路は作らない。予約済み同時実行数0、`CHECK_ONLY=true`、`LIVE_ENABLED=false` を読み戻す。検証用ロールは自分のログへの書き込みのみ。実データや鍵を利用しない。

**通常運転用の設定**　[通常配信用の構成](../../infra/operations/)で夜の `job` と朝の `morning` を分ける。朝の関数は必要な区画だけを読み、実行記録、記事、配信号、掲載確認、監視にだけ書き込む。通常配信の朝の関数は7時15分以降、停止中も `NEWS` 内の期限切れの審査資料を消去する。台帳全体の期限管理とレコード削除は夜側が担当する。朝のロールに推論・検索用の秘密情報の取得権限や編集関数の起動権限を付与しない。検索用の鍵は日次の取得・編集関数に限定し、検索専用キーの支出上限とアプリ内の合算予約を併用する。定時・再開の起動先と権限を読み戻し、朝の検索回数が0件であることを検証する。現行の構成に鍵を追加するだけでは有効化しない。

通常配信への切替は運営が対象と費用を確認した後に行う。[14日間の通常配信の運転評価](../requirements.md#api-cost)は4経路を計画し、開始前に経路の構成を固定する。停止時は該当経路からの取得と未承認の編集を止め、出典の利用許可が失効した場合は承認済み・公開済みの版にも既存の失効処理を適用する。先行運転の起動時刻や停止期限は変更しない。

<a name="web-stack"></a>

## 通常配信と試読のAWS構成（現行実装）

**2026年12月15日配置済み・通常配信は停止中**　[配置と停止の手順](../../infra/operations/README.md)で `infra/operations` だけを対象とする。Terraformの構文検証とモック試験は、AWS上での稼働実績に含めない。[ログイン画面への遷移](11-testing.md#operations-test)を確認した。本人限定の先行運転ではログイン後の承認と翌朝の掲載を確認した。受講生向け通常配信の運転実績とは分ける。定期実行に手元のWebサーバー、常駐処理、ローカル設定ファイルは不要。

同じ配信基盤を使う。実効期限から12月の本人限定許可（`early`）と読者向け許可（`daily`）を判別する。許可の登録と有効化は別に必要。予行（`rehearsal`）と評価候補（`candidate`）の処理はこの構成で起動しない。12月27日までの[本人用デモ](#owner-journal)は架空記事のまま運転し、停止日を変更しない。既存のデモ・観測・評価向けの表、認証情報、実行記録を転用しない。

<a name="early"></a>

### 12月の本人限定期間

12月18日分の収集から [検索許可と監視の設定](../../infra/operations/README.md#early) を追加する。独立した Scheduler と `bootstrap.watch` は収集開始の15分後（12月19日以降は16時15分、通常配信は18時15分）に初回起動、翌朝7時15分に掲載・Web照合、7時18分に既存の監視記録を確認する。対象の表から必要な属性だけを読み、異常は理由コードと関数エラーに残す。再送・再起動・外部通知は行わない。監視自体の未起動は予定時刻とログの突合で確認する。

[専用の配置手順](../../infra/operations/README.md#early)で `PURPOSE=early`、`TABLE=pjt03-course-operations-early` を3関数に設定する。日時と取得先は [early.py](../../src/pjt03/daily/early.py) に固定する。ブラウザから用途を変更できない。

| 処理 | 条件と記録 |
| --- | --- |
| 初期化 | 対象は `arxiv_cs_ir`、許可版は `arxiv-cs-ir-early-v1`。開発用10件の除外を照合し、`SETUP/READY`、`CONTROL/PERMISSION`、`INBOX#cs.IR/STATE` を一括登録してから有効化する。 |
| 起動（日本時間） | 12月19日から16時〜17時45分は15分おき、18時〜翌6時は毎時03・18・33・48分。18時以降は比較用の観測の起動から3分ずらす。新規取得は26日中まで。日付変更後は保存済みの処理だけ再開する。7時・7時05分・7時10分に掲載を確認し、7時15分に再確認。27日午後の起動では新規処理をしない。 |
| 認証・権限 | 本人認証を[運営画面](09-web-admin.md#early)と閲覧に適用。旧表は運営APIの `DEV_PREVIEW` の取得と保存だけ。秘密情報は12月16日14時30分以降、期限内のジョブだけが現行版を取得できる。 |
| 期限 | 取得ページは翌6時45分、生成キャッシュと審査用の根拠は7時15分に利用終了。[本人限定の繰り越し](06-delivery.md#one-more-day)対象の審査用根拠のみ最大24時間延長。期限後の起動で削除・伏せ字化する。12月28日0時にAPI・定時運転・秘密情報の読み取りを止め、記事・審査・判断のTTLは遅くとも同時刻に設定する。物理削除には時間差がある。 |
| 引き継ぎ | [除外用の書き出し](../../src/pjt03/daily/export.py)は `early_development` で成功した取得の `RUN#` から版を外したURLだけを返す。12月28日以降も除外IDを保持し、[比較群の確定時](08-trial-evaluation.md)に開発分へ自動追加する。提出後の集計確認が終わったら消去する。運転結果は2月の指標と分ける。 |

### 配置単位と認証

[ビルド](../../scripts/build_operations.py)では `NEXT_PUBLIC_PJT03_OPERATIONS=1` のNext.js静的出力とPythonコードを同じZIPにまとめる。API Gateway HTTP APIの同じオリジンから配信する。Cognitoの自己登録を無効にし、招待された本人の `sub`、試読登録、通常の `readers` グループを順に判定する。[公開経路](../../infra/operations/api.tf)と[実行権限](../../infra/operations/runtime.tf)を分け、APIは `private, no-store` とする。

| Lambda | 入口と権限 |
| --- | --- |
| `web` | ログイン画面・静的資産・公開クライアント設定だけを認証前に配信する。JWTで保護した閲覧・試読APIは用途を再確認し、操作ID、匿名集計、試読進捗の区画だけに書き込む。 |
| `admin` | `/api/admin/` 以下の運営APIでJWTと運営者の `sub` を照合。運営者未設定時は管理操作不可。試読者・読者の登録と別に管理する。 |
| `job` | 収集・編集に必要な秘密情報を取得する。先行運転では朝の掲載・署名付きGETによる照合も担当する。Web・運営APIの実行ロールは鍵を取得できない。 |
| `morning` | 通常配信だけに置く。朝の掲載・署名付きGETによる照合と審査資料の消去を担当し、モデル用の鍵を取得しない。 |

[起動先の定義](../../infra/operations/schedule.tf)に従い、どの期間も[共通の配信表](02-database.md#delivery-grants)を使う。12月のWebロールには `OWNER_PRODUCTS` に限った期限付きの `GetItem` を加える。読者向けの処理は `DAILY#` 付きのキーに制限する。読者向けの関数には全表走査を許可しない。文字列キーは `pk`・`sk`、TTL属性は `expires_at`。配信・承認、試読、運転記録は別区画に保存する。ログ保持は7日。鍵、原稿、試読の回答、認証情報をログに含めない。実際の復習用プロフィールのオンライン認可、ブラウザを使った自動監視、Slack通知はこの構成の実績に含めない。

運転期限で `job` の通常のDB権限も失効する。[消去手順](../../infra/operations/README.md#cleanup)は `enabled=false` と期限以降の `cleanup_start` で1時間のみ有効になる。12月の旧形式の判断記録は、記事を消した後でも専用表の走査で探せる。期限前の許可撤回と期限後の消去の両方で、`job` の `Scan` は `Select=SPECIFIC_ATTRIBUTES` を必須とし、IAMと[消去処理](../../src/pjt03/daily/retention.py)で取得属性を `pk`・`sk`・`revision` に限定する。判断理由は存在と版を更新条件にして除去する。通常運転用は `DAILY#` 内の指定区画に限定し走査しない。

<a name="operations-setup"></a>

### 初期化と有効化

1. Terraformは `enabled=false` で配置。運営者を登録して `owner_sub` を設定する。別の取得経路が同時に動かないこと、前回の取得状態、課金・外部送信・掲載の許可と期限を確かめる。
2. [運営画面](09-web-admin.md)で次の3ファイルを選択する。初期化は1回だけ。受信した [設定](../../src/pjt03/operations/runtime.py) から `SETUP/READY`、`CONTROL/PERMISSION`、`INBOX#cs.CL/STATE` を一括で登録し、一時停止状態にする。

| 入力 | 検査 |
| --- | --- |
| 利用許可 `permit` | [日次許可の項目](#daily-local)のうち `local_web` を除き、AWS掲載を別途許可した場合のみ `aws_web: true` を指定する。用途は `daily`、取得元は `arxiv_cs_cl`。キー昇順・余分な空白なし・日本語をエスケープしないUTF-8の正規化JSONで340,000バイト以内。 |
| 前回の取得状態 `prior` | `active` と `blocked` は確認済みの false。`next_allowed_at` と `retry_at` は非負のUnixミリ秒で、遅い方を引き継ぐ。状態が不明なら登録しない。 |
| 除外記録 `exclusions` | 開発・比較・評価・予行の原記録を入力し、版を除いたURLから再計算した集合を許可の `excluded_event_ids` と照合する。 |

3. 既存の2件の秘密情報のARNと期限を指定し、`enabled=true` で再計画・反映する。運営画面で開始するときにも許可の版・期限と設定の版を再確認する。情報源一覧の変更だけでは実取得先や外部送信先を変更できない。
4. 日本時間で15分ごとと7時5分・10分に起動。予定時刻から3分未満の起動を受け付け、`SCHEDULED` に同じ枠の記録があれば二重起動を抑止する。非同期再試行は両層とも0回、保持は60秒。[日次処理](../../src/pjt03/daily/jobs.py)で2月7〜20日の18時以降に編集し、翌6時45分に承認を締め、7時から承認済みの記事を掲載する。
5. [掲載確認](../../src/pjt03/operations/probe.py)では `/api/probe/news` と個別記事をIAM署名付きで照会する。専用ロールを検証し、一覧・当日検索・詳細をDynamoDBから組み立てた期待値と照合する。7時15分の監視と、実端末の画面確認は別々に記録する。
6. 一時停止とTerraformの `enabled=false` を併用する。利用許可と構成期限のうち早い方で日次データの利用を止める。期限後は消去時間帯を設定し、[空イベントによる消去手順](../../infra/operations/README.md)で削除件数と再実行時の残件を照合する。試読の記録と日次の資料は別々に終了処理を行う。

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
| Geminiのキャッシュ | 毎回 `cache_control={"mode":"off"}`。新しい書込の停止は[2027年1月12日から有効](https://aistudio.google.com/docs/caching#opt-out-cache-writes)。開始前は[最長12時間の保存](https://aistudio.google.com/docs/zdr)を見込む。既存分の読取とは区別する。書込が有効なら対象入力への1.25倍の単価を適用開始日から見積もりに含め、保持条件と上限を確認するまで止める。 |

<a name="editorial-check"></a>

### 講座AWSからの認証確認

[独立したTerraform構成](../../infra/editorial-check/README.md)と[専用関数](../../src/pjt03/entrypoints/editorial_check.py)を使い、同期呼び出し1回につき1社だけに接続する。受け付けるキーは `provider` だけ。送信先とモデルは固定し、呼び出し側から指定できない。

| provider | Secrets Managerの名前 | GET先と照合条件 |
| --- | --- | --- |
| `openai` | `pjt03-course-editorial/openai-api-key` | [OpenAI](https://developers.openai.com/api/reference/resources/models/methods/retrieve) の `/v1/models/gpt-6-luna` で `id` が `gpt-6-luna` |
| `google` | `pjt03-course-editorial/gemini-api-key` | [Google](https://ai.google.dev/api/models) の `/v1beta/models/gemini-helium` で `name` が `models/gemini-helium` |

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
| [Google](https://aistudio.google.com/docs/pricing#gemini-helium) | 8,192 | 4,096 | 43,008 |
| [Amazon Bedrock](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonBedrock/current/us-east-1/index.json) | 8,192 | 1,024 | 738 |

試験用の予約額は推論を出力に含めて算出した。Googleは2026年12月19日に確認したHeliumの単価、OpenAIとAmazon Bedrockは同月14日に確認した単価を使う。入力は固定した資料と指示文のUTF-8合計を8,192バイト以内に制限し、余裕を持って8,192トークン分を予約する。実測の入力数や事業者の請求上限とは区別する。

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

[運用版ZIPの試験](../../tests/test_operations_bundle.py)では架空の講義一覧を使って [配布用ZIP](../../scripts/build_journal.py) を組み立て、展開先から各工程の指示文を読み出す。公開記録用の `record-brief.txt` と `record-article.txt` を両方含める。検証用の指示文と架空記事は配布しない。

| 段階 | 確認内容と合格条件 |
| --- | --- |
| 事前確認 | 講座用の認証を確認し、操作先・期限・費用条件を照合する。`terraform fmt -check`、`terraform init`、`terraform validate`、`terraform plan` で予定外の変更がないことを確認する。 |
| 初回配置 | 定期起動と実取得を無効にして配置。Lambdaの設定、実行ロール、ログ保存先、[許可項目](01-common.md#reasons)を照合する。架空データは実観測の集計に入れない。 |
| T05 設定照合 | `GetSchedule` と `GetFunctionEventInvokeConfig` で対象関数、時刻、再試行と期限を読み戻す。許可済みの取得元だけを登録し、実取得のスイッチと定期起動を有効にした後に同じ設定を再照合する。 |
| T10 稼働確認 | 予定日時→実行ID→保存枠を照合する。正常時に次の15分枠が追加送信しないこと、障害時に旧枠から再開し、監視に記録が残ることを確かめる。 |
| 引き継ぎ | 旧処理を停止し、稼働を取得元ごとに一つに限定する。同じ用途では確定済みの枠・記事・比較記録を許可範囲で移し、件数とハッシュを照合する。未完了の試行と固定入力の保存位置も引き継ぐ。用途変更時は記事を混ぜず、取得元の停止状態・待機期限を維持する。移行先に比較対象がなければ初回は条件なしで取得する。 |
| 後片付け | 保存が認められた記録の件数・復元を確認し、停止したスケジュールと不要なリソースを特定する。講座指定の共用資源は削除対象にしない。 |

<a name="daily-local"></a>

## 端末内での再現試験・代替運転と評価候補の隔離

以下のコマンドは端末内の検証・代替経路に限る。[AWSの通常配信](#web-stack)では、この端末用の `init`・`schedule`・`serve` を実行しない。利用許可・前回状態・除外記録の形式は[初期化の差分](#operations-setup)も参照する。

対象　M-1〜M-8、F01〜F05、N01〜N07　｜　実装　[日次処理](../../src/pjt03/daily/)　｜　試験　[模擬結合](../../tests/test_daily_cycle.py)・[停止条件](../../tests/test_daily_guards.py)

架空データでの確認は [README](../../README.md) の `make daily-demo` で完結する。以下は別途運用を許可した場合の手順。既存AWS観測や開発用の手動Lambdaとは連動しない。自動では有効にならない。

### 初期化と用途の固定

1. Python 3.14 と uv を準備する。DynamoDB Local を専用の非同期フォルダに永続化し、127.0.0.1 だけで待ち受ける。開発端末のほかの利用者もDBに接続できるため、専用端末に限定する。テスト用のインメモリDBを本番の保存に使わない。
2. 運営が取得元の許諾、取得条件、最小間隔、既存収集の停止と待機状態、実行期間を確認する。以下の設定ファイルはリポジトリ外に置く。運転中の編集は停止扱い。失効・撤回前に別用途へ転用しない。
3. `init` は空の専用表を新設し、既存の停止・待機だけを引き継ぐ。既存表の上書きは行わない。前の取得が成否不明の場合や停止中は新たな取得を拒否する。

```sh
export PYTHONPATH="$PWD/src" UV_PROJECT_ENVIRONMENT="$HOME/.cache/pjt03/venv"
mkdir -p "$HOME/.local/share/pjt03/db"
docker run -d --name pjt03-news-local -p 127.0.0.1:8000:8000 \
  -v "$HOME/.local/share/pjt03/db:/home/dynamodblocal/data" \
  amazon/dynamodb-local@sha256:6ada631ec7aa5fc83446855eb17233e3dad184fec47477e8140c6c569cfe0c86 -jar DynamoDBLocal.jar -sharedDb -dbPath ./data -disableTelemetry
```

`prior.json` は前の運転の `blocked`・`active`（停止・未解決の要求があるか、各真偽値）、`next_allowed_at`・`retry_at`（次回可能時刻・待機期限、Unixミリ秒、制約なしは0）の4項目。未確認の値を0や偽で埋めない。

[許可ファイル](../../src/pjt03/daily/policy.py) は次の項目だけを持つJSONオブジェクト。確認した値を入力し、APIキーは含めない。

| 用途 | 項目と型 |
| --- | --- |
| 共通 | `policy_id` は審査記録ID、`purpose` は daily、rehearsal、candidate のいずれか、`source` は arxiv_cs_cl、`basis` は [arXivの利用条件](https://info.arxiv.org/help/api/tou.html) のURL、`expires_at` は時差付きISO日時。取得とメタデータ保存を許可した場合のみ `fetch` と `metadata` は true。 |
| 共通 | `excluded_event_ids` は開発・観測・比較・評価のうち別用途で使った出来事のSHA-256配列。版なしの論文URLと文字列 source を [実装](../../src/pjt03/daily/harvest.py) の順で符号化し、改訂を含めて除く。除外台帳の完全性は運営が確認する。 |
| candidateだけ | `extended` は真偽値。通常は false。1月24日までで標本不足の場合だけ再審査する。モデル入力・要旨保存の設定は受け付けない。 |
| daily・rehearsal | `retain_abstract`（確認時までの要旨保管）、`openai_paid`・`google_paid`（各社への有料送信）、`local_web`（要約・解説の掲載）を個別に審査し、すべて true の場合のみ動く。`limit_micro_usd` は日ごとの正の整数。100万で1米ドル。任意の `banned` は除外語の配列で、各1〜80文字。 |

### 開始前の照合

`PRIVATE` はリポジトリ外の専用ディレクトリとする。下記の `records-candidate.json` は[観測終了後に作る比較群](08-trial-evaluation.md#ledger-input)の出力。手動で作る場合は `development` と `comparison` に原記録の `canonical_url` を持つオブジェクトの配列を入れる。比較群が空なら `compare` のハッシュと0群の記録も必要になる。予行はさらに `evaluation` に評価候補の全行、通常配信は加えて `rehearsal` に予行で取得したURLの一覧を指定する。予行未実施時は空配列。運営が原記録との過不足を確認する。

```sh
uv run --locked python -m pjt03.daily exclusions candidate --records "$PRIVATE/records-candidate.json" --out "$PRIVATE/exclusions.json"
```

この操作はオフライン。出力の `excluded_event_ids` を許可ファイルに指定する。`init` と `renew` は版なしURLから再計算し、一致しなければ拒否する。比較群の `excluded_ids` は別の計算で得た値なので転記しない。

| 用途 | 専用表と許可の期限（日本時間） |
| --- | --- |
| candidate | 1月25日0時から1時間の補完と、その後24時間の書き出し猶予を確保する。通常は1月26日1時以降、延長時は2月2日1時以降。 |
| rehearsal | 2月2日〜6日18時の予行。2月7日8時以降、同日18時までに失効。終了時に `export rehearsal` で除外用URLだけを書き出し、撤回と消去を確認する。 |
| daily | 2月7日〜20日18時の14回と各翌朝の公開。記録の書き出しを考慮し2月23日0時以降まで有効な許可が必要。 |

上記は開始条件。運営の許可を自動延長しない。継続許可が得られない場合は未実施として記録する。

### 実行

`PRIVATE` は上記ファイルのあるリポジトリ外の絶対パスとする。用途ごとに別のファイルを使う。次の例は評価候補の収集。実際のRSSへ接続する。終了時は Ctrl+C。通常は12月28日〜1月24日の18時に1日1回、最後の18時以後を補うため翌0時にも期間内の公開分だけを照会する。RSSに残っていない項目は復元できない。

```sh
uv run --locked python -m pjt03.daily init candidate --records "$PRIVATE/records-candidate.json" --policy "$PRIVATE/candidate.json" --prior "$PRIVATE/prior.json"
uv run --locked python -m pjt03.daily schedule candidate --policy "$PRIVATE/candidate.json"
uv run --locked python -m pjt03.daily export candidate --policy "$PRIVATE/candidate.json" --out "$PRIVATE/candidates.json"
```

出力は[抽出用のひな形](08-trial-evaluation.md)。比較と開発の実績を補い、延長時は下記の `renew` で同じ台帳を引き継ぐ。

端末内で通常配信を再現する場合、最初の対象は2027年2月7日18時。端末内の定期処理だけに秘密管理機能から環境変数 `PJT03_OPENAI_KEY` と `PJT03_GEMINI_KEY` を渡す。コマンドやファイルにはキーを書かない。運営画面は別のターミナルから鍵なしで起動し、`http://127.0.0.1:8765/admin` で審査する。ユーザー名は admin、起動時のパスワードはASCII英数字16文字以上。事前に[Next.jsをビルド](../../README.md#local-reader)する。`serve daily` と `serve rehearsal` は同時に受講生用の `http://127.0.0.1:8767/` を開設する。静的出力がない場合やポートが使用中の場合は停止する。運営側も受講生側も外部に転送しない。

```sh
uv run --locked python -m pjt03.daily init daily --records "$PRIVATE/records-daily.json" --policy "$PRIVATE/daily.json" --prior "$PRIVATE/prior-daily.json"
uv run --locked python -m pjt03.daily schedule daily --policy "$PRIVATE/daily.json"
# 別のターミナルでも PYTHONPATH と UV_PROJECT_ENVIRONMENT、PRIVATE を設定
uv run --locked python -m pjt03.daily serve daily --policy "$PRIVATE/daily.json"
uv run --locked python -m pjt03.daily status daily --policy "$PRIVATE/daily.json"
```

- 端末の時刻を日本時間に変換する。18時から翌6時台まで15分ごとに起動し、6時45分以降の新規生成は禁止。朝7時までに `serve daily` を起動し、7時15分の再確認が終わるまで動かしておく。ブラウザを閉じてもよい。7時・5分後・10分後に未完了の掲載と[HTTP照合](06-delivery.md#local-check)を進める。`status daily` の `web_checks` と `monitoring` で配信確認と再確認を区別する。端末のスリープやプロセス停止中は実行されない。外部からのHTTP監視・Slack通知はこの経路に含まない。
- `tick` は現在時刻の処理を1回だけ実行する。再起動後も保存した枠と版を使う。モデルの応答不明は予約を残して保留し、請求上限・認証エラーは該当経路を停止する。取得失敗、処理保留、鮮度超過、承認待ち、掲載済みを別に判定する。
- `pjt03-local-news-{purpose}` の `SETUP/READY` で許可版を固定。`INBOX#cs.CL` の RUN・ITEM は取得枠と確定済み資料、NIGHT は配信日別進捗、CACHE は要求別の再開用応答、REVIEW は保留・除外等、NEWS は出来事ID別の審査・公開状態、DECISION は版別操作、ISSUE は配信日別の掲載順、MONITOR は照合結果を保持する。費用は PROBE_DAY で呼出日別に管理する。
- 要旨は許可期限と翌7時15分（本人限定の繰り越し対象はその24時間後）の早い方まで。審査終了後は要旨を除き、照合ハッシュと確認済みの版を使う。DynamoDB Local の消去は次の起動時に走る。許可を撤回するときは定期処理とWebを停止し、対象用途を指定して `uv run --locked python -m pjt03.daily revoke daily --confirm-delete` を実行する。候補は daily を candidate に変更。対象表の資料と記事・応答を削除し、監査行の自由記述を除く。再実行時の処理数0を確認し、書き出し済みの資料も別途消去する。停止・費用の記録は残す。

### 台帳を維持したままの許可更新と復旧

1. 定期処理とWebを止める。`status` の許可版 `grant`、取得状態、未精算、事業者の停止と待機期限、日別の費用を記録する。旧許可が有効な8時以上17時未満に行う。
2. 新しい許可で過去の候補を継続利用できることを確認し、別名のファイルを作る。候補の母集団を延長するときは除外集合を固定し、1月25日の夕方までに更新する。取得処理中、未精算あり、使用開始済みの当日上限の変更、過去版への差し戻しは拒否する。
3. `PREVIOUS` に旧 `grant` を設定し、次のコマンドを使う。候補収集では引継ぎが認められた版を記録する。通常配信・予行は新しい版の原稿だけを表示する。旧許可が撤回された場合は新しい許可で再利用せず、停止と消去を優先する。

```sh
uv run --locked python -m pjt03.daily renew candidate --previous "$PREVIOUS" --policy "$PRIVATE/extended.json" --records "$PRIVATE/records-candidate.json"
uv run --locked python -m pjt03.daily status candidate --policy "$PRIVATE/extended.json"
```

照合は定期処理を停止し、外部の証跡と台帳を確認した運営が行う。例は通常配信。取得元の停止解除は対象用途に置き換える。

```sh
uv run --locked python -m pjt03.daily resolve daily --receipt "$PRIVATE/receipt.json"
```

非公開JSONには操作を示す `action`、対象行の整数 `revision`、確認記録のSHA-256を小文字64桁で表す `evidence` と次表の項目を入れる。ハッシュは記録への参照で、証跡の内容は人が検証する。処理は照合記録を残し、再送も公開も行わない。

| action | 追加項目と条件 |
| --- | --- |
| resume | `target` は source、openai、google。前の取得が成否不明で引き継いだ停止を含め、原因、許可、再試行の可否を再確認する。取得中や該当する未精算があれば解除しない。解除後も待機期限は保持する。 |
| no_charge / charged | `status` の pending から `day`（配信日）と `attempt`（TRYのキー）を指定。予約から13分経過し実行権が切れた後、請求なしが確認できたときだけ no_charge を選ぶ。請求ありは charged とし `usage` に inputs、visible、thinking、cache_read、cache_write の各整数を指定する。単価を確定できない場合やキャッシュ課金がある場合は未精算を維持する。 |
| hide | `id` は取り下げ対象のNEWSのキー。運営画面または台帳上の最新の版を指定する。許可ファイルを開けないときにも承認済み・掲載済みの記事と設問を一緒に止められる。 |

予算不足は翌日0時以降、一時的な429は事業者の待機指定と15分刻みの起動時刻の両方を満たしてから再判定する。成否不明の要求が残れば翌日も同じ出来事の同じ工程を再送しない。6時45分以降の生成を禁止し、処理を再開できなかった日は未完了を記録する。夜間の試算と最大予約額の累計は `status` の nights にマイクロ米ドルで出す。

## 本人用の手動運転と日次処理の共用

12月の本人用環境で、検証レコードは `SIM#<32桁の実行ID>#<区分>` に分離する。閲覧用ロールに追加する読み取り・条件確認は SETUP、CONTROL、NEWS、ISSUE、OP、STATS、書き込みは OP と STATS の PutItem に限定する。既存の期限と対象表を維持する。仮想時刻での消去判定と実時刻での保存期限を分け、期限を過ぎたデータは物理削除を待たずに利用を止める。

配備前後に運転状態の版と内容が同じことを確認する。切替は[手動運転](09-web-admin.md#manual-day)の開始処理で別途行う。定時起動は検証の時計や記録を参照しない。
