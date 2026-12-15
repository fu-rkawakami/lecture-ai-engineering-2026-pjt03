# AIE Journal 本人用日次デモ

講座AWSで架空の2日分を毎日再生し、開発者本人がブラウザから掲載内容を確認する。実際の取得元、実モデル、先行観測、評価候補、運営画面、通知機能には接続しない。受講生の閲覧や学習効果の測定には使わない。

## 確認する

1. Terraformの出力 `preview_url` を開く。招待された本人が「ログイン」を選び、Cognitoで初回パスワードを変更する。自己登録は無効。
2. 「本人専用・架空記事」の表示と、12月2日と9日の計4件を確認する。キーワード、講義回、配信日を指定し、記事と設問を開いて採点する。日付は教材の模擬日。回答履歴は作らない。
3. 終了時はログアウトする。アクセストークンはタブのメモリ内だけで最長15分間利用する。再読み込み時は入口に戻る。

<a id="timing"></a>

## 定時運転の記録を読む

リポジトリ直下で講座本人の `AWS_PROFILE` と照合先の `TF_VAR_account_id` を設定し、次のコマンドを使う。取得や配信を起動せず、実際の先行観測の直近の集計と本人用デモの日別記録を分けて表示する。

```sh
PYTHONPATH=src uv run --locked python scripts/journal_status.py --account-id "$TF_VAR_account_id"
```

[Schedulerの予定時刻](https://docs.aws.amazon.com/scheduler/latest/UserGuide/managing-schedule-context-attributes.html)を日本時間に変換し、前日18時・18時15分の準備と当日7時・7時5分・7時10分の掲載を照合する。各枠は予定から3分未満の開始を受け付ける。配信日と起動枠をキーとして開始・終了・状態・件数を記録し、重複起動で上書きしない。遅延と所要時間はミリ秒で表示する。

7時15分までは `PENDING`。準備に成功した後、期限までに4件を掲載した定時運転を `OK` とする。手動操作の混在を検出した日は `MIXED`、成功記録が不足した日は `FAILED` とし、どちらも期限到来日数 `due` に含め、成功日数 `completed` から除く。12月16日分は手動準備済み。12月17〜27日分が定時処理だけで検証できる期間。期間外は新しい配信日を作らない。デモの掲載記録だけでは本人の閲覧や通常配信の成功を証明できない。

## 構成

- `web/` で静的出力を生成する。ログイン画面と静的ファイルに記事や正解を入れない。[認可コードとPKCE](https://docs.aws.amazon.com/cognito/latest/developerguide/authorization-endpoint.html)を用い、HTTP APIのJWT認証とWeb用Lambdaで本人を確認する。認証前のAPIは401。運営用経路は設けない。
- [日次処理](../../src/pjt03/entrypoints/journal.py)は日本時間18時に翌日分を作る。18時15分にも未完了分を確認。7時、7時05分、7時10分に掲載を試みる。2日分が揃うまで前回の成功版を残す。実行日ごとに保存先を分け、同日分を再実行しても重複掲載しない。時刻指定の再開とLambda自動再試行を区別する。
- [Web用Lambda](../../src/pjt03/entrypoints/journal_web.py)は専用表の掲載版を読み、回答操作の照合用に `OP` だけを書き換える。操作IDはハッシュで保存し、使用時に削除する。未使用分は発行から15分後に失効しTTL削除の対象となる。

## 再配置と終了

リポジトリ直下で実行する。Python 3.14、Node.js、uv、AWS CLI、Terraformを使う。同期対象外の専用ディレクトリを `WORK` に指定し、専用の状態を継続利用する。ZIP・計画・状態・ユーザー情報・実環境のURLはGitに入れない。既存の環境があるときは初期状態を別途作成しない。

`AWS_PROFILE` は講座本人のプロファイル、`TF_VAR_account_id` は照合した本人の講座アカウント、`TF_VAR_owner_email` は招待を承認した本人の宛先。初回適用でメールが送信される。課金対象のため、適用前に期限・宛先・追加範囲を確認する。

```sh
umask 077
export UV_PROJECT_ENVIRONMENT="$HOME/.cache/pjt03/venv"
export TF_DATA_DIR="$WORK/terraform" TF_VAR_zip_path="$WORK/journal.zip"
test "$(aws sts get-caller-identity --query Account --output text)" = "$TF_VAR_account_id" || exit 1
uv export --locked --no-dev --no-emit-project -o "$WORK/requirements.txt"
uv pip install --target "$WORK/deps" --python-version 3.14 --python-platform x86_64-manylinux_2_28 --only-binary :all: -r "$WORK/requirements.txt"
(cd web && npm ci && npm run check && NEXT_PUBLIC_PJT03_OWNER=1 npm run build)
uv run --locked python scripts/build_journal.py "$WORK/deps" "$TF_VAR_zip_path" "$PWD/web/out"
terraform -chdir=infra/journal init -lockfile=readonly -backend-config="path=$WORK/terraform.tfstate"
terraform -chdir=infra/journal validate
terraform -chdir=infra/journal plan -out="$WORK/plan.tfplan"
```

`enabled` の既定は false。運転許可がある期間に限り計画作成前に `TF_VAR_enabled=true` を指定する。専用環境のみの計画と確認できたら `terraform -chdir=infra/journal apply "$WORK/plan.tfplan"` で反映する。初日のみ日次関数を `{"phase":"bootstrap"}` で呼ぶと、当日分を準備・掲載する。既存のデモがある場合も4件のままであることを確認する。本人用に出力した静的ファイルを端末内の通常版で使う前に、環境変数を外して再ビルドする。

2026年12月27日23時59分（日本時間）でスケジュールを終了し、翌0時からWebと日次関数で利用を拒否する。期限前に停止するときは `enabled=false` と `owner_enabled=false` で再計画・適用する。期限終了だけではリソースは残る。廃止時はこの状態に限り `terraform -chdir=infra/journal plan -destroy` で対象を照合し、承認後に削除する。評価候補・先行観測の状態は使わない。
