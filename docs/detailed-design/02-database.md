# 02 データと権限

対象 [F01](../requirements.md#f01)・[N06](../requirements.md#n06)・[N07](../requirements.md#n07)　｜　基本設計 [04 データと権限](../basic-design.md#records)・[08 用途の分離](../basic-design.md#evaluation)　｜　実装 `src/pjt03/adapters/`　｜　試験 [T01](../requirements.md#t01)・[T05](../requirements.md#t05)・[T11](../requirements.md#t11)

<a name="purpose"></a>

## 用途ごとの読み書き

テーブル名は `pjt03-{env}-{purpose}`。`env` と `purpose` は[起動時の設定](01-common.md)から決める。先行収集では `pjt03-course-observe` を使う。[代替観測](10-infrastructure.md#observation)の `pjt03-local-observe` は試験と異なるDBディレクトリに置く。後続の用途は使う直前に作成する。

| `purpose` | 読み書きを許す範囲 | 拒否する処理 |
| --- | --- | --- |
| `dev` 開発 | 自作入力、12月13日18時以前の許可済み実記事。観測終了後の追加は[分離条件](../requirements.md#separation)を満たすものだけ。 | 観測用テーブルの直接参照、未確定の候補の利用 |
| `observe` 観測 | [観測枠](04-collection.md#window)のメタデータ保存、機械集計。許可がある場合だけ[比較資料](#materials)を別表に書き込む。 | 観測表への説明文・本文保存、比較資料の閲覧、生成、投稿、個別記事の表示 |
| `compare` 作業時間比較 | 事前に固定した群と資料だけ。計測開始後に指定した方式で利用。 | 開始前の個別記事・資料閲覧、手作業中のモデル利用、全計測前の対象外率の一括判定 |
| `candidate` 評価候補 | 期間内の記事の記録、URL照合と人による分類 | 分割前のモデル利用・埋め込み・配信 |
| `tune` 調整 | 確定した調整用だけでモデル比較・設定変更 | 最終評価用の参照 |
| `final` 最終評価 | 記事・正解・設定の固定後に初回出力を保存。採点時だけ正解を結合。 | 未固定の実行、初回結果の上書き、正解のモデル入力 |
| `daily` 通常配信 | 通常配信用の候補、承認した掲載版 | 比較用の出来事、評価終了前の最終評価用の出来事の流用 |

**実装との対応**　現在のF01は `Settings`、`Collector.collect`、`parse_feed` などで `dev`・`observe`・`candidate` の境界を検査する。ローカルで実取得できる観測入口は `observe` のみ。比較資料の保存は個別に許可した `cs.CL` の要旨に限定する。比較実験での閲覧は別の処理とする。[A04の単発テスト](09-web-admin.md#probe)はDBを開かず、設定と待機期限のみを端末側で管理する。設定変更で確定済みの取得版や評価の固定集合を変更しない。

後続機能を含む共通判定の設計では、`authorize(context, operation, item) -> None` は接続前に用途・実行経路・テーブルを、各書き込み前に記事の公開日時・入力の由来・利用可能な操作を照合する。未設定、用途違い、必要な確定記録の欠落は `PURPOSE_DENIED`。取得専用ロールは他用途のテーブルを読めない。ローカル試験では同じ用途名でも `local` の空テーブルを使い、実際の観測・評価の記録を読み込まない。

用途を移す場合は、確定した対象ID・版・移動元・移動先・判定日時・対象一覧のハッシュを残し、別の処理で許可した項目だけを複製する。比較用の選定が締め切られるまでは全観測分を隔離する。選定後も[同じ出来事の別報道](../requirements.md#f08)を開発用に移さない。

<a name="grants"></a>

## モデル送信と配信の許可

`Permissions.check(event, now, expected, channel)` は出典順の許可版ハッシュの組を返す。初回のみ `expected=None` で全版を取得する。台帳の照会不能は `REGISTER_UNAVAILABLE`、許可不足は `PERMISSION_DENIED`、合致していた版からの変更は `PERMISSION_CHANGED` とする。取得元の `allow_model_input` だけでは送信できない。

| 値 | 検査 |
| --- | --- |
| `source_hash`、`policy_id`、`revision`、`basis` | 取得元の設定指紋と許可記録のIDが一致し、正の改訂番号と根拠URLがある。許可を戻すときも番号を進める。 |
| `expires_at`、`purpose`、`fields` | `now_ms < expires_at`。用途と欄が一致する。架空経路は `dev` と見出し・説明文に固定。取得日時と架空URL、説明文のハッシュも検査する。 |
| `destinations` | 各送信先の事業者、プロジェクト、料金区分、保存、キャッシュ、不正利用監視のプロファイルを照合。片方でも不明なら選定前に終了する。 |
| `web`、`slack` | 編集・承認時には両方を確認。閲覧はWeb、通知時には両方を再確認する。片方の変更でも承認時の許可版との不一致を検出する。 |

架空経路の `Grant` はメモリで差し替え、全項目の正規化JSONのSHA-256を固定する。実運用の台帳は確認日と操作別の許可も管理し、同じ許可版を承認・掲載の条件付き更新で確認する。[A04の収集設定](09-web-admin.md#registry)から自動で許可を発行しない。

<a name="materials"></a>

## 2月の比較に使う資料

**先行収集の既定はメタデータだけ。** [04の取得条件](04-collection.md#arxiv)と要旨の保管許可の両方がそろったときだけ、同じRSS応答から要旨を取り出す。一般の説明文・本文は対象外。

| 場所 | キーと内容 |
| --- | --- |
| `pjt03-{env}-observe-materials` | `pk=ITEM#{source_id}#{article_id}`、`sk=INPUT#{version_id}#{material_id}`。`kind`（`description`）、許可範囲の平文 `text`、`policy_id`、`captured_at`、`expires_at`（UTCミリ秒）、`ttl`（同じ期限のUTC秒、数値）。 |
| 観測表の `PART.items` | 任意の `material` に `material_id`、`kind`、`captured_at`、`policy_id` を記録。要旨は含めない。参照がなければメタデータだけ。 |

- `material_id` は `[kind, text, policy_id, expires_at]` を[04と同じJSON形式](04-collection.md#identity)で符号化したSHA-256。見出しが同じでも説明文の変更は別の入力になる。許可された範囲を1項目256 KiB以内で保存する。超過・欠落・保存不能は `MATERIAL_UNAVAILABLE` として数え、黙って切り詰めない。
- 収集側は資料を条件付きで新規登録するだけ。既存キーは上書きしない。`PART` から参照する前に書き込みを確定し、完了した枠の参照だけを使う。閲覧側は計測開始、対象群、操作別の許可、実時刻が期限より前であること、内容のハッシュを毎回確認する。未確定の資料も含め、利用終了・許可撤回・期限のうち最も早い時点で利用を止め、消去と残件確認を行う。
- [閲覧判定](../../src/pjt03/collection/materials.py)の `MaterialAccessContext.consent_active` は既定で `False`。現在の許可が真偽値の `True` であることを要求し、省略・不明・数値・文字列では `CONSENT_DENIED` とする。許可の期限と同時刻も拒否する。判定関数自身は台帳を読まない。比較画面からの呼び出し時には、計測中であり終了・撤回がないことを最新の記録で確認してから許可を渡す。
- 6群を決める際に、対象記事ごとに基準時点で利用できた版、資料参照の有無と許可範囲を固定する。後日の別版やリンク先の現在の本文で補わない。人とツールには[同じ規則](../requirements.md#work-comparison)を適用する。手作業ではモデルを呼ばない。

**期限と消去**　取得可能期間は12月27日まで、保管の上限は2027年2月12日0時（日本時間）。[DynamoDBの保存時暗号化](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/EncryptionAtRest.html)を使用する。[TTL](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/TTL.html)は削除まで数日かかる場合がある。期限に達した行は残っていても利用不可とする。消去担当は収集を停止したうえで、本文を表示せず、対象件数・消去件数・残件・確認時刻を非公開の記録に残す。残件や確認失敗があれば完了としない。 比較終了の消去には[比較・照合の記録と定期起動の確認](10-infrastructure.md#material-cleanup)を必要とする。

<a name="discoveries"></a>

## 通常配信での発見記録（追加設計）

通常配信表で `pk=DISCOVERY#{配信日}#{経路ID}`、`sk=HIT#{外部IDのハッシュ}#{版}` とし、[04の候補項目](04-collection.md#discovery)、取得枠、設定版、許可期限を保持する。同一枠内の再検出は要求IDの集合に加える。枠をまたぐ既出判定は `pk=SEEN#{経路ID}#{外部IDのハッシュ}`、`sk=VERSION#{版}` の初回記録と照合する。初回は両行を条件付きで同時に確定し、再検出でも新規件数を増やさない。

追加3経路の要求は同じ配信日のパーティションの `RUN#{要求枠}` に記録する。`DISCOVERY_CURSOR` には前回の成功日と次回取得可能時刻、`DISCOVERY_STOP` には提供元の停止・待機、`PRIMARY_CURSOR` には許可したURLごとの取得間隔を保持する。版の既出判定は保存許可期間内に限る。検索の見出しの表現差やモデル一覧の順位変動だけでは版を変えない。arXivは従来の収集記録を再利用する。

製品ごとの利用許可は `SETUP/READY` の `release_grants` に、出典確認の識別子をキー、権利情報のダイジェストを値として登録する。`NEWS` の承認対象に権利情報を含め、公開時は設定の版も照合する。撤回時は許可の削除、記事の非表示、確認用資料の消去、`DECISION` の記録を同時に確定する。

運営者用の一覧は `pk=DISCOVERY_BOARD`、`sk=配信日`。設定のハッシュ、用途の許可版、経路別集計、表示する候補と参照、確認依頼だけを保持する。最大100件で、論文だけで枠を埋めない。候補作成時に245,000バイトまでに絞り、登録時は330,000バイト超を拒否する。資料本文・検索応答・編集入力は保存しない。利用期限は許可期限と配信日6時45分の早い方。物理削除はTTLに委ね、期限後は一覧の読み出しも照合もしない。

<a name="intake-attempt"></a>

**公式RSS単独取得の記録（[本人限定](04-collection.md#product-intake-next)）**　試行対象がある配信日だけ、`DISCOVERY_BOARD` に `feed_attempt`（許可版の識別子・状態・件数）を1件置く。候補が0件でも記録する。取得前に許可版と未着手を条件に `STARTED` を保存できた場合だけ通信する。履歴不足は `HISTORY_UNAVAILABLE`、満枠は `AUTO_LIMIT` として通信しない。成功は `DONE` と単独で新規追加した候補数、失敗は `FAILED`、成否不明は `OUTCOME_UNKNOWN` とし、成功以外の件数は空欄。中断後に残った `STARTED` は結果不明として扱い、同日再送しない。一覧のサイズ・期限を守り、状態と件数のみを日次集計に転記する。

継続許可は `SETUP/READY.feed_rules` に格納する。単一ページ指定の `page` と版番号なしの `unversioned` は任意の真偽値とし、旧登録で省略した属性は補わず、登録IDを保つ。登録内容・確認時刻・設定版・運転許可・発見計画からIDを作り、発表ごとの指紋に `rule_id` を含め、原稿の権限にも同じIDと短い方の期限を固定する。自動照合の開始は `DISCOVERY_BOARD.auto_started` を取得前に条件付きで確定する。当日依頼と許可の指紋は同じトランザクションで保存する。設定か候補一覧の版が変わった場合は古い結果を書き込まない。撤回後に同じ条件を再登録しても新しいIDとなり、過去の権限は戻らない。

一次資料の確認時は `EVIDENCE#{配信日}` と出来事IDで発見記録への参照、許可の指紋、根拠の版とハッシュを固定する。発見記録から出来事への逆引きは処理中の `Batch.references` を使う。

原稿には発見記録への参照と、別途審査した代表・関連出典の版、許可版、引用位置、帰属表示を結び付ける。発見記録を審査資料に転用しない。応答全文や秘密情報は格納しない。期限・撤回の検査を読取時にも行い、期限後は削除待ちでも使わない。

**日次短報の追加項目（既定は無効）**　`SETUP/READY.record_grants` は未設定なら空とする。[公開記録の利用範囲](04-collection.md#release-record)ごとに許可版を発行する。許可の `updates` には確認済みの機能名を英語で列挙する。許可は `grant_id(binding, rule)` で版に結び付け、管理者が信頼できる経路で設定する。取得時に審査資料を `CACHE / BRIEFS#{配信日}` に切り出し、候補一覧の内部データ `record_versions` に版を固定する。複数モデルをまとめるときはモデル名の正規化順で先頭の記録に残りを `companions` として添付し、全記録から一つの版を計算する。出典には全記録IDを併記する。単独モデルの保存形式は維持する。締切後に `record_drafts` と `release_grants` に出来事ID・版・根拠の種類・出所・許可の識別子を結び付ける。`note` を発見一覧・ログに残さない。審査用データは従来の製品資料と同じ期限で消去する。許可の失効・撤回時は対象版を参照する全記事で読み出しと掲載を止め、再登録で旧承認を復活させない。

<a name="keys"></a>

## F01のキーと属性

パーティションキー `pk` とソートキー `sk` は文字列。以下で `s` は取得元ID、`k` は[予定枠ID](01-common.md#clock)、`a` と `v` は[記事IDと取得版](04-collection.md#identity)。`n` は1始まりの試行番号、`i` は0始まりの6桁の連番。時刻は整数ミリ秒、金額は整数マイクロ米ドルで保存する。

| `pk` | `sk` | 属性と読み方 |
| --- | --- | --- |
| `SRC#{s}` | `STATE` | `revision`、`active_slot`、`next_expected_at`、`next_allowed_at`、`last_success_slot`、`last_success_at`、`snapshot_slot`、`etag`、`last_modified`、`force_unconditional`、`unobserved_since`、`last_channel_at`、`blocked`、`blocked_reason`。取得元ごとに1件。 |
| `SRC#{s}` | `RUN#{k}` | `status`、`owner`、`lease_until`、`resume_count`、`attempt_no`、`retry_at`、`reason`、`cause`、`config_hash`、`code_rev`、`source_hash`、`dependency_hash`、`started_at`、`end_at`、`completed_at`。日別の号を解析したら `channel_at` と `issue_state`、arXivで生成日時があれば `channel_built_at` を加える。停止予定がある場合は `block_after_finish`、手動で閉じた場合は `closed_from`、`close_reason`、`evidence_id` を追加。取得元別に枠の範囲で検索する。 |
| `JOB#{s}#{k}` | `TRY#{n}` | `status`、`reason`、`reserved_at`、`finished_at`、`http_status`、`bytes`、必要なときだけ `warning`、`part_count`、`manifest_hash`、`cost_day`、`reserved_micro_usd`、`actual_micro_usd`。試行番号を再利用しない。 |
| `JOB#{s}#{k}` | `PART#{n}#{i}` | `digest`、対象記事の `items`、重なりの判定用の `url_hashes`。arXivの `items` は[版と告知区分](04-collection.md#arxiv)を取得枠ごとに保持する。試行別に保存し、別の試行のページを混ぜない。本文・XMLは含めない。 |
| `ARTICLE#{a}` | `META` | `canonical_url`、`first_seen_at`。正規化した同じURLで1件。 |
| `ARTICLE#{a}` | `VER#{v}` | `source_id`、`title`、`published_at`、`fetched_at`、`categories`、`first_slot`。arXivは `source_version`、`announce_type`、`date_kind` を持ち、改訂のときだけ `updated_at` を加える。取得版は変更しない。別の取得元からの出現はその枠の `PART` で追う。 |
| `SRC#{s}` | `GAP#{k}` | `from_at`、`to_at`、`reason`、`status`（`OPEN` / `RESOLVED`）、`evidence_id`、`resolved_at`。未解消の期間を選別する。 |

**講座AWSでの評価候補**　[運営用CLI](../../infra/candidate/README.md)は先行観測の終了を確認して旧表を読み、候補専用表に以下の記録を作る。旧表は変更しない。

| キー | 記録と確定条件 |
| --- | --- |
| `SETUP / READY` | 許可の `grant`・期限、`comparison_hash`・`exclusion_hash`。初回の `STATE` と同時に作成。許可が変わった場合や `revoked` があれば予約・保存を拒否する。 |
| `INBOX#cs.CL / STATE` | 待機期限、処理中の枠、実行権の期限、停止理由。旧表から移すのは `next_allowed_at` のみ。 |
| `INBOX#cs.CL / RUN#{日付}`・`TRY#{日付}#{試行番号}` | 実行権と試行予約を同時に確定。受信後に試行を `RECEIVED` とし、保存結果不明時は実行記録を再読する。最終補完の枠は日付に `CLOSE#` を付ける。 |
| `INBOX#cs.CL / ITEM#{日付}#{位置}` | 1ページ32件まで。識別子、表題、URL、版、公開・取得日時、要旨の照合用ハッシュ。書き出しは `DONE` の枠だけを対象に、全ページのハッシュを検証し、版違いも含め除外リストを適用する。 |

**ローカルの模擬移行**　12月28日0時以降に旧処理の停止を確認し、取得元単位で実行する。旧表に処理中の枠があれば、固定入力の保存または旧枠の失効を先に処理する。取得元の状態が読めなければ移行しない。旧表の版一致を条件に `retired_at` と `handover_id` を記録し、同じトランザクションで新表に初回の `STATE` を作る。旧表の取得処理は以後の予約を拒否する。

- `handover_id` は旧表、新表、取得元キー、切替境界の配列をUTF-8のJSONにして求めたSHA-256。同じIDが両表にあれば完了済みとして更新しない。異なる移行記録や既存の移行先は競合として止める。
- 引き継ぐのは `blocked`、停止理由、`next_allowed_at`。新表は `force_unconditional=true`。記事、URL集合、条件付き取得のヘッダー、観測中のモデル入力は複製しない。
- `next_expected_at` は同じ用途内での次の予定枠。起動が丸ごと抜けたら未確認区間の先頭を残す。再開後の304だけでその区間を解消しない。

`STATE.revision` は初期値0の整数。成功位置・保留・実行枠を変更するときは読み取った版との一致を条件に1増やす。初回の `blocked` と `force_unconditional` は偽。日時と識別子は保管済みの値がある場合だけ使う。

`RUN` には保存進捗 `staged_attempt`、`part_count`、`manifest_hash`、`next_item` と、`fetched_at`、`oldest_at`、`newest_at`、`overlap_count`、`counts`、資料の保存件数 `material_saved` と未保存件数 `material_unavailable`、応答の `etag`・`last_modified` を持たせる。`counts` は[04の結果形式](04-collection.md#source)を使う。未知の値は属性を省き、0と区別する。日別の入力は取得元別の完了枠の `staged_attempt` から同じ試行番号の `PART` をたどって復元する。304の枠で過去の件数を再加算しない。

有料処理を始める時点でのみ、用途をまたぐ予算表 `pjt03-{env}-cost` を使う。`pk=DAY#{YYYY-MM-DD}`、`sk=TOTAL` に `limit_micro_usd`、`reserved_micro_usd`、`spent_micro_usd`、`revision` を置く。日付は予約時の日本時間。F01の無料RSS取得には予算表への権限は不要。

固定応答の編集試験は `dev` 専用テーブル内で同じキーを用い、全試行に `simulated=true` を付ける。日次の支出と配信別の集計を分ける。以下の各行には `revision` を持たせる。

| pk | sk | 検査・記録対象 |
| --- | --- | --- |
| `DAY#{予約日}` | `TOTAL` | 予約時刻の日本時間で日付を決める。設定済みの上限が途中で異なる場合は予約不可。 |
| `EDIT#{配信日}` | `RUN#{key}` | `status`、`attempt_no`、必要な場合に `retry_at`。`key` は出来事ID・工程・要求ハッシュの配列のSHA-256。 |
| 同上 | `TRY#{key}#{試行番号}` | 状態、対象、工程、モデルと単価、要求ハッシュ、予約日時、予約日、予約額。精算時は結果、完了時刻、使用量、結果ハッシュ、精算額、超過額。原文や応答本文は含めない。 |
| 同上 | `PENDING#{hash}` | 出来事IDと工程の組のSHA-256を使う。処理が未確定の間は `active` に要求を識別するキーを置く。設定や指示文を変えても同じ工程を再送しない。 |
| 同上 | `DRAFTS` | 配信日ごとに生成開始済みの出来事IDを記録。12月25日分以降の日次処理では7件目以降も記録する。初回の費用予約と同時に追加し、保留後も残す。別版への修正は同一IDとして扱い、費用は各回で確保する。 |
| `CACHE` | `SPARES#{配信日}` | 未生成候補の順位、選定結果、許可と根拠。遅くとも配信当日6時45分に利用停止。補充時は候補の消費と原稿・判定履歴の更新を一括で確定する。 |
| `CACHE` | `SPARE#{配信日}#{内容のハッシュ}` | 未生成候補の合計が240,000バイトを超える場合の個別記録。全件の保存後に順位表に参照を登録。補充時に許可、期限、IDとハッシュを照合。期限は順位表と同じ。 |
| `CACHE` | `CAPACITY#{配信日}` | 取り消した却下と補充が最後の空き枠を同時に使わないよう更新版で競合を検知する。 |
| `NEWS` | 出来事ID | `rewrite_used` で1回に制限。受付時の `rewrite_version` を生成・照合・出題の試行ごとに固定し、再開時の二重送信を防ぐ。`rewrite_from` と `rewrite_note` は処理中だけ、旧稿 `previous` は審査期限まで。判断記録の `edition` は原稿番号、`revision` は保存時の競合検査に使う。 |

`Budget.totals(day)` は 固定応答の `TRY#` 行から精算済み額と未精算予約額を別に返す。0時をまたいだ再開でも同じ配信日の費用となる。実運用では用途をキーに加え、共通の予算表と用途別の表をまたぐトランザクションを別途試験する。

<a name="probe-cost"></a>

**接続試験の実費**　手動の実接続では永続化した DynamoDB Local の `pjt03-local-dev` に次のキーを設ける。各行を版条件で保護する。`Budget.totals(day, simulated=False)` だけが実費とその未精算額を返す。

| pk | sk | 用途 |
| --- | --- | --- |
| `PROBE_DAY#{予約日}` | `TOTAL` | 全社の実費・予約・上限。上限はその日の初回予約時に固定する。 |
| `PROBE#{試験日}` | `RUN#{key}`、`TRY#{key}#{試行番号}`、`DRAFTS` | 日本時間の日付。実送信のキーは事業者を含む出来事ID・工程・nullの配列から計算。要求ハッシュは別に保存し、設定変更による再試行回数のリセットを防ぐ。 |
| `PROBE_PENDING` | `PENDING#{出来事IDと工程のハッシュ}` | 送信前に確保し、精算時に解放する。日付に依存せず、未精算の間は同一記事・事業者・工程の再送を止める。 |
| `PROBE_STOP` | 事業者 | 認証・請求の拒否、予約額の超過は精算と同時に停止。別の要求や翌日にも適用する。通常のコマンドに自動解除は設けない。 |

**開発用論文の試験**　`PilotLedger` は専用の表 `pjt03-course-paper-pilot` に上記の有料試験用キーを置く。収集の設定から選べない。追加の `PILOT / ONCE` に対象一覧・コード・論点・許可のハッシュ、目的、送信先、期限、実行中フラグ、完了時の累計を置く。例外的な[未送信分の続行](03-run-control.md#paper-budget)では、先の完了記録を `PILOT / FIRST` に一度だけ保存し、同じトランザクションで `ONCE` の版を更新する。要旨・生成結果・認証情報は表に含めない。

F01にはGSIを作らない。`GetItem` と `Query` で元のテーブルを[強い整合性で読む](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/HowItWorks.ReadConsistency.html)。一覧は [`LastEvaluatedKey`](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Query.Pagination.html) がなくなるまで取得する。論点検索のGSIはD03の実装前にこのファイルで定義する。

<a name="commit"></a>

## 保存の境界

[実行権と状態](03-run-control.md#states)の条件は各トランザクションの `RUN` 更新に含める。競合時は元の行を読み直し、旧実行や同じ進捗の二重加算を拒否する。

1. **入力の固定**　200の解析後、対象記事を記事ID・版の順に固定する。予定ページ数と全体ハッシュを試行の `TRY` に記録し、正規化済みのメタデータと全フィードのURLハッシュを分割し、属性名込みで1行256 KiB以下の `PART` に保存する。全ページの件数とハッシュを照合してから `RUN.staged_attempt` と `STAGED` を同時に確定する。途中で停止した場合も、同じ試行の件数・全体ハッシュを復元して照合できればその入力を使い、未完成と確認できた断片は無視する。DB自体を読めない間は再取得を保留する。未完成の入力からは後続処理を開始しない。
2. **記事の保存**　`next_item` が指す1件について、未登録の `META`・`VER` を条件付きで追加し、同じトランザクションで保存位置と件数を更新する。既存なら一致を確認した行を再作成しない。新規・更新・既知を分ける。クラッシュ後は固定済みの入力と保存位置を読み直す。
3. **完了**　全件保存済みの条件で `RUN` の完了、`STATE` の成功位置・条件付き取得用の値、必要な `GAP` をまとめて確定する。`active_slot` と実行権を解放する。後続に渡すのは完了枠の参照だけ。304と空の応答の扱いは[04](04-collection.md#response)に従う。

[TransactWriteItemsの制約](https://docs.aws.amazon.com/amazondynamodb/latest/APIReference/API_TransactWriteItems.html)に従い、同一項目に対する条件検査と更新は1操作にまとめる。記事ごとに保存するため、再開の単位も1件となる。

## 試験例

| ID | 操作 | 期待値 |
| --- | --- | --- |
| T01-部分保存 | 2件中1件を確定後に停止し、実行権の引き継ぎ後に再開 | 再取得0回、残り1件だけ保存。成功位置は2件目の後で進む。 |
| T01-更新 | 同じURL・同じ版、続いて見出しを変えた版を登録 | `META` は1件、`VER` は2件。旧版を復元できる。 |
| T05-競合 | 同じ `next_item` で二つの更新を競合させる | 進捗と件数は1回だけ増える。手元は競合例外を模擬し、講座AWSでの結果と分ける。 |
| T11-隔離 | `dev` の入口から `observe` を読む、`candidate` を生成に渡す | どちらも `PURPOSE_DENIED`。対象の読み取り・生成は0回。 |
| T05-入力の混在 | 初回の2ページ中1ページを保存後に停止。再取得時は別の2ページ | 2回目のページだけで件数とハッシュを照合。初回が全ページ保存済みなら再取得0回。 |
| T11-比較資料 | 説明文の保存不可、計測開始前、期限ちょうど、同じ見出しで説明文だけ変更 | 順に資料書き込み0件、閲覧拒否、閲覧拒否、別の `material_id`。採用済みの参照は変えない。 |

本人限定の `NIGHT.preferred_products` は[生成時に同順位で優先する製品発表](05-editorial.md#draft-ties)の出来事IDを最大2個保持する。未決定は属性なし、選定後に該当なしなら空配列。本文や選定理由は含まない。

本人用の `NIGHT` は有効な追加経路別の `route_outcomes` と設定のハッシュ `route_plan` を保持する。未取得を0件と数えない。`DISCOVERY_BOARD` の許可・計画・配信日が一致する場合だけ件数と成否を転記する。平日最初の空応答の試行番号を `RUN.empty_attempt` に残し、次の確認時刻を `retry_at` に記録する。完了した号は再取得しない。

`NIGHT.pipeline` は選定が完了した `DONE`・`PARTIAL` の最終回について[工程別の整数件数](../../src/pjt03/daily/pipeline.py)を保存する。各候補の終点は `excluded / selection_hold / deferred / generation_hold / judge_hold / validation_hold / check_error / passed` の一つ。`repaired` と `repaired_passed` は内数、夜間処理の開始前から枠を使っていた `previous` は外数。照合に進んだIDは実行中だけ保持する。再開時は再選定した行について照合結果のキャッシュ利用も含めて数え直す。夜間処理で保存した通過原稿には同じ書き込みで `NEWS.night_pass`（配信日 `day`、自動修正の有無 `repaired`）を付ける。再開時は同じ許可・配信日の保存済み通過分を一度だけ加算し、既存枠から除く。保存後の却下は掲載枠を空けるが、照合結果は維持する。過去の行への追記はしない。

本人限定の製品ニュースでは、`repair_comparison` に初稿のみの `resolved`、両版の `persisting`、修正稿のみの `added` を残し、夜間処理では比較成立件数 `pairs` も記録する。比較不成立は0件の成功と区別する。

`CACHE / RELEASE_HOLD#<配信日>#<出来事ID>` の `draft` に、製品の保留原稿・根拠・選定結果・指摘・許可版・修正履歴を隔離する。閲覧用IDはこのキーと許可から作り、通常の原稿IDと分ける。期限は審査期限、出典公開から72時間、出典許可期限、運転許可期限の最短。期限切れ・撤回時は読み書きできず、既存の期限切れ処理とTTLで削除する。全文照合に通った場合は保留原稿の除去、枠の確保と未承認の `NEWS` 登録を同じ取引で行う。

製品の新規原稿は専用のGoogle Cloud経路を除き、`NEWS.release.rights.announcement_key` を許可のハッシュに含める。権限確認や証拠の流用にこの比較キーを使わない。

<a name="early-counts"></a>

## 本人限定のRSS取得件数

本人限定の取得では `INBOX#cs.IR / TRY#{日付}#{試行番号}` の成功時に、取得記録の確定と同時に `feed_counts` を保存する。RSS総数は `received`、[除外理由](04-collection.md#early)は順に `outside_window`、`not_new`、`other_primary`、`cs_cl`、`invalid_category`。解析保留は `held`、重複または同一論文の除外は `duplicate_or_vetoed`、保存対象は `accepted`。値はすべて整数で、除外項目の識別子や文章は含めない。過去の記録でこの属性がない場合は内訳不明とする。

<a name="operator-quality"></a>

## 運営者の判断と保留初稿

論文の `REVIEW` は照合時の保留理由 `reason` に任意の `check_origin` を添える。主張の照合で明示的に保留を返した `JudgeHold` は `judge`、同じ検査内のその他の `Hold` は `validation`。再処理時は古い判定元と数値の診断を引き継がない。製品は `DISCOVERY_BOARD.view.items[]` に `reason=DRAFT_HELD` と `check_reason`・`check_origin` を記録し、論文の点検表に追加しない。

[記録処理](../../src/pjt03/daily/quality.py)は現行の許可と版を照合する。許可ごとに配信表の区画を分ける。

| pk / sk | 内容と境界 |
| --- | --- |
| `NEWS` / 出来事ID | 照合済みの原稿は [`proof_binding`](06-delivery.md#daily-proof) を持つ。照合指示は論文用と公式発表用を区別し、実際に用いた指示文のハッシュを `judge_profile` に含める。 `operator_log` に操作前の版、操作、時刻、変更項目名、秒数、本人とAIの判定、照合モデル・推論設定・指示文のハッシュ、記事修正回数を追加し、原稿と同時に確定。画面の履歴には版・操作・時刻・変更項目名・秒数・本人判定だけを返す。 |
| `REVIEW` / 出来事ID | 配信日、許可、見出し、論文の版、選定結果、AI関連カテゴリの有無、状態と理由。点検時に `inspected_at` を加える。 |
| `INSPECTION` / 配信日 | 許可、出来事ID、点検前の版、誤除外の真偽、作業秒数、記録時刻。同じ許可が有効で、対象の版が一致し、同日の点検が未登録の場合のみ、対象行と同時に確定する。点検行のTTLは許可期限と対象行の保存期限の早い方。対象行の期限は延長しない。撤回時は両行を削除する。 |
| `QA_HOLD` / 出来事ID | 根拠不足、矛盾、考察の飛躍、前提不足で照合が止まった初稿を `AUDIT` として隔離。要旨を含む確認用データは判定時に除去。未判定分も配信日7時15分と許可期限の早い方で閲覧を止め、期限処理とTTLで削除。 |
| `QA_SCORE` / 出来事ID | 判定と同時に原稿を含まない集計用の記録を確定。許可期限をTTLとする。撤回時には保留初稿とともに削除対象にする。 |

<a name="delivery-grants"></a>

## 配信表と利用許可

[OperationsLedger](../../src/pjt03/common/config.py) は既存の物理表 `pjt03-course-operations-early` を全期間で使う。名前の末尾は互換性のために残す。表のコピー、削除、掲載済み原稿の再承認は行わない。

| 区画 | 物理パーティションキーの例 | 用途 |
| --- | --- | --- |
| 12月の本人限定許可 | `NEWS`、`SETUP`、`OWNER_PRODUCTS` | 既存の承認・費用・掲載記録をそのまま参照 |
| 読者向けの許可 | `DAILY#NEWS`、`DAILY#SETUP` | 新しい許可の登録から開始。以前の承認や利用枠を引き継がない |

[Store](../../src/pjt03/adapters/dynamo.py) が取得・列挙・条件付き更新で区画を適用し、業務処理には論理キーを渡す。件数加算・期限切れ削除も同じ変換を通す。読者向けの判断記録は `DAILY#DECISION` に集約し、ソートキーを `{記事ID}#V#{版}` とする。撤回時はこの区画を `Query` する。12月分の従来キーに限り、撤回時にキーと版を走査する。旧表 `pjt03-course-operations` は開発用2原稿の `DEV_PREVIEW` 専用。観測・比較用の要旨・評価候補は配信表に移さない。

## 日次原稿の鮮度と報道の照合記録

| 属性 | 用途 |
| --- | --- |
| `NEWS.freshness_version` | 新規分の `week-v1` にだけ[初回と許可済みの翌朝の168時間](06-delivery.md#age-policy)を適用する。版なしは72時間を維持する。 |
| `ISSUE.age_overflow` | 掲載枠から外れ、翌朝には繰り越し期限を超える件数。 |
| `DISCOVERY_BOARD.media_attempts[rule_id]` | 媒体規則ごとに取得の試行と結果を記録し、直接収集の参照と許可を照合する。 |
| `NEWS.release.rights.coverage_key` | 報道と他の出典の重複確認に使う。報道かどうか、提供元、製品、正規化した数値版を含む。既存原稿を変更しない。 |
