# AIE Journal 通常配信のAWS構成

講座AWSの米国東部（バージニア北部）に、2026年12月15日に配置した。運営はブラウザで記事と設問を確認し、承認する。開発端末を起動し続ける必要はない。

**2026年12月16日、初回取得前の状態**　[本人限定の先行運転](#early)の3スケジュールが有効。[通常配信は停止中](../../docs/detailed-design/11-testing.md#early)。同じ構成で用途を切り替え、[保存先を分ける](runtime.tf)。

| 用途 | DynamoDBの表 | 稼働範囲 |
| --- | --- | --- |
| 先行運転（`early`） | `pjt03-course-operations-early` | 本人専用。12月16日14時30分から新着を取得し、17〜27日朝に承認済みの記事だけを掲載する。28日0時に終了する。 |
| 通常配信（`daily`） | `pjt03-course-operations` | 許可は未登録。先行運転中は初期化しない。 |

架空記事の本人用デモ、先行観測、評価候補、開発試験は別環境で扱う。

| 機能 | 認証と範囲 |
| --- | --- |
| 静的画面・読者API | `web` がログイン用の画面・設定と静的資産を提供。記事と設問はJWT認証後にAPIから取得する。書き込みは操作・集計・試読進捗の区画に限定。 |
| 運営API | `/api/admin/` 以下はJWT検証と本人の `sub` 照合を経て `admin` で処理する。 |
| 日次処理 | `job` だけが有効期間中に指定した2件のシークレットの現行版を取得できる。定時処理の掲載照合はIAM署名付きの `GET /api/probe/news` と個別記事に限定する。 |

## 配置状況と再開時の確認

2026年12月15日に専用の37リソースを作成し、本人を招待した。Web用・運営用の2関数に運営者の識別子を設定した。通常配信での保護されたAPIの利用期限の上限は2027年3月1日正午（日本時間）。期限後も静的なログイン案内やAWSリソースは残るため、廃止は別途行う。

通常配信用の許可は未登録。12月は以下の先行運転のみを有効にする。更新時は初回と同じ状態ファイルを使い、現在の運営者の `TF_VAR_owner_sub` と期限を引き継ぐ。再作成や意図しない運営者の解除が計画に出たら適用を中断する。

<a name="early"></a>

## 12月の本人限定運転

[先行運転の時刻と保存期限](../../docs/detailed-design/10-infrastructure.md#early)を各関数とSchedulerで照合する。以下の初回配置・招待・通常配信の初期化手順はこの期間には実施しない。

1. 既存の状態ファイル、本人の識別子、ビルドしたZIP、許可済みの2件のシークレットARNを使う。`TF_VAR_early=true`、`TF_VAR_keep_early=true`、`TF_VAR_enabled=true` で計画し、本人の変更、既存表の削除・置換がないことを確認する。適用後はジョブの秘密情報取得権限の開始・終了、3関数の用途、起動時刻・期限、専用表のTTLを読み戻す。
   `evening` は既存のスケジュール名を維持し、14時30分・45分に起動する。`ticks` は15〜翌6時の毎時03・18・33・48分、`catchup` は7時00・05・10・15分。初日の起動許可は14時29分、秘密情報の参照は14時30分から。時刻は日本時間。
2. 初回は [runtime.install](../../src/pjt03/operations/runtime.py) に `permit`・`prior`・`exclusions` を渡す。新規取得元の初期値は停止・実行中とも偽、両待機時刻は0。除外は開発分の `canonical_url` から構築する。登録内容を読み戻し、初回だけ `runtime.toggle` で版1を有効にする。既存の停止を上書きしない。
3. 運営画面で新着の承認と運転状況を確認する。「運転実績」→「先行運転レポート」→「レポートを作成」で[対象11日分](../../docs/detailed-design/09-web-admin.md#early-report)を集計する。12月27日の監視後に再作成し、同日中にCSVとMarkdownを非公開の場所へ保存する。
4. 中断時は画面で停止し、必要なら `early`・`keep_early` を維持したまま `enabled=false` でスケジュールと秘密情報の権限も停止する。
5. 12月27日の結果を確認し、28日以降に比較群作成コマンドで除外用URLが開発分に加わったことを確認する。延長は自動で行わない。通常構成に戻す際も `keep_early=true` を維持し、`early=false`・`enabled=false` とする。不要になる午後専用スケジュール以外に削除がないことを確認する。

## 初回配置の準備

実配置・招待・有料処理は実施前に対象と費用、宛先、許可期限を確認する。以下はリポジトリ直下で実行する。Python 3.14、uv、Node.js、Terraform、AWS CLI v2を使う。同期対象外の専用フォルダを `WORK` に指定し、専用の状態ファイルを継続利用する。状態や計画、ZIP、利用者情報、許可ファイル、試読教材をGitに入れない。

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
uv run --locked python scripts/build_operations.py --deps "$WORK/deps" --output "$TF_VAR_zip_path" --web "$PWD/web/out"
terraform -chdir=infra/operations init -lockfile=readonly -backend-config="path=$WORK/operations.tfstate"
terraform -chdir=infra/operations validate
terraform -chdir=infra/operations test
terraform -chdir=infra/operations plan -out="$WORK/operations.tfplan"
```

モック試験は `mock_provider` と架空の設定値を使う。実際の利用者やAWSへの到達確認は含まない。計画に対象外の変更がないことを確認してから `terraform -chdir=infra/operations apply "$WORK/operations.tfplan"` で反映する。設定を変えるたびに計画を作り直す。

## 招待と初期化

1. 出力 `user_pool_id` の新規Cognitoユーザープールで管理者が利用者を登録する。自己登録は無効。Terraformは利用者を作成せず、招待メールも送らない。試読は無作為な利用者名を使い、初回認証情報はURLと分けて渡す。
2. **運営**　本人の `sub` を照合し `TF_VAR_owner_sub` に指定して再計画・反映する。初期値は空で管理操作不可。**通常閲覧**　対象の利用者だけを `readers` グループに追加する。**試読**　グループに追加せず、専用アカウントの `sub` を非公開の試読設定に登録する。運営者・通常閲覧者と兼用しない。権限変更後は再ログインして確認する。
3. 出力 `url` でログインし、運営画面の「設定」で利用許可・前回の取得状態・除外記録を登録する。形式は[初期化の入力表](../../docs/detailed-design/10-infrastructure.md#operations-setup)と[検査処理](../../src/pjt03/operations/runtime.py)を参照。用途は `daily`。正規化JSONで340,000バイト以内の利用許可に `local_web` を含めず、別途許可した `aws_web: true` を指定する。前回状態は `active` と `blocked` の両方が false の場合に限る。初期化直後は一時停止。情報源一覧への登録だけでは取得や送信を許可しない。
4. 未認証のAPIが拒否され、通常閲覧者が運営APIを使えず、試読者が通常記事を閲覧できないことを確認する。試読開始の前に教材と対象者の登録、回答再開と撤回を確認する。

## 稼働開始と停止

外部送信と課金の許可を確認後、既存の `pjt03-course-editorial/openai-api-key` と `gemini-api-key` の完全なARNをそれぞれ `TF_VAR_openai_secret_arn` と `TF_VAR_gemini_secret_arn` に設定する。キーの値をTerraformに渡さない。`TF_VAR_enabled=true` で再計画・反映し、運営画面でも開始する。同じ取得元を別環境で同時に動かさない。

日本時間で15分ごとと7時5分・10分に起動し、処理対象時刻をLambda側でも判定する。Scheduler・Lambdaとも再試行は0回、イベントの保持は60秒。通常配信の対象期間、18時の編集、翌6時45分の承認締切、7時の掲載、7時15分の監視を区別する。監視はAPIでの照合であり、実端末でのログイン・画面確認は別途記録する。ログ保持は7日間のため、試験の集計は期限内に確認する。

停止時は運営画面で一時停止し、`TF_VAR_enabled=false` で再計画・反映する。両スケジュールの停止と日次ロールのシークレット参照権限解除を確認する。期限だけではリソースは削除されない。

## 期限後の消去確認

利用期限を迎えた後、対象アカウントと日次関数の停止状態を確認して、通常配信用の関数を空イベントで同期実行する。期限内の動作確認にはこのコマンドを使わない。消去範囲は[期限処理](../../src/pjt03/daily/retention.py)に従う。記事、要旨、応答、保留記録と判断理由の消去は表全体の削除とは異なる。

```sh
test "$(aws sts get-caller-identity --query Account --output text)" = "${TF_VAR_account_id:?}" || exit 1
aws lambda invoke --region us-east-1 --function-name pjt03-course-operations-job \
  --invocation-type RequestResponse --cli-binary-format raw-in-base64-out \
  --payload '{}' --cli-read-timeout 735 "${WORK:?}/cleanup.json"
cat "$WORK/cleanup.json"
```

`FunctionError` がなく `state` が `EXPIRED` であることを確認し、再実行で `removed` が0になるまで照合する。試読用記録、監査記録、利用者、書き出し済み資料は各期限に合わせて別途整理する。環境全体を廃止する場合は専用の状態で `terraform -chdir=infra/operations plan -destroy` を確認し、承認された対象だけを削除する。
