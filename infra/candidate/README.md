# 評価候補の収集を先行観測から切り替える

対象は arXiv `cs.CL` の2026年12月28日〜2027年1月24日分。時刻は日本時間。**2026年12月15日に講座AWSで手順1まで実施**。Schedulerと空入力でのLambda応答はともに `DISABLED`。初期化・収集は未実施。先行観測とは別に、費用・取得・メタデータと照合用ハッシュの保存範囲を確認してから配置する。要旨本文の保存、モデル送信、配信、期間延長は含めない。

## 1. 停止した状態で用意する

[先行観測の前提](../terraform/README.md)に従い、`AWS_PROFILE` と `EXPECTED_ACCOUNT_ID` を照合する。`WORK` は同期対象外の空の専用ディレクトリ、`DEPS` は先行観測と同じLinux向け依存、`PRIVATE` はGit管理外の非公開記録の置き場。すべて絶対パスを使う。コマンドはリポジトリ直下から実行する。

```sh
umask 077
export UV_PROJECT_ENVIRONMENT="$HOME/.cache/pjt03/venv" PYTHONPATH="$PWD/src"
export TF_DATA_DIR="$WORK/terraform" TF_VAR_account_id="$EXPECTED_ACCOUNT_ID"
export TF_VAR_zip_path="$WORK/candidate.zip" TF_VAR_enabled=false TF_VAR_candidate_grant=""
uv run --locked python scripts/build_intake.py candidate "$DEPS" "$TF_VAR_zip_path"
terraform -chdir=infra/candidate init -backend-config="path=$WORK/terraform.tfstate"
terraform -chdir=infra/candidate validate
terraform -chdir=infra/candidate test
terraform -chdir=infra/candidate plan -out="$WORK/initial.tfplan"
```

模擬試験は既定の停止、許可なしの有効化拒否、許可ハッシュ指定時の計画を確認する。実計画で `pjt03-course-candidate` 専用の表・ロール・ログ・Lambda・Schedulerのみが追加されることを確認後、`terraform -chdir=infra/candidate apply "$WORK/initial.tfplan"` で適用する。関数を空のJSONオブジェクトで試し、`DISABLED` を確認する。

## 2. 観測を締め、除外する論文を確定する

12月28日0時13分以降、先行観測のSchedulerが停止または終了し、手動実行・処理中の枠・未解消の取得停止がないことを確かめる。同じフィードを他の環境で起動しない。

- `OBSERVE_MANIFEST` に先行観測に使ったA04設定の絶対パスを指定する。
- `development-and-seen.json` の `development` と `seen` はそれぞれ開発に使った論文と、比較の前に内容を見た論文の記録。各要素に `canonical_url` を持つ配列を使い、該当なしの `seen` は空配列にする。下書きに締切までの追加分を反映する。

```sh
uv run --locked python -m pjt03.entrypoints.report --account-id "$EXPECTED_ACCOUNT_ID" \
  --manifest "$OBSERVE_MANIFEST" --comparison-records "$PRIVATE/development-and-seen.json" \
  --output "$PRIVATE/records-candidate.json"
uv run --locked python -m pjt03.daily exclusions candidate \
  --records "$PRIVATE/records-candidate.json" --out "$PRIVATE/exclusions.json"
```

[許可ファイルの仕様](../../docs/detailed-design/10-infrastructure.md#daily-local)に従い `candidate.json` を用意する。`purpose=candidate`、`source=arxiv_cs_cl`、`extended=false` とし、`excluded_event_ids` は直前の出力と一致させる。書き出しのため許可期限は1月26日1時以降が必要。許可を得られない場合は停止を維持する。

## 3. 初期化して18時の取得に備える

```sh
uv run --locked python -m pjt03.entrypoints.candidate_admin --account-id "$EXPECTED_ACCOUNT_ID" \
  init --manifest "$OBSERVE_MANIFEST" --policy "$PRIVATE/candidate.json" \
  --records "$PRIVATE/records-candidate.json"
```

`INITIALIZED` と除外件数を確認する。比較群のハッシュと除外リストが一致しなければ初期化しない。結果不明時は `status` で照合し、表を作り直さない。

1. 出力の `grant` を `TF_VAR_candidate_grant` に設定し、`TF_VAR_enabled=true` として両方をexportする。
2. `terraform -chdir=infra/candidate plan -out="$WORK/enable.tfplan"` を実行し、関数の設定と定期起動だけが変わることを確認する。`terraform -chdir=infra/candidate apply "$WORK/enable.tfplan"` で適用する。
3. 両方の自動再試行0回、最長待機60秒、終了日時とロールを読み戻す。毎日18時〜23時45分の15分ごとに未確定の枠を確認し、1月25日0時〜0時45分は最終補完だけを扱う。ほかの日の0時台は取得しない。

## 4. 照合・停止・書き出し

以下は `uv run --locked python -m pjt03.entrypoints.candidate_admin --account-id "$EXPECTED_ACCOUNT_ID"` の後に付ける。

| 操作 | 確認点 |
| --- | --- |
| `status --policy "$PRIVATE/candidate.json"` | 28日分と最終補完の枠を確認する。未実行、保留あり、0件の正常応答を分ける。先行観測の監視はこの表を読まない。 |
| `resume --policy "$PRIVATE/candidate.json" --receipt "$PRIVATE/resume.json"` | 取得拒否や成否不明なら、取得許可・試行記録・待機期限を先に照合する。実行権の満了後、`action` は `resume`、`target` は `source`、`revision` は状態の整数版、`evidence` は照合記録のSHA-256（小文字16進64桁）とする。失敗済みの枠は再送しない。 |
| `export --policy "$PRIVATE/candidate.json" --out "$PRIVATE/candidates.json"` | 1月25日1時（日本時間）から許可期限前まで新しいファイルへ書き出せる。それ以前は拒否されるので、進捗は `status` で確認する。版をまたいで除外し、`complete=false` なら欠けた枠と理由も記録する。評価分割の前にモデルへ渡さない。 |
| `stop` | 許可撤回時は直ちに実行し、定期起動も無効にする。以降の取得と書き出しを禁止する。解除・再初期化はできない。保管記録の消去は別途確認する。 |

受信後の保存障害では `DONE` を読み戻し、未確定のページを集計しない。`RECEIVED` が残れば当日の失敗を記録し、翌日分を続ける。受信の記録も確認できなければ `OUTCOME_UNKNOWN` で停止する。[障害時の試験](../../tests/test_course_candidate.py)を参照。
