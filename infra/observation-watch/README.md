# 先行観測の独立監視

対象は2026年12月14〜27日の arXiv cs.CL。日本時間18時15分以降と翌朝7時台に、直近の判定対象枠を確認する。最終判定は12月28日7時15分。監視関数はCloudWatch Logsに判定を残す。収集の再実行や外部通知は行わない。

## 確認方法

運営は18時15分と翌朝7時15分の監視後に次の手順で確認する。

1. 講座用プロファイルとアカウントを照合し、CloudWatch Logs の `/aws/lambda/pjt03-course-observe-watch` を開く。下記のコマンドでも直近の記録を確認できる。
2. 起動日時と `slot`（UTC）を照合する。夕方と翌朝は同じ取得枠を確認する。例えば日本時間12月15日18時の取得枠は、翌朝も `20261215T0900Z` となる。古い枠の `OK` で当日の確認を済ませない。
3. `status` を[日次報告](../terraform/README.md#report)と照らす。予定時刻の監視記録がなければ監視自体の停止を疑う。対象枠、判定、確認時刻、対応、所要時間を非公開の運営記録に残す。

```sh
aws scheduler get-schedule --region us-east-1 --group-name pjt03-course-observe-watch \
  --name pjt03-course-observe-watch --query '[State,ScheduleExpression,EndDate]'
aws logs tail /aws/lambda/pjt03-course-observe-watch --region us-east-1 \
  --since 24h --filter-pattern '{ $.status = * }' --format short
```

| 判定 | 次に確認すること |
| --- | --- |
| `OK` | 対象枠の完了記録あり。要旨の実体や過去の全日程は[日次報告](../terraform/README.md#report)と保管表の件数で別途照合する。 |
| `MISSING` / `INCOMPLETE` | 収集用Scheduler、実行中の試行、再開可能時刻を確認。成否不明の送信は繰り返さない。 |
| `BLOCKED` / `GAP` | 取得元の停止理由、欠落・未確認区間、保留数を確認。拒否された経路を別端末から取り直さない。 |
| `MATERIAL` | 保存許可、保管表の書き込み、未保管数を照合。12月14日の初回、304、新規対象0件には要旨保存を要求しない。 |
| `UNVERIFIED` / 記録なし | 監視用の起動、Lambdaの実行ログ、アクセス権を確認し、日次報告と照合する。 |

## 配置

1. 同期フォルダ外にジョブ専用の作業場所を作る。Terraformの状態とZIPを収集用から分ける。[収集と同じ依存](../terraform/README.md)を用意し、リポジトリ直下で `python scripts/build_intake.py watch "$DEPS" "$WORK/watch.zip"` を実行する。
2. `TF_DATA_DIR`、`TF_VAR_account_id`、`TF_VAR_source_id`（稼働中のA04のID）、`TF_VAR_zip_path`（ZIPの絶対パス）を設定する。このディレクトリで `terraform init -backend-config="path=$WORK/terraform.tfstate"`、`terraform validate`、`terraform plan -out="$WORK/initial.tfplan"` を実行する。
3. 既定の `enabled=false` で作成対象を確認し、保存した計画だけを適用する。関数名 `pjt03-course-observe-watch` に空のJSONオブジェクトを渡して[日次報告](../terraform/README.md#report)と照合する。監視ロールは観測表の指定取得元・集計属性の読み取りと専用ログへの書き込みだけを許可する。
4. `TF_VAR_enabled=true` で再計画し、Schedulerだけを有効にする。両方の再試行設定が0回、イベントの最長待機が60秒、時刻が日本時間、期限が12月28日7時30分前であることを照合する。期間終了後もログと資源は残る。
