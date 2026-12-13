# 01 共通仕様

対象 [F01](../requirements.md#f01)・[N05](../requirements.md#n05)　｜　基本設計 [02 構成](../basic-design.md#architecture)・[09 ログ](../basic-design.md#logging)　｜　実装 `src/pjt03/common/`　｜　試験 [T01](../requirements.md#t01)・[T05](../requirements.md#t05)

## 実行環境と設定

Python 3.14系で揃える。Lambdaは [`python3.14`](https://docs.aws.amazon.com/lambda/latest/dg/lambda-python.html)。実際のパッチ版、依存ファイルのハッシュ、コードのコミットを実行記録に残す。設定は起動時に一度検査し、実行中は差し替えない。

| 入力 | 型と既定値 | 検査 |
| --- | --- | --- |
| `PJT03_ENV` | `local` または `course`、必須 | ローカルと講座AWSの自動切替は禁止。 |
| `PJT03_PURPOSE` | [02の用途名](02-database.md#purpose)、必須 | 実行経路と一致しなければ処理を開始しない。 |
| `PJT03_DDB_ENDPOINT` | URL。ローカルは必須、講座AWSは指定不可 | ローカルでは `http://127.0.0.1:8000` のみ許可。試験用の認証値を使う。 |
| `PJT03_FETCH_ENABLED` | `false` が既定。文字列 `true` または `false` | 実際のRSSへ接続する場合に限って有効にする。取得元ごとの許可も必要。 |
| `PJT03_DAILY_LIMIT_MICRO_USD` | 非負整数。既定は未設定 | [03の費用予約](03-run-control.md#cost)で参照。未設定時は有料処理を開始しない。 |
| `config/sources.json` | [04の取得元一覧](04-collection.md#source)、既定は空配列 | 実行パッケージに含める。設定の版はファイルのバイト列のSHA-256。 |

設定値の形式が不正なら `CONFIG_INVALID`、用途と実行経路が違えば `PURPOSE_DENIED` で停止する。外部イベントや記事の記述から設定を上書きしない。ローカル試験は固定入力を注入し、実ネットワークの接続先に切り替えない。

<a name="clock"></a>

## 時刻と識別子

| 値・関数 | 型 | 規則 |
| --- | --- | --- |
| `Clock.now()` | `datetime` | タイムゾーン付きUTC。実行権・間隔・締切の判定直前に読み直す。 |
| `Clock.monotonic()` | `float` 秒 | 処理の残り時間と実測時間に使う。プロセス間で比較しない。 |
| `slot_id(scheduled_at)` | `datetime → str` | 予定日時をUTCの分に切り下げ、`YYYYMMDDTHHMMZ` で表す。再開時は元の取得枠を使う。 |
| `edition_day(slot)` | `datetime → date` | 通常収集では予定日時を日本時間にした日付の翌日。朝の配信処理は予定日の当日。 |
| `observation_day(published_at)` | `datetime → date` | 日本時間で18時ちょうどまで当日、18時を過ぎると翌日。評価候補の区分は公開日の暦日を使う。 |
| `run_id` | `str` | 起動ごとにUUIDを発行する。[再実行時も変わらないキー](02-database.md#keys)とは別に保持する。 |

保存する時刻はUTCのUnix時刻を整数ミリ秒で表す。表示は `Asia/Tokyo`。時差情報がない外部日時は保留する。比較実験の判定用時刻は独立した引数 `as_of` に限り、実行権・認証・費用の日付や実測時計には渡さない。

`Context` は `env`、`purpose`、`run_id`、`clock`、設定の版 `config_hash`、コードの版 `code_rev` を持つ。`target_day` は収集では予定枠の日本時間の日付、公開では配信日。再開時は元の予定枠を引き継ぎ、設定やコードの版が異なる場合は `REVISION_MISMATCH` で自動再開を止める。運営が互換性と再開位置を確認してから続ける。

<a name="reasons"></a>

## 理由コードとログ

[03の状態](03-run-control.md#states)と理由を別々に記録する。理由コードは下表から選び、取得元のエラー文字列をコードに連結しない。

| 区分 | `reason` に使う値 |
| --- | --- |
| 正常・対象なし | `OK`、`NOT_MODIFIED`、`NO_DUE_SLOT`、`ALREADY_DONE` |
| 入力・用途 | `CONFIG_INVALID`、`INVALID_EVENT`、`PURPOSE_DENIED`、`SOURCE_DISABLED`、`WINDOW_CLOSED` |
| 実行権・再開 | `LEASE_BUSY`、`LEASE_LOST`、`REVISION_MISMATCH`、`TIME_SLICE`、`TOO_EARLY`、`RETRY_LIMIT` |
| 外部処理・費用 | `FETCH_REFUSED`、`TEMPORARY_FAILURE`、`OUTCOME_UNKNOWN`、`BUDGET_BLOCKED` |
| 内容・保存 | `INVALID_FEED`、`INVALID_DATE`、`GAP_SUSPECTED`、`STORE_CONFLICT`、`UNEXPECTED` |

取得失敗の原因は `external`、`internal`、`unknown` を別属性 `cause` で保持する。HTTP状態だけで外部要因と断定しない。複数原因の日次集計は[判定基準](../requirements.md#delivery-rates)に従う。

Lambdaの業務ログは `timestamp`、`run_id`、`purpose`、`target_day`、`stage`、`source_id`、`status`、`reason`、`counts`、`attempt_no`、`resume_count`、`elapsed_ms` から必要な項目だけを構築する。`counts` には件数の整数だけを許す。任意のオブジェクトや未検証のイベント値を出さない。

ハンドラー全体で `Exception` を捕捉し、既知の失敗は個別コードへ、想定外は `UNEXPECTED` へ変換する。例外本文・スタックを出さない。保存できるときは失敗を記録し、外部送信の成否が不明なら[要照合](03-run-control.md#states)を保持する。記録に失敗した場合も監視が欠けた完了記録を検知できるようにする。

## 試験例

| ID | 入力 | 期待値 |
| --- | --- | --- |
| T01-時刻 | `2026-12-27T15:00:00Z` の取得枠を15分後に再開 | `20261227T1500Z` のまま。日本時間では28日0時。 |
| T01-用途 | 講座AWS用の設定にローカル接続先を指定 | `CONFIG_INVALID`。DB・RSSへの接続0回。 |
| T05-ログ | 架空の秘密文字列を含む例外を発生させる | ログ・応答・通知に文字列もスタックも出ない。固定コードと未完了状態から失敗を検知できる。 |
