# 先行観測の独立監視

対象は2026年12月14〜27日の arXiv cs.CL。日本時間18時15分以降と翌朝7時台に、直近の判定対象枠を確認する。最終判定は12月28日7時15分。監視は収集を起動しない。

## 確認方法

講座用プロファイルとアカウントを照合し、CloudWatch Logs の `/aws/lambda/pjt03-course-observe-watch` を開く。ログの `slot` はUTC、`status` は取得の判定、`notification` は通知処理の結果。次の読み取りでも直近の記録を確認できる。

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
3. 既定の起動停止・SNS無効を維持して作成対象を確認し、保存した計画だけを適用する。関数名 `pjt03-course-observe-watch` に空のJSONオブジェクトを渡して[日次報告](../terraform/README.md#report)と照合する。監視ロールは観測表の指定取得元・集計属性の読み取りと専用ログへの書き込みだけを許可する。
4. `TF_VAR_enabled=true` で再計画し、Schedulerだけを有効にする。両方の再試行設定が0回、イベントの最長待機が60秒、時刻が日本時間、期限が12月28日7時30分前であることを照合する。期間終了後もログと資源は残る。

## SNSの扱い

2026年12月15日の講座環境では `sns:CreateTopic` が拒否され、購読確認メールの送信・到達は未実施。現在は監視ログを確認する。監視自体が停止した場合の独立アラームも未設定。

1. 講座運営に、同じアカウントの `us-east-1` に専用トピック `pjt03-course-observe-alerts` を作成できるか確認する。必要な操作は作成者の `sns:CreateTopic`、本人のメール購読用の `sns:Subscribe`、監視ロールの当該トピックへの `sns:Publish`。講座側で作成・購読設定を行える場合、受講者に作成・購読権限を追加する必要はない。
2. 宛先を自分の講座SSOメールに限定し、[本人の購読確認](https://docs.aws.amazon.com/sns/latest/dg/sns-email-notifications.html)を完了する。保留中は無効のままにする。宛先や購読用URLをGit、計画、ログに残さない。
3. トピックと購読の確認後に限り `confirmed_sns=true` とし、対象トピックへの発行と観測表の `WATCH#F01` への予約記録を追加する。

- `DISABLED` は未送信、`NOT_NEEDED` は正常。発行予約は対象枠と理由ごとに1件。本文は日付、工程、影響、再開手順に限定する。
- `ACCEPTED` はSNSが受け付けた段階。メール到達は別に記録する。`ALREADY_RESERVED` または `RECONCILE` は該当枠の予約・発行・受信を確認し、成否不明のまま再送しない。
