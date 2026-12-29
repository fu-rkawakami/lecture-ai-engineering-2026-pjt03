# 01 共通仕様

対象 [F01](../requirements.md#f01)・[N05](../requirements.md#n05)　｜　基本設計 [02 構成](../basic-design.md#architecture)・[09 ログ](../basic-design.md#logging)　｜　実装 `src/pjt03/common/`　｜　試験 [T01](../requirements.md#t01)・[T05](../requirements.md#t05)

## 実行環境と設定

Python 3.14系で揃える。Lambdaは [`python3.14`](https://docs.aws.amazon.com/lambda/latest/dg/lambda-python.html)。実際のパッチ版、依存ファイルのハッシュ、コードのコミットを実行記録に残す。取得枠の設定版は途中で差し替えない。停止・許可失効・設定変更を検出した場合は、旧版で新たに外部要求しない。

| 入力 | 型と既定値 | 検査 |
| --- | --- | --- |
| `PJT03_ENV` | `local` または `course`、必須 | ローカルと講座AWSの自動切替は禁止。 |
| `PJT03_PURPOSE` | [02の用途名](02-database.md#purpose)、必須 | 実行経路と一致しなければ処理を開始しない。 |
| `PJT03_DDB_ENDPOINT` | URL。ローカルは必須、講座AWSは指定不可 | ローカルでは `http://127.0.0.1:8000` のみ許可。試験用の認証値を使う。 |
| `PJT03_FETCH_ENABLED` | `false` が既定。文字列 `true` または `false` | 実際のRSSへ接続する場合に限って有効にする。取得元ごとの許可も必要。 |
| `PJT03_LOCAL_OBSERVE` | `false` が既定。文字列 `true` または `false` | ローカルの `observe` 専用。試験と[代替観測](10-infrastructure.md#observation)を切り分ける。 |
| `PJT03_MATERIALS_POLICY` | 未設定または空文字で保管しない | 収集用Lambdaに限定。`arxiv-cs-cl-abstract-20261214` だけを受理し、[検証済みの観測設定](04-collection.md#arxiv)に結び付ける。他の値は `CONFIG_INVALID`。 |
| `PJT03_DAILY_LIMIT_MICRO_USD` | 非負整数。既定は未設定 | [03の費用予約](03-run-control.md#cost)で参照。未設定時は有料処理を開始しない。 |
| 手動接続用の認証 | 未設定が既定 | [架空例の接続試験](10-infrastructure.md#model-probe)で指定した1社だけを使う。`OPENAI_API_KEY`、`GEMINI_API_KEY`、講座SSOの `AWS_PROFILE` のいずれか。値は表示・記録しない。 |
| モデル別の入出力上限 | 正の整数、既定は未設定 | 入力には指示文も、出力には推論も含める。本番の値がない工程は送信不可。試験用の仮定を流用しない。 |
| `config/sources.json` | [04の取得元一覧](04-collection.md#source)、既定は空配列 | ローカル設定がないときに下書きとして読む。許可と有効状態を持ち込まない。 |
| `config/sources.local.json` | [09の設定](09-web-admin.md#registry)、初回保存時に作成 | 端末内の運営画面と代替観測で共用。Git、配布物、AWS実行パッケージから除外する。 |

設定値の形式が不正なら `CONFIG_INVALID`、用途と実行経路が違えば `PURPOSE_DENIED` で停止する。外部イベントや記事の記述から設定を上書きしない。ローカル試験は固定入力を注入し、実ネットワークの接続先に切り替えない。

ローカルでF01が実際のRSSを観測できるのは `env=local`、`purpose=observe`、`PJT03_LOCAL_OBSERVE=true`、`PJT03_FETCH_ENABLED=true` がそろい、[取得元の許可](04-collection.md#source)と稼働期間を確認した場合だけ。ローカルで片方のスイッチだけが有効、または他用途で有効なら起動を拒否する。講座AWSで `PJT03_LOCAL_OBSERVE=true` は設定エラー。

運営の[単発接続テスト](09-web-admin.md#probe)は画面の明示操作で許可を確認して実行する。観測処理の起動やDBへの登録を行わない。静的デモはこの経路を持たない。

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

実行に必要な情報を設計上は `Context` と呼ぶ。手元では `Settings`、`Collector`、`Job` に分けて保持する。ローカル観測では設定の版を共通設定のJSONのSHA-256、取得元の版を `Source.fingerprint` として分離する。表示名・集計値・ほかの取得元の変更で実行中の枠を無効化しない。コードの版は現段階ではPythonファイル群のSHA-256。配備時はコミットも記録する。

`Context` は `env`、`purpose`、`run_id`、`clock`、設定の版 `config_hash`、コードの版 `code_rev` を持つ。`target_day` は収集では予定枠の日本時間の日付、公開では配信日。再開時は元の予定枠を引き継ぐ。コード、設定、取得元、依存関係の版が異なれば `REVISION_MISMATCH` でその枠の再開を止める。未送信・再試行待ちで期限を過ぎた枠は、[03の手順](03-run-control.md#states)に従い閉じる。

<a name="reasons"></a>

## 理由コードとログ

[03の状態](03-run-control.md#states)と理由を別々に記録する。理由コードは下表から選び、取得元のエラー文字列をコードに連結しない。

| 区分 | `reason` に使う値 |
| --- | --- |
| 正常・対象なし | `OK`、`NOT_MODIFIED`、`NO_DUE_SLOT`、`ALREADY_DONE` |
| 入力・用途 | `CONFIG_INVALID`、`INVALID_EVENT`、`PURPOSE_DENIED`、`SOURCE_DISABLED`、`WINDOW_CLOSED` |
| 実行権・再開 | `LEASE_BUSY`、`LEASE_LOST`、`REVISION_MISMATCH`、`TIME_SLICE`、`TOO_EARLY`、`RETRY_LIMIT`、`OPERATOR_CLOSED` |
| 外部処理・費用 | `FETCH_REFUSED`、`FETCH_CONFIG_ERROR`、`TEMPORARY_FAILURE`、`OUTCOME_UNKNOWN`、`BUDGET_BLOCKED`、`RETRY_AFTER_REVIEW` |
| 内容・保存 | `INVALID_FEED`、`INVALID_DATE`、`GAP_SUSPECTED`、`MATERIAL_UNAVAILABLE`、`STORE_CONFLICT`、`UNEXPECTED` |
| 編集と許可 | `PERMISSION_DENIED`、`PERMISSION_CHANGED`、`REGISTER_UNAVAILABLE`、`ROUTE_DENIED`、`EDIT_CLOSED`、`DUPLICATE_EVENT`、`DRAFT_LIMIT` |
| 主張 | `UNCHECKED_TEXT`、`BAD_REFERENCE`、`EVIDENCE_REQUIRED`、`CONTRADICTION`、`PREMISE_REQUIRED`、`INVALID_INFERENCE`、`NUMBER_MISMATCH` |
| 予約・精算 | `RESERVATION_CONFLICT`、`RESERVATION_DAY_CHANGED`、`ALREADY_SETTLED`、`USAGE_UNKNOWN`、`RETRY_BLOCKED`、`INVALID_OUTCOME` |

取得失敗の原因は `external`、`internal`、`unknown` を別属性 `cause` で保持する。HTTP状態だけで外部要因と断定しない。複数原因の日次集計は[判定基準](../requirements.md#delivery-rates)に従う。

Lambdaの業務ログは `timestamp`、`run_id`、`purpose`、`target_day`、`stage`、`source_id`、`status`、`reason`、`detail`、`counts`、`attempt_no`、`resume_count`、`elapsed_ms` から必要な項目だけを構築する。`counts` には件数の整数だけを許す。任意のオブジェクトや未検証のイベント値を出さない。

取得層の失敗詳細 `detail`（Phase 1A・対象は `arxiv`・`durability`・`hf_hub`）は次の列挙値5種に限定し、成功時は省略する。予行の入力欠落は合成する分岐だけで確定し、矛盾時や出所不明時は `UNCLASSIFIED` とする。既存の `reason`・`cause`・状態遷移・再試行・費用・公開API契約は変更しない。

| `detail` | 意味 |
| --- | --- |
| `REHEARSAL_NO_INPUT` | 予行（`SIM#` 等）の合成元で入力欠落を確認 |
| `TRANSPORT` | 接続失敗・タイムアウト等の通信例外を直接捕捉 |
| `HTTP_STATUS` | 許可外のHTTPステータス応答を直接確認（例: 503） |
| `INVALID_FORMAT` | 応答ヘッダー・サイズ・JSON/RSS構造等の形式不正を直接確認 |
| `UNCLASSIFIED` | 出所不明の失敗・由来不明の `None`・診断値の矛盾 |

1回の取得試行の終端で最大1行、ジョブ例外は別に最大1行だけ出力し、層ごとに再出力しない。1行は改行込みUTF-8で1,024バイト以内とし、超過時は任意項目を落として収める。DBには既存の確定書き込み（`TRY#`・`RUN#`・`SCHEDULED`）にだけ相乗り付加し、追加テーブルや追加書き込みは行わない。ログ構築・出力に失敗しても原処理の結果・状態遷移・再試行・監視への失敗通知を変えない。なお、本文の途中切断は `arXiv`（ソケット・タイムアウト経路）では `TRANSPORT`、`safe_get` の非タイムアウト時の長さ不一致では `INVALID_FORMAT` とし、前プロセスの中断試行を回収する終端確定（`_check_active`）では `UNCLASSIFIED`（`elapsed_ms` 省略）とする。

`UNEXPECTED` の診断では `reason` に加え `error_type`、`module`、`function`、`line` を許す。例外の型名は許可したモジュールに限定し、その他は `Exception` とする。発生箇所は最後に通った自作コードの名前と行番号だけを使い、パス・変数・引数は除く。

ハンドラー全体で `Exception` を捕捉し、既知の失敗は個別コードへ、想定外は `UNEXPECTED` へ変換する。例外本文・スタックを出さない。保存できるときは失敗を記録し、成否不明時は[03の処理別の規則](03-run-control.md#states)に従う。記録に失敗した場合も監視が欠けた完了記録を検知できるようにする。

## 試験例

| ID | 入力 | 期待値 |
| --- | --- | --- |
| T01-時刻 | `2026-12-27T15:00:00Z` の取得枠を15分後に再開 | `20261227T1500Z` のまま。日本時間では28日0時。 |
| T01-用途 | 講座AWS用の設定にローカル接続先を指定 | `CONFIG_INVALID`。DB・RSSへの接続0回。 |
| T01-代替 | ローカルで両スイッチを切った試験、片方だけ有効、両方有効な `dev`、両方有効な許可済み `observe` | 順に固定入力、拒否、拒否、観測専用DBに保存。通信は模擬し、最後の例だけRSSへの要求が1回。 |
| T05-ログ | 架空の秘密文字列を含む例外を発生させる | ログ・応答・通知に文字列もスタックも出ない。固定コードと未完了状態から失敗を検知できる。 |
