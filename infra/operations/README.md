# AIE Journal 通常配信のAWS構成

講座AWSの米国東部（バージニア北部）に、2026年12月15日に配置した。運営はブラウザで記事と設問を確認し、承認する。開発端末を起動し続ける必要はない。

**2026年12月17日時点（終了済み）**　[12月の本人限定許可](#early)で3スケジュールが有効。収集は16〜26日、承認済み記事の掲載は17〜27日朝、終了は28日0時（日本時間）。受講生の閲覧・試読・配信は停止中。

[共通の配信表](../../docs/detailed-design/02-database.md#delivery-grants)で本人限定（`early`）と読者向け（`daily`）の区画を分ける。読者向けの許可は未登録で、12月は初期化しない。旧表は `DEV_PREVIEW` 専用。架空記事の本人用デモ、先行観測、評価候補、開発試験は別環境で扱う。

[関数ごとの認証と権限](../../docs/detailed-design/10-infrastructure.md#配置単位と認証)に沿って、次の境界を確認する。

- `web` は記事と設問をJWT認証後に返し、書き込みは操作・集計・試読進捗の区画に限る。`admin` は `/api/admin/` 以下でJWTと本人の `sub` を照合する。
- `job` は収集・編集を担当し、編集用2件と、明示的に許可した場合のみ検索用1件のシークレットの現行版を参照する。先行運転では掲載も担当し、独立した `watch` が実行記録を読む。
- 通常配信の `morning` は承認済みの記事を掲載し、IAM署名付きの `GET /api/probe/news` と個別記事を照合する。DynamoDBの書き込み先は `SCHEDULED`、`NEWS`、`ISSUE`、`WEB_CHECK`、`MONITOR` に限定し、`Query` は `NEWS` のみ許可する。全件走査と費用台帳へのアクセスは許可せず、シークレットの取得とLambdaの直接起動は明示的に拒否する。

通常配信の関数分離は[構成](runtime.tf)と[模擬試験](guard.tftest.hcl)で確認した。講座AWSへの反映と実際の権限・起動先の確認は未実施。

## CloudWatch Logs Insights で原因を絞る

[保存クエリ](insights.tf)は初期状態では作成しない。`TF_VAR_save_log_queries=true` で計画し、追加が対象のクエリだけで、既存の関数・権限・運転設定が変わらないことを確認する。保存だけでは検索は走らない。運営者が既存の閲覧権限で `us-east-1` の Logs Insights から `pjt03-course-operations/` 配下を選び、予定の前後15分に絞って手動実行する。走査量に応じた課金があるので自動更新は使わない。

| 名前 | 対象 | 結果の読み方 |
| --- | --- | --- |
| `fetch` | job | 情報源・状態・理由別の試行数と所要時間の95パーセンタイル。再試行も各1件に数える |
| `failures` | job と、構成にあれば morning | 処理中に記録できた例外の件数。タイムアウトや起動漏れは別に調べる |
| `duration` | job | LambdaのREPORT単位の実行回数、所要時間の95パーセンタイルと最大値 |
| `delivery` | watch の構成時のみ | 監視の予定時刻・段階・理由別の件数。同じ予定の重複は別の予定として数えない |

結果が空なら、対象日時、ロググループ、保持期間（7日）、JSON項目の自動検出、Lambdaの起動回数を確認する。監視自体が未起動なら監視ログも出ない。正常終了は台帳の `SCHEDULED` と照合する。手動端末の記録や推論費用は対象外。保存クエリはアクセス制限にならない。生ログや識別子を共有しない。

## 通常配信の開始前・期限前の点検

[専用Lambda](preflight.py)が日次の設定行だけを確認する。[Terraform](preflight.tf)の `deadline_check` は既定で `null`。この場合は点検資源を作らない。本人用の手動運転、旧12月の運転、配信監視とは独立している。

1. 運営者が点検の許可期間と担当者を確認する。登録した通常配信の許可期限を正本と照合し、UTCの分境界（秒は00）で指定する。丸めて合わせない。通常配信で必要な保管期間の下限から配備期限までに収まらない場合は使わない。
2. リポジトリ直下で `python3 -m zipfile -c "$WORK/preflight.zip" infra/operations/preflight.py` を実行し、ZIP直下にこの1ファイルだけがあり、読み取り可能な権限（0644）であることを確認する。LambdaのPython 3.14同梱SDKを使う。既存のジョブZIPは流用しない。
3. 既存の非公開の変数ファイルに下の例を適用する。期限とZIPの場所は照合済みの値に置き換える。`start` は通常収集開始の24時間前、`h72`・`h24`・`h1` は指定期限の72・24・1時間前。読み取りを許可した予定だけを選ぶ。消去作業とは併用しない。
4. 初回の計画が点検専用資源の追加だけであること、既存の配備版・権限・期限に差がないことを確認する。暗号鍵の権限追加を要する場合や、他のアラームに影響する場合は中断する。無効時はスケジュール停止・DB読取権限なし。実環境の有効化は別途判断する。
5. 有効化する場合は過去の予定を除き、最初の予定より10分以上前に、**点検の中だけ** `enabled = true` にする。配信側の `enabled` と連動しない。再計画時は経過した枠を外す。緊急停止時は点検側も `enabled = false` にする。経過済み・10分以内の枠によって配信停止の計画が妨げられるのを防ぐ。点検を止めるときも点検側の `enabled` を明示的にfalseにし、起動停止とDB権限解除を確認する。

```hcl
deadline_check = {
  zip_path = "/path/to/preflight.zip"
  until    = "2027-02-22T15:00:00Z"
  slots    = ["start", "h72", "h24", "h1"]
  enabled  = false
}
```

各予定はUTCで1回、再試行なし。IAMは予定ごとに3分間、`DAILY#SETUP` の指定属性への GetItem に限定する。IAMの制約は区画単位で、ソートキー `READY` はコードで固定する。アプリログは点検名・検証済み予定時刻・固定の理由だけを出す。Lambdaの基盤ログは別に出る。

運営者は**予定の10分後まで**に専用ロググループの `check=daily_preflight` と予定を突き合わせる。重複は同じ予定として数え、失敗が1回でもあれば確認する。欠測は起動回数とSchedulerのエラーを調べ、未確認のまま扱う。外部通知はない。

- `READY_MATCH` は日次設定行の目的・許可識別子の形式・期限一致・停止や取消の印がないことだけを示す。別の停止記録、個別資料の保存期限、未精算・再送禁止・生成履歴は従来どおり手動で照合する。送信や掲載の許可には使わない。
- `PAUSED`・`REVOKED` は停止・取消を維持する。`MISSING`・`INVALID`・`DEADLINE_MISMATCH`・`UNVERIFIED` は正本と権限・時刻を再確認する。点検による書き込み、再送、期限延長はない。

## 本人限定の製品ニュース（12月17日反映）

本人用の4経路運転では、日次処理の `TF_VAR_zip_path`、Web・管理APIの `TF_VAR_owner_zip_path`、監視の `TF_VAR_watch_zip_path` にそれぞれ検証済みZIPを指定する。状態ファイルと同じ非公開の場所で管理し、再計画時にも各機能の現行版を指定する。費用表示だけを更新するときはWeb・管理APIの2関数だけが変わることを確認する。講座環境では `PutMetricAlarm` が拒否されるため `TF_VAR_watch_alarm=false` で運転し、ログとLambdaのErrorsを確認する。外部への通知先は登録しない。

[製品ニュース特集](../../docs/detailed-design/09-web-admin.md#products)の登録は本人だけが扱う配信表の12月区画が対象。既存の許可を照合し、`products.batch` の出力だけを `Store.commit` の新規登録条件と `active_grant` を付けて保存する。実入力・出力をリポジトリ、配信ZIP、ログに含めない。登録はHTTPから行えない。

## 配置状況と再開時の確認

2026年12月15日に専用の37リソースを作成し、本人を招待した。Web用・運営用の2関数に運営者の識別子を設定した。通常配信での保護されたAPIの利用期限の上限は2027年3月1日正午（日本時間）。期限後も静的なログイン案内やAWSリソースは残るため、廃止は別途行う。

通常配信用の許可は未登録。12月に有効にしたのは以下の先行運転のみ。更新時は初回と同じ状態ファイルを使い、現在の運営者の `TF_VAR_owner_sub` と期限を引き継ぐ。再作成や意図しない運営者の解除が計画に出たら適用を中断する。

<a name="early"></a>

## 12月の本人限定運転

**運転は終了した。** 現行のコードでは、12月の構成（`PURPOSE=early`）の定時運転と配信監視は起動してもDBに接続せず、収集・送信・掲載・消去を行わない。本人用の手動運転は別の経路を使う。

以下は当時の手順。「原稿」で出典と原稿を照合し、設問があれば内容と正解も確認する。掲載時刻は次のように異なる（日本時間）。

- **日次原稿**　論文・製品ニュースとも、配信日6時45分までに承認すると朝7時の掲載候補になる。
- **製品特集**　記事と設問を承認すると、すぐに本人用の記事一覧に掲載される。

公開範囲は「設定」、日次処理の有効状態は「運転実績」で確認する。停止中は「原稿」を含む各タブに警告が出る。

12月18日から26日の収集分は `TF_VAR_owner_discovery=true`、`TF_VAR_search_enabled=true` と検索専用の `TF_VAR_search_secret_arn` を使用する。元の許可・期間・事業者別費用上限を変えず、運転用の `SETUP/READY` にだけ [configure](../../src/pjt03/operations/discovery.py) で追加3経路の設定を登録する。登録前に既存設定がないことを確認し、版が一致する場合だけ書き込む。適用後に `discovery_plan` と各関数の権限を照合する。既存の一次資料の許可を上書きしない。

- 12月19日以降は16時に取得を始める。平日の cs.IR が空なら17時、18時03分の順に再確認する。確定済みの検索は繰り返さない。
- 16時以降に「情報源」を開く。同じ発表をまとめて選び、利用条件を確認したら18時より前に原稿作成を許可する。掲載は「原稿」で別途承認する。発見だけで製品発表をAIに送らない。
- 独立監視で16時15分に初回起動、翌朝7時15分に掲載とWeb照合、7時18分に監視記録を確認する。監視用ログで `check=delivery_watch` の予定時刻と理由を確認する。監視自体が未起動ならエラー数には出ない。
- 停止時は一時停止した上で定時運転を無効にし、編集と検索の鍵への権限解除、定時3件と監視2件の停止を確認する。

[先行運転の時刻と保存期限](../../docs/detailed-design/10-infrastructure.md#early)を各関数とSchedulerで照合する。以下の初回配置・招待・通常配信の初期化手順はこの期間には実施しない。

1. 既存の状態ファイル、本人の識別子、ビルドしたZIP、許可済みの編集用2件と検索専用1件のシークレットARNを使う。`TF_VAR_until=2026-12-27T15:00:00Z`、`TF_VAR_enabled=true` で計画し、本人の変更、既存表の削除・置換がないことを確認する。適用後はジョブの秘密情報取得権限の開始・終了、4関数の用途、起動時刻・期限、専用表のTTLを読み戻す。
   12月19日以降の `evening`・`ticks`・`catchup` の時刻は[起動先の定義](schedule.tf)と上記の先行運転の時刻表を照合する。既に過ぎた開始日時を再指定すると更新できないため、Scheduler の開始日時は省略する。処理開始はジョブが判定し、12月16日14時30分からの秘密情報の参照許可と終了期限は維持する。時刻は日本時間。
2. 初回は [runtime.install](../../src/pjt03/operations/runtime.py) に `permit`・`prior`・`exclusions` を渡す。新規取得元の初期値は停止・実行中とも偽、両待機時刻は0。除外は開発分の `canonical_url` から構築する。登録内容を読み戻し、初回だけ `runtime.toggle` で版1を有効にする。既存の停止を上書きしない。
3. 運営画面で新着の承認と運転状況を確認する。「AI評価」→「未点検」で過去分も含めて見送りの妥当性を確認する。点検結果は変更できず、掲載には影響しない。
4. 中断時は画面で停止し、必要なら 実効期限 を維持したまま `enabled=false` でスケジュールと秘密情報の権限も停止する。
5. 12月27日の結果を確認し、28日以降に比較群作成コマンドで除外用URLが開発分に加わったことを確認する。延長は自動で行わない。次の許可期間に移る場合は `until` を再設定し、`enabled=false` から始める。旧設定 `early=true` は期限を12月27日までに制限する互換指定で、`keep_early` は指定不要。切替の計画では午後専用の `evening` を廃止し、`catchup` を朝のグループに移す。朝の関数・実行ロール・ログ・起動グループと定時実行の追加を確認し、既存のデータ表や本人の認証設定は維持する。

## 初回配置の準備

実配置・招待・有料処理は実施前に対象と費用、宛先、許可期限を確認する。以下はリポジトリ直下で実行する。Python 3.14、uv、Node.js、Terraform、AWS CLI v2を使う。同期対象外の専用フォルダを `WORK` に指定し、専用の状態ファイルを継続利用する。状態や計画、ZIP、利用者情報、許可ファイル、試読教材をGitに入れない。

任意の[教材検索の設定と期限前の取り外し](../../docs/detailed-design/10-infrastructure.md#course-layer)は通常の配置と分けて判断する。`course_index_layer_arn` は利用条件と非公開の設定を確認するまで空のままにする。

`AWS_PROFILE` は本人の講座用、`TF_VAR_account_id` は確認したアカウントID。APIと定期実行の期限 `TF_VAR_until` は承認範囲のUTC日時（末尾Z）を指定する。日次の利用許可の有効期限は2027年2月23日0時（日本時間）以降かつこの期限まで、構成の期限は3月1日正午（日本時間）まで。実際の許可がない期間に延ばさない。

```sh
umask 077
export UV_PROJECT_ENVIRONMENT="$HOME/.cache/pjt03/venv"
export TF_DATA_DIR="${WORK:?}/operations-tf" TF_VAR_zip_path="$WORK/operations.zip"
export TF_VAR_enabled=false
test "$(aws sts get-caller-identity --query Account --output text)" = "${TF_VAR_account_id:?}" || exit 1
uv export --locked --no-dev --no-emit-project -o "$WORK/requirements.txt"
uv pip install --target "$WORK/deps" --python-version 3.14 --python-platform x86_64-manylinux_2_28 --only-binary :all: -r "$WORK/requirements.txt"
(cd web && unset NEXT_PUBLIC_PJT03_OWNER && npm ci && npm run check && NEXT_PUBLIC_PJT03_OPERATIONS=1 npm run build)
# PJT03_ORDER_PDF はリポジトリ外にある発注書v1.0の絶対パス。pdftotext が必要。
uv run --locked python scripts/build_operations.py --order-pdf "$PJT03_ORDER_PDF" --deps "$WORK/deps" --output "$TF_VAR_zip_path" --web "$PWD/web/out"
terraform -chdir=infra/operations init -lockfile=readonly -backend-config="path=$WORK/operations.tfstate"
terraform -chdir=infra/operations validate
terraform -chdir=infra/operations test
terraform -chdir=infra/operations plan -out="$WORK/operations.tfplan"
```

モック試験は `mock_provider` と架空の設定値を使う。実際の利用者やAWSへの到達確認は含まない。計画に対象外の変更がないことを確認してから `terraform -chdir=infra/operations apply "$WORK/operations.tfplan"` で反映する。設定を変えるたびに計画を作り直す。

## 招待と初期化

1. 出力 `user_pool_id` の新規Cognitoユーザープールで管理者が利用者を登録する。自己登録は無効。Terraformは利用者を作成せず、招待メールも送らない。試読は無作為な利用者名を使い、初回認証情報はURLと分けて渡す。 予備・本試読とも受講生に限り、氏名・連絡先は登録しない。[受講資格の確認、同意、撤回、終了時の消去](../../docs/detailed-design/08-trial-evaluation.md#trial-ui)まで実施する。
2. **運営**　本人の `sub` を照合し `TF_VAR_owner_sub` に指定して再計画・反映する。初期値は空で管理操作不可。**通常閲覧**　対象の利用者だけを `readers` グループに追加する。**試読**　グループに追加せず、専用アカウントの `sub` を非公開の試読設定に登録する。運営者・通常閲覧者と兼用しない。権限変更後は再ログインして確認する。
3. 出力 `url` でログインし、運営画面の「設定」で利用許可・前回の取得状態・除外記録を登録する。形式は[初期化の入力表](../../docs/detailed-design/10-infrastructure.md#operations-setup)と[検査処理](../../src/pjt03/operations/runtime.py)を参照。用途は `daily`。正規化JSONで340,000バイト以内の利用許可に `local_web` を含めず、別途許可した `aws_web: true` を指定する。前回状態は `active` と `blocked` の両方が false の場合に限る。初期化直後は一時停止。情報源一覧への登録だけでは取得や送信を許可しない。
4. 未認証のAPIが拒否され、通常閲覧者が運営APIを使えず、試読者が通常記事を閲覧できないことを確認する。試読開始の前に教材と対象者の登録、回答再開と撤回を確認する。

<a name="manual"></a>

## 手動運転の開始・停止・始め直し

本人限定の[手動運転](../../docs/detailed-design/09-web-admin.md#manual-day)に終了日はない。`TF_VAR_manual_enabled=true` で閲覧・運営の2関数に `MANUAL_ENABLED` と専用のDB権限を付ける。初期値は無効で、有効にしても運転は始まらず、送信もしない。12月の構成でだけ指定でき、通常配信とは同時に使えない。

### 編集台帳の固定（移行準備）

切替前は `editorial_ledger_id` を指定しない。以下は[移行条件](../../docs/basic-design.md#shared-operation)を満たしたときの確認手順で、現在は模擬試験まで。Terraformから台帳への書込みは行わない。

1. 運転を停止し、旧処理の終了と旧版からの書込み拒否を確認する。停止後に次の条件をすべて確認できるまで固定しない。
   - 閲覧・運営・編集の3関数が更新を完了し、各 `CodeSha256` が台帳固定に対応した配備物と一致する。運営端末も対応版にそろえる。
   - API Gatewayの各経路と編集の呼出先を実際の関数までたどり、旧版を指す経路や別名が残っていない。各関数のハンドラー、実行ロールと付与された権限が固定前の承認済み構成と一致する。
   - 本人用台帳、現在行の版と実行ID、許可・期限、記事数と確定号の参照が一致し、消去対象の残存データに `expires_at` の欠落がない。別の現役台帳、未精算、送信中、結果不明の処理がない。
   - **実施期限**: 掲載済み記事の `expires_at` の最小値より十分前に固定を実施する（既掲載記事が 1 件でも失効すると `shared_run.pin` は 409 で拒否され、固定できなくなる）。
   - 既掲載記事に消去済み・退避済み・補足（`supplement`）付き・未掲載の追加設問付きがないことを確認する。
2. 運営端末だけで `EDITORIAL_LEDGER_ID` に手順1の実行ID（小文字の16進32桁）を設定する。その実行IDと版を [shared_run.pin(store, clock, owner, run_id, revision)](../../src/pjt03/operations/shared_run.py) に渡す。停止を確認し、現在行への台帳IDの登録と版の更新を同じ取引で行う。原稿・掲載・利用期限が変わらないことを照合する。
3. 非公開の配備設定に同じIDを `editorial_ledger_id` として保持し、閲覧・運営・編集の各関数の `EDITORIAL_LEDGER_ID` を運営端末とそろえる。片方だけの設定や不一致の間は操作を止める。固定後に設定を外すと対象外の台帳にも権限が広がるため、設定の削除・変更や旧版への切戻しは行わない。
4. 初回も以降も毎回、適用前に計画を確認する。閲覧・運営・編集の3関数（および編集関数の保持7日 CloudWatch ロググループ）がそろい、対象の編集台帳（運営関数は編集作業用の `SETUP`・`SOURCES`・`DISCOVERY_BOARD`・原稿/判断区画への `PutItem`、`OWNER_SETUP` への `pk`/`sk`/`revision`/`paused` 4属性限定 `UpdateItem`、`CONTROL_AUDIT` への `pk`/`sk`/`revision`/`enabled`/`at` 5属性限定 `PutItem` のみ。`MANUAL#SETUP`・`OWNER_CONTROL`・`PROBE_DAY#*` は書込み不可）、固定行、実日の費用、および固定台帳の読取モデル区画（`READ#<台帳>#owner#STOP`：編集は `GetItem` のみ、閲覧は `GetItem`・`ConditionCheckItem` のみ、運営は `GetItem`・`ConditionCheckItem` と `pk`/`sk`/`revision`/`stopped_at` 4属性限定の `PutItem` のみで TTL・`UpdateItem`・`DeleteItem` 不可。`STOP` の既存行の上書き防止と `sk` 制約はコード側の条件付き書込みで強制。`READ#<台帳>#owner#ISSUE`・`READ#<台帳>#owner#NEWS`：閲覧は `GetItem`・`Query`・`ConditionCheckItem`、運営は `GetItem`・`Query` のみで書込み不可、編集は権限なし。掲載と期限消去は運営端末から行うため、Lambda 実行ロールには `ISSUE`/`NEWS` の書込み・削除権限を付けない）以外にDB操作を許可せず、旧定時処理にDB権限がなく、予定が無効であることを確かめる。別の台帳や通常配信への権限、意図しないZIPの変更が含まれる場合は中止する。**適用順序**: 停止状態のまま手順1（対応コード配備）→手順2（`pin`）→手順3〜4（`editorial_ledger_id` 設定と本 IAM 権限の適用）を完了させ、手順5の読み戻し照合を終えてから運転を再開する（`READ#` IAM 適用前の再開は不可）。
5. 適用後に手順1の呼出先と配備版を再確認し、設定と実際の権限を読み戻す。閲覧関数のDB書込み先は固定した台帳の操作記録と集計に限る。テーブルのTTLが `expires_at` で有効であること、元の保存期限を延ばしていないことを確認する。期限が過ぎた本文は物理消去を待たず非表示にする。照合後に現在の実行IDで [switch](../../src/pjt03/operations/manual.py) を呼んで再開し、既掲載の版を本人だけが読めることを確認する。

### 開始・停止・送信の操作

台帳の固定後は、以下の「開始」と「始め直し」は使えない。停止・再開では現在の実行IDを指定する。共通化の切替確認が完了するまで有料送信は行わない。

開始・停止・送信は画面やHTTP APIからは行えない。本人の依頼ごとに、運営者が手元で次の関数を呼ぶ。手元の環境変数にも `MANUAL_ENABLED=true`、`PURPOSE=early`、`TABLE`、`OWNER_SUB` を設定する。

| 操作 | 手順 |
| --- | --- |
| 開始 | 1. 新しい32桁の実行IDで [prepare](../../src/pjt03/operations/owner_window.py) を呼び、本人が確認した許可（期限なし、1日の総額3.50ドル以下、Geminiなし）と取得元を登録する。<br>2. 同じIDで [start](../../src/pjt03/operations/shared_run.py) を呼ぶ。仮想日は12月18日から当日までで選ぶ。停止した状態で始まる。<br>3. `switch(..., enabled=True)` で再開し、`GET /api/v1/session` の `run_id` と `paused` を確認する。 |
| 停止・再開 | 実行IDを指定して [switch](../../src/pjt03/operations/manual.py) を呼び、返された状態を確認する。停止は次の保存と送信から効く。送信済みの要求は取り消せず、停止中は応答が届いても精算を保存できない。 |
| 始め直し | 停止し、手元の処理がすべて終わったことを確認する。前の運転に未精算の送信や事業者・経路の停止が残る間は、日付が変わっても切り替えられない。解消後、新しいIDで `prepare` を行い、`start` の `replace` に固定行の現在の版を指定する。続けて再開する。 |

停止時に `Conflict` が返ったら、現在の実行IDと状態を読み直す。同じ運転が続いていれば停止をやり直し、`paused` を確認する。

送信中に停止した場合は、提供元の記録で結果と課金を確認する。結果が不明なら予約を残し、再送も始め直しもしない。認証・請求の問題は停止記録の有無にかかわらず先に解消する。

精算や停止解除が必要な場合は、本人の確認後、送信処理を止めたまま元の運転を再開する。[resolve](../../src/pjt03/daily/recovery.py) に確認根拠と対象の版を指定し、未精算分を精算してから、原因を解消した経路の停止を解除する。再び運転を停止し、未精算と未解除の停止がないことを確認する。

精算には、予約から13分（[`LEASE_MS`](../../src/pjt03/run_control/policy.py)）以上経ち、対象日の処理期限（`NIGHT.until`）も過ぎている必要がある。`UNSAFE_WINDOW` の場合は処理の終了と時刻を確認する。精算のために無断で仮想日を進めたり、台帳を直接書き換えたりしない。

取得元ごとの停止（`DISCOVERY_STOP`）は運転の切替を妨げない。運営者は切替前に停止中の取得元を確認し、拒否の原因が解消して利用条件を再確認できるまで、その取得元を新しい運転に登録せず、収集もしない。

### 保存済み候補の有料選定・原稿生成

[本人用の編集関数](editor.tf)を使う。初回に `manual_enabled=true`、`enabled=false`、`editor_zip_path`（[運営用ZIP](../../scripts/build_operations.py)）、`openai_secret_arn` を指定する。以後の配備でも設定を維持する。空の `editor_zip_path` は編集関数と専用ロールを撤去する。起動は運営者による同期呼び出しに限り、画面、定時起動、日送り、掲載とは接続しない。OpenAIの現行キーは関数内で取得する。

送信の前に次を確認する。

1. 当日の費用・未精算・停止を、手動運転・予行・評価候補・通常配信・開発用の各台帳で確認する。手動運転の費用はほかの用途と合算されないため、同じ日にほかの用途を有料で動かさない。
2. 対象の運転、仮想日時、実際の配備版を照合する。収集済みの候補を一括で扱うため、全件が本人の依頼範囲と出典ごとの許可に収まることを確認する。入力・保存・送信許可・出典の各期限まで残り190秒を超える場合に限って送信する。

本人がその号の処理を依頼したときだけ、[invoke](../../scripts/manual_editor.py) に講座用の boto3 セッションと `manual.current` で確認した運転を渡す。引数 `send_until` は実日中のタイムゾーン付き日時、`code_sha256` は配備したZIPのSHA-256のBase64表現。編集関数の環境変数が読めない場合や、台帳の指定が運営端末と異なる場合は、許可の更新前に中止する。

運営者が `MANUAL#SETUP / SEND` の1行を更新し、対象の運転・版・仮想時刻に限って許可する。関数に渡すのはランダムな値だけで、保存するのはそのハッシュ。関数から許可は変更できない。

完了後は `NIGHT`、確認待ち原稿、当日の費用と未精算分を照合する。結果不明の予約は使用済みとして残し、再送しない。提供元の待機指定は実時間で守る。停止や取り消しは上の停止手順に従う。

前の形式の運転は読み込まない。最初の切替では、運営者が前の運転の台帳を確認する。未精算の送信があれば、日付を問わず精算が済むまで始めない。精算済みでも当日の費用があれば翌日以降に改めて確認し、当日の費用が0の日に始める。

配備が完了したら、開いていた画面を再読み込みする。配備を前の版に戻した場合、手動運転は使えなくなる。開いたままの画面は新しい識別子を送り続けるため、再ログインする。

## 通常配信への切替時に確認すること

この手順は編集台帳の固定前に限る。固定後はこの手順で本人用の設定や権限を外さない。

手動運転を停止し、`editor_zip_path` を空にして `manual_enabled=false` にする。切替計画で `MANUAL_ENABLED` と手動運転用のDB権限（`SIM#`・`MANUAL#`・`PROBE_DAY#`）が外れることを確認する。通常配信と手動運転は同じ関数で同時に使えない。

1. 新しい許可の期限と `early=false`、`enabled=false` で切り替える。[時刻設定](schedule.tf)は日本時間。`ticks` は18時から翌6時45分まで15分ごとに `bootstrap.job` を起動する。6時45分以降は新しい編集を行わない。`morning` は7時から17時45分まで15分ごと、`catchup` は7時5分・10分に `bootstrap.morning` を起動する。
2. 朝の2枠のグループと起動ロールが夜と別で、呼び出せる関数は掲載用だけであることを読み戻す。掲載関数の実行ロールから検索・編集用の鍵を取得できず、編集関数も起動できないことを確認する。`web` の `PROBE_ROLE` は通常配信では掲載用、先行運転では従来の `job` を指す。
3. 初期設定ファイルの任意項目 `discovery` で通常用の追加経路を指定する。省略時はarXivのみ。必須の内訳は `routes`（`durability`、`hf_hub`、`web_search` から重複なく選択）、`policy_id`（許可台帳の版）、`until`（許可期限のUnixミリ秒）、`metadata=true`、`min_interval_s`（1〜86400秒）、`search_bounds_verified`。最後の値は検索を使う場合だけ、入力上限131,072トークンと料金を確認してtrueにする。初期登録後は一時停止から始める。

   Web検索は既定で無効。`TF_VAR_search_enabled=true` にする場合のみ、検索専用キーに支出上限を設定し、同じ講座アカウントの `pjt03-course-editorial/search-api-key` の完全なARNを `TF_VAR_search_secret_arn` に指定する。先行運転での有効化や編集用ARNとの共用は拒否する。通常配信を有効にすると `job` に限り `SEARCH_SECRET_ARN` が設定され、参照可能期間は2027年2月7日18時から2月21日6時45分まで、または構成の期限までの短い方となる。各夜の実行枠・検索の許可・費用は[アプリ側でも検査する](../../docs/detailed-design/03-run-control.md#search-cost)。
4. [4経路の配置条件](../../docs/detailed-design/10-infrastructure.md#discovery)に沿って権限を点検し、朝の検索・推論が0件であることと、定刻の掲載・監視が機能することを確認する。実測前の項目を運用実績に数えない。

## 稼働開始と停止

外部送信と課金の許可を確認後、既存の `pjt03-course-editorial/openai-api-key` と `gemini-api-key` の完全なARNをそれぞれ `TF_VAR_openai_secret_arn` と `TF_VAR_gemini_secret_arn` に設定する。キーの値をTerraformに渡さない。`TF_VAR_enabled=true` で再計画・反映し、運営画面でも開始する。同じ取得元を別環境で同時に動かさない。

日本時間で15分ごとと7時5分・10分に起動し、処理対象時刻をLambda側でも判定する。Scheduler・Lambdaとも再試行は0回、イベントの保持は60秒。通常配信の対象期間、18時の編集、翌6時45分の承認締切、7時の掲載、7時15分の監視を区別する。監視はAPIでの照合であり、実端末でのログイン・画面確認は別途記録する。ログ保持は7日間のため、試験の集計は期限内に確認する。

停止時は運営画面で一時停止し、`TF_VAR_enabled=false` で再計画・反映する。3スケジュールの停止と編集・検索用のシークレット参照権限解除を確認する。期限だけではリソースは削除されない。

<a name="cleanup"></a>

## 期限後の消去確認

通常配信（`PURPOSE=daily`）専用。12月の構成では `DISABLED` が返り、何も消去しない。

期限で日次ジョブの通常のDB権限も失効する。次の手順で消去専用の権限を一時的に有効にする。配信・観測の期間、利用許可、`until` は延長しない。

1. 既存の構成と状態ファイルを使い、`TF_VAR_enabled=false` で停止する。定期起動の停止、処理中の書き込みの終了、秘密情報の参照権限の解除を確認する。
2. `TF_VAR_cleanup_start` に運転終了以降の消去開始時刻をUTCの `YYYY-MM-DDThh:mm:ssZ` で設定する。計画を確認し、対象のジョブに限って変更を適用する。無指定なら追加の権限は付かない。適用時刻が遅れても、開始から1時間で失効する。
3. 時間内に次の空イベントを実行する。`DAILY#` 内の指定区画だけを扱う。


利用期限を迎えた後、対象アカウントと日次関数の停止状態を確認して、通常配信用の関数を空イベントで同期実行する。期限内の動作確認にはこのコマンドを使わない。消去範囲は[期限処理](../../src/pjt03/daily/retention.py)に従う。記事、要旨、応答、保留記録と判断理由の消去は表全体の削除とは異なる。

```sh
test "$(aws sts get-caller-identity --query Account --output text)" = "${TF_VAR_account_id:?}" || exit 1
aws lambda invoke --region us-east-1 --function-name pjt03-course-operations-job \
  --invocation-type RequestResponse --cli-binary-format raw-in-base64-out \
  --payload '{}' --cli-read-timeout 735 "${WORK:?}/cleanup.json"
cat "$WORK/cleanup.json"
```

`FunctionError` がなく `state` が `EXPIRED` であることを確認し、再実行で `removed` が0になるまで照合する。確認後は `unset TF_VAR_cleanup_start` とし、停止状態のまま再計画・適用して一時権限の除去を確認する。時間切れの場合は残件ゼロとみなさず、改めて消去時間帯を指定する。試読用記録、監査記録、利用者、書き出し済み資料は各期限に合わせて別途整理する。環境全体を廃止する場合は専用の状態で `terraform -chdir=infra/operations plan -destroy` を確認し、承認された対象だけを削除する。
