# F01 の先行観測を講座 AWS で運用する

対象は 2026 年 12 月 14〜27 日の arXiv `cs.CL`。名前・権限・起動時刻は[インフラ設計](../../docs/detailed-design/10-infrastructure.md)に沿う。ここでは専用ロールを作る `managed` 方式だけを扱う。

## 配置の前提

1. 講座用プロファイルの STS 応答と、講座から指定されたアカウント・リージョンを照合する。プロバイダーは `allowed_account_ids` と `us-east-1` で対象を制限する。
2. 実行者は 1 人に限る。Git と同期フォルダの外に所有者だけが読める作業領域を用意し、`TF_DATA_DIR`、ローカル状態ファイル、保存した計画、ZIP、実環境の変数を置く。再開するときは同じ状態ファイルを使う。
3. A04 で利用条件と保存範囲を確認し、接続テストを通した取得元を有効化する。`observe_manifest` には下表の 4 項目だけを UTF-8 の改行・空白なしの JSON にして渡す。Mac 側を休止してから AWS で実取得を有効にする。

| 項目 | 値 |
| --- | --- |
| `source` | A04 の有効な `Source` を `dataclasses.asdict` で変換したオブジェクト。取得とメタデータ保存だけを許す。 |
| `tested` | 接続テストに通った時点の `Source.fingerprint`。設定を変更した場合は再審査する。 |
| `enabled_at` | A04 で実際に有効化した時刻の Unix ミリ秒。過去の枠へ遡らない。 |
| `probe_wait` | 接続テスト後に取得を再開できる最初の時刻の Unix ミリ秒。テストの待機期限を引き継ぐ。 |

AWS 上の設定は配置時点で固定される。A04 で休止や編集をしても稼働中の関数には伝わらない。停止や権限変更が必要な場合は AWS 側も明示的に止め、進行中の処理と次回の取得可能時刻を確認してから切り替える。

## 配置と確認

- `code_rev` は梱包したソースの Git コミット、`dependency_hash` は `uv.lock` の SHA-256。`zip_path` は Linux x86_64・Python 3.14 向けの ZIP の絶対パス。ルート直下に `pjt03/` とロック済み実行用依存を置く。F01 に必要なモジュールに絞り、運営画面、編集・配信処理、ローカル設定、試験データ、認証情報を含めない。
- `terraform fmt -check`、`terraform init -backend-config="path=$STATE_PATH"`、`terraform validate` を実行する。`STATE_PATH` には同期対象外の絶対パスを指定する。変数は `TF_VAR_*` 等で外部から与える。
- 初回は `enable_schedule=false` と `fetch_enabled=false` で計画を保存する。専用資源の追加だけであることを確認して、その計画を適用する。Lambda のコードハッシュ、ログ保持期間、2 ロールの権限、時刻、両方の再試行設定を読み戻し、停止中の呼び出しで取得が起きないことを確かめる。
- 設定を照合できたら、実取得と定期起動を有効化する計画を確認して適用し、もう一度読み戻す。各日 18 時が取得枠。15 分ごとの起動で未完了分だけを処理する。

## 要旨だけを別表に保存する場合

1. 既定は `provision_materials_table=false`、`materials_policy=""`。保管の許可を確認後、先に `provision_materials_table=true` のみを計画・適用する。専用表 `pjt03-course-observe-materials` のキー、従量課金、`ttl` の有効化を読み戻す。収集関数と取得元の設定を維持する。
2. 許可ID `arxiv-cs-cl-abstract-20261214` を `materials_policy` に指定し、`collection/materials.py` を含む収集用ZIPを配置する。日次レポートと消去処理はZIPに含めない。A04の4項目を変更しない。既存の取得枠の完了記録を維持し、同じ応答から[要旨だけを保管](../../docs/detailed-design/04-collection.md#arxiv)する。
3. 収集ロールの追加権限は専用表の `PutItem` のみ。古い値の返却を許さず、[時刻条件](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_condition-keys.html#condition-keys-currenttime)で12月28日0時（日本時間）以降の書き込みも止める。専用表の閲覧・削除・モデル呼び出しは許可しない。無効化する場合は表を維持したまま `materials_policy` を空に戻す。表は誤削除を避けるため `prevent_destroy` で保護する。

<a name="report"></a>

## 日次レポートと保管終了の確認

リポジトリのルートから実行する。環境変数 `AWS_PROFILE` に講座用プロファイル、`EXPECTED_ACCOUNT_ID` に照合先、`OBSERVE_MANIFEST` に配置時と同じ設定の絶対パス、`REPORT_FILE` にリポジトリ外の専用出力先を指定する。初回に `make check` で環境を用意する。実値はGitに置かない。

```sh
export UV_PROJECT_ENVIRONMENT="$HOME/.cache/pjt03/venv"
export PYTHONPATH="$PWD/src"
uv run --locked python -m pjt03.entrypoints.report \
  --manifest "$OBSERVE_MANIFEST" --account-id "$EXPECTED_ACCOUNT_ID" \
  --region us-east-1 --output "$REPORT_FILE"
```

[集計](../../docs/detailed-design/04-collection.md#daily-report)はAWSのアカウントを照合した後、観測表だけを読み取る。`--output` を省くと標準出力に表示する。指定時は所有者だけが読めるJSONファイルに置き換える。個別の候補を開かず、未解決の欠落と未確認の日を先に調べる。

<a name="completion"></a>

### 要旨の利用停止と消去

**保管終了**　観測を止めた後、収集とは別の権限で次の件数確認を実行する。専用表のキー・許可ID・期限だけを読み取る。比較終了時は `completed`、撤回時は `revoked`、期限到達時は `expired` を指定する。

```sh
uv run --locked python -m pjt03.entrypoints.cleanup_materials \
  --account-id "$EXPECTED_ACCOUNT_ID" --reason expired
```

**比較・照合の終了記録**　`completed` の場合だけ、比較と必要な照合をすべて終えてから、運営担当者が実際の記録に基づき次の5項目をUTF-8のJSONにまとめる。保存先は非公開かつリポジトリ外とし、環境変数 `COMPLETION_RECORD` に絶対パスを指定する。4 KiB以内の通常ファイルに限る。シンボリックリンク、重複キー、追加項目、本文や連絡先を含むファイルを使わない。

| 項目 | 記入する値 |
| --- | --- |
| `account_id` | 操作する講座AWSのアカウントID。12桁の文字列。 |
| `policy_id` | 保管許可ID `arxiv-cs-cl-abstract-20261214` |
| `started_at` | 2027年2月9日0時（日本時間）以降の実際の比較開始時刻 |
| `completed_at` | 照合まで完了した実時刻。開始より後かつ現在以前で、2月12日0時（日本時間）より前。 |
| `reconciled` | 照合完了を表すJSONの真偽値 `true` |

時刻は秒までの `YYYY-MM-DDTHH:MM:SS+09:00` またはUTCの `YYYY-MM-DDTHH:MM:SSZ`。記事の鮮度を判定するために固定した時刻を使わない。以下は件数確認だけを行う。

```sh
uv run --locked python -m pjt03.entrypoints.cleanup_materials \
  --account-id "$EXPECTED_ACCOUNT_ID" --reason completed \
  --completion-record "$COMPLETION_RECORD"
```

記録がない場合も件数は確認できるが、削除対象は0件とする。削除時には改めてファイルを検証し、開始境界以前、記録の欠落・誤り、照合未完了なら実行しない。記録は運営による完了の申告であり、CLIは実際の比較結果を再計算しない。

**削除の確認**　既定は件数確認だけ。実際に消去するときは、収集の停止・理由・対象件数を確認後、同じ引数に `--collector-stopped` と `--confirm-delete`（値は保管許可ID）を加える。該当する許可と期限が一致した項目だけを条件付きで消し、再集計する。未処理・不明な行・照合失敗があれば未完了。集計結果を非公開で保管する。[期限到達による削除](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/TTL.html)には遅れがある。

比較終了による削除では、運営側で `scheduler:GetSchedule` を使い、グループ `pjt03-course-observe` の `pjt03-course-observe-collect` が無効または観測期限までに終了した定期起動であることを確認する。確認不可の場合、権限・対象・状態を確認して再実行する。手動起動と処理中の書き込みの停止は運営が確認する。収集関数に削除権限は付けない。

撤回・期限到達では `--completion-record` を渡さず、直ちに利用を止める。撤回による削除では[定期起動と書き込みの停止確認](../../docs/detailed-design/10-infrastructure.md#material-cleanup)が必要。期限到達による削除ではスケジュールの追加照合は行わない。

## 稼働判定と終了

運営確認は [check_observation](../../src/pjt03/collection/monitor.py) と `SRC#<source_id>` の `STATE`・`RUN#`・`GAP#` を使う。記事を開かず、最新成功枠、受信数、採番済みの試行数、未解決の欠落を確認する。同じ枠で `ALREADY_DONE` が返るたびに受信数を加算しない。休配、取得失敗、まだ起動していない枠を区別する。

最終の新規取得枠は 27 日 18 時、最終の確認起動は同日 23 時 45 分（日本時間）。28 日 0 時以降は期限と関数側の両方で新規取得を止める。終了後もテーブルとログは残る。途中で止める場合は両スイッチを `false` に戻す計画を確認して適用し、書き込みの停止を確認する。観測結果の引き継ぎと資源の削除は分けて行う。

### 保存許可が撤回された場合

[消去の手順](../../docs/detailed-design/10-infrastructure.md#material-cleanup)に従い、定期起動を無効にして要旨保存または取得を停止する。Lambdaの設定変更後、実行中の処理が終わるまで13分以上確保する。消去担当に専用スケジュールの scheduler:GetSchedule と収集関数の lambda:GetFunctionConfiguration の確認権限が必要。削除前に停止を照合し、再集計で残件がないことを確認する。
