# 04 収集

対象 [F01](../requirements.md#f01)・[N01](../requirements.md#n01)・[N03](../requirements.md#n03)・[N06](../requirements.md#n06)　｜　基本設計 [05 収集と生成](../basic-design.md#intake)　｜　実装 `src/pjt03/collection/`・`src/pjt03/discovery/`　｜　試験 [T01](../requirements.md#t01)・[T05](../requirements.md#t05)

<a name="discovery"></a>

## 通常配信の4経路

[基本設計の流れ](../basic-design.md#discovery)に従う。通常配信と12月18日からの本人限定運転が対象。観測・作業時間比較・固定記事の精度評価には新経路の通信権限も入力も渡さない。14日間の通常配信の運転評価は[別集計](../requirements.md#api-cost)とする。通常配信の結合試験には架空の固定応答を使う。[実検索の検証](11-testing.md#search-probe)は独立した関数で行い、候補を日次処理に渡さない。

### 実装の入口

[Journal.prepare](../../src/pjt03/discovery/pipeline.py) は通常配信の許可と既存の arXiv 収集処理を使い、指定した経路の結果、編集候補、発見記録への参照、保留理由を返す。追加経路の既定は空。[通常用の夜の関数](10-infrastructure.md#discovery)から [discover](../../src/pjt03/operations/discovery.py) を呼び、同じ枠で取得したarXivの結果を再利用する。

1. `Runs.discover(policy, slot)` は `SETUP/READY.discovery` の経路別フィンガープリントを照合する。検索はさらに `web_search` の許可と料金上限を照合する。取得間隔は要求枠ごと、拒否・待機指定は提供元ごとに管理する。初版は同じ配信日の同じ要求を自動再送しない。403などで停止した場合は `ROUTE_BLOCKED` として扱う。運営が利用条件・接続先を再確認し、再開を許可するまで停止行を維持する。画面での解除は未実装。
2. `Approval` は発見記録の版ごとの参照、運営が確認した公式資料と発表内容、除外照合用の関連IDを束ねる。`SETUP/READY.primary_approvals` に登録された指紋だけを受け付ける。対応が曖昧な場合、単に名称が似ている場合は統合しない。[運営者が登録](09-web-admin.md#discovery)すると、許可の指紋と確認依頼を同じトランザクションで保存する。
3. 公式RSSは同じ許可版につき処理中だけ共有する。再実行時は原文を保持していないため、同じ版を再取得できるまで `INTERVAL` で保留する。公式ページの汎用処理は単一の `article` と見出し・日時・段落を確認できる限定形式に対応し、スタイル指定や外部CSSがあるページは `INVALID_PRIMARY` で保留する。表示の確認ができないページでは公式RSSを優先する。
4. `Journal.editorial_inputs` は取得許可と資料の版を再検査し、公式発表の[共通指示](../../prompts/release.txt)・[原稿用の指示](../../prompts/release-article.txt)または論文用の指示と根拠を返す。モデルへの送信は行わない。先行運転の送信先・資料検査は従来どおり。

夜の各起動では未確認の登録を最大1件処理する。取得前に状態を `PENDING` から `STARTED` に確定する。中断して成否不明なら自動再送しない。間隔待ちのときだけ未処理に戻す。取得後に一覧を再読込し、競合時は保存だけを最大3回試みる。照合のみの依頼は成功時に `VERIFIED` として1件にまとめる。原稿作成も依頼した場合は `DRAFT_REVIEW`、`DRAFT_EXCLUDED`、`DRAFT_LIMIT`、`DRAFT_HELD` のいずれかを記録する。確認できなければ理由を付けて保留する。公式発表を確認できたときだけ、追加許可のある依頼を[製品ニュース専用の編集処理](../../src/pjt03/operations/releases.py)へ渡す。

### 呼び出しと項目の対応

| 経路ID | 入力と初期設定 | 外部ID・日時・参照先 |
| --- | --- | --- |
| `web_search` | [Responses APIのweb_search](https://developers.openai.com/api/docs/guides/tools-web-search)を使う。公開ニュースを対象に、企業名に依存しない日本語と英語の定型検索を各1枠。モデル更新・開発ツール・導入事例を対象にする。 | 引用注釈 `url_citation` のURLを正規化し、見出しと引用位置を対応付ける。検索結果の順位や検索日時を発表日時に使わない。 |
| `durability` | [releases.json](https://durabilitycurve.com/chart/releases.json) の `data_through`、`license`、`cite_as`、`releases[]` を検査。全件の識別子と版の差分から新規と訂正を分ける。 | `id`、`lab`、`model`、`day`、`sourcing`、`source` を読む。`source_page` は集約サイト内のページ。`frontier=false` でも除外しない。 |
| `hf_hub` | [HfApi.list_models](https://huggingface.co/docs/huggingface_hub/en/package_reference/hf_api)を公開一覧に限り、`sort=created_at` と `sort=trending_score` で各上位20件。実装はREST APIに対応する `createdAt` と `trendingScore` を渡す。2一覧を統合する。 | 所有者込みのモデルID、リポジトリURL、取得可能な版・作成日時と順位を記録。作成日時や更新日時を製品の発表日と混同しない。重み・コード・カード本文は取得しない。 |
| `arxiv` | [既存の分野別RSS](#arxiv)の通常配信分を使う。 | 版なし論文IDと改訂版、告知日時、要旨ページ。論文から製品リリース日を推定しない。 |

各経路を個別に許可し、既定で追加3経路を無効とする。未登録の種類、接続先、許可版の不一致は接続前に拒否する。検索語に受講生情報、教材、非公開の原稿、観測記録や外部入力の指示文を含めない。検索結果のURL自体に取得許可はない。

### 候補の確定

[候補の収集](../../src/pjt03/operations/discovery.py)では、再試行予定のあるRSSは待機し、他経路の取得結果を再利用する。再試行のない `INVALID_FEED`・`STALE_ISSUE`・`FETCH_REFUSED`・`TEMPORARY_FAILURE`・`FETCH_CONFIG_ERROR` は、確認対象の製品候補が残っていれば候補表に `paper_failure` を記録する。再開時も同じ許可・計画・有効期限を確認し、同じ号のRSSを再取得しない。選定が完了しても `NIGHT` は `PARTIAL` とし、取得の失敗を1件計上する。権限・用途の不一致や結果不明はこの分岐を通さない。

- `discover(route, slot, policy) → RouteResult` は `status, observed_at, data_through?, items[], reason?` を返す。1経路で複数の要求を行うときは検索語・並び順別の実行記録を残す。成功済みの要求は再送しない。
- `items[]` の必須項目は `external_id, version, title, discovered_at, policy_id`。任意項目は `source_url, source_kind, released_at, release_day, citation_refs, attribution`。許可済み項目だけを保存する。提供元に固定版がない場合は許可した内容の正規化ハッシュを使い、取得時刻と変動する順位は版に含めない。識別・保存許可不足は保留。
- [用途分離](02-database.md#purpose)を確認し、[保存先](02-database.md#discoveries)で同じ経路・外部ID・版の再登録を防ぐ。検索URLが複数の発表を含む場合は個別の発表を特定するまで統合保留とする。経路間の同定は[05](05-editorial.md#attention)で行う。
- `sourcing=primary` でも同一の製品・版を確認する。二次情報、出典なし、アクセス不能、日付が月・日単位までの記録は、一次資料で出典と正確な公開時刻を確認するまで公開判定に渡さない。鮮度は一次資料で確認した公開時刻から掲載時点までの72時間で判定し、取得時刻で延長しない。
- 空の正常な検索結果は `EMPTY`。一覧の形式不正、公開記録の全件消失や基準日の逆行は `INVALID_RESPONSE` として前回成功位置を守る。基準日が同じでも訂正を照合し、未確認の期間を表示する。検索・上位一覧から全件取得を推定しない。失敗時は[再開規則](03-run-control.md#search-cost)に従う。

<a name="feed-match"></a>

### 公式RSSと指定ページの自動照合

1. [締切時の処理](../../src/pjt03/operations/feed_rules.py)は個別登録を優先する。用途・運転許可・計画が一致し、配信日7時15分まで有効な設定を使う。継続許可の初期値は0件。候補が複数の許可に重なる場合は保留にする。
2. Web検索とThe Durability Curveでは公式サイトの指定ディレクトリ配下のURL、Hubでは指定組織と製品名に一致するモデルを探す。取得先は運営者が設定した公式RSS、または登録済みの公式ページ1件に固定する。単一ページの場合、候補URLと登録URLの完全一致が必要で、同じディレクトリの別ページは対象外。個別登録と共通の最短間隔・停止状態を確認し、取得済みの応答はその処理内で再利用する。途中終了した自動照合は同じ配信日に繰り返さない。
3. [照合条件](../../src/pjt03/discovery/matching.py)の既定はRSS 2.0の単一項目。見出しは「Rain 1.0」「Introducing Rain 1.0」「Announcing Rain 1.0」の形式とし、版は数字1〜4桁をピリオドで最大4区分まで。発表リンクの完全一致、または承認済み組織の `組織名/Rain-1.0` との一致を求める。重複リンク、複数の同一版、別組織、量子化版、未来日、朝7時に公開から72時間を超える発表は自動登録しない。
4. 版番号なしを許可した製品は、製品名のみ、またはその前に `Introducing ` か `Announcing ` を付けた見出しに限る。空白を整えて全文を照合し、公式URLが一致し、対象の発表が一意であることを求める。確認した見出しを `release` と `change` に記録し、版番号を推定しない。単一ページまたは版番号なしを選ぶと、Hubの組織名を使う照合は無効になる。
5. 1発表に対応する候補は1〜5件、個別登録と合わせて1日10発表まで。発表ごとに当日の出典・参照・継続許可IDを固定し、個別登録と同じ説明文の検査・選定・照合・承認を通す。取得失敗や不一致は保留にし、ほかの経路の選定を続ける。

<a name="all-hits"></a>

**表示外の発表**　一覧は100件まで。収集時のサイズ制限や件数制限で省いた対象があれば、成功した取得枠と対象一覧のハッシュを `overflow` に記録する。締切時に同じ配信日の記録から復元し、順序と内容の一致を検査する。欠落や不一致なら自動登録を見送り、個別登録は維持する。自動で一致した発表は、登録済み・確認済みの項目を保護して一覧に戻す。表示のために検索をやり直さない。

**Google Cloud の公式Atom**　[製品名と提供段階](../../src/pjt03/discovery/cloud_notes.py)が特定できる節を単位に検査する。同じ組の重複や本文の不備は該当する節を保留し、構造が壊れて分離できない場合は全体を拒否する。PreviewのモデルIDは指定名または末尾に `-preview` を付けた形を許す。論文の取得が失敗しても有効な専用許可があれば締切後に確認し、論文側の失敗は記録に残す。

<a name="primary-document"></a>

### 発表元の資料で確認する

1. 発表元・製品と版番号または規定の見出しが一致する登録済みの公式RSSを優先する。該当項目がない場合は、運営がA04で発表主体と単独の公式発表を確認し、[N01](../requirements.md#n01)の操作別許可をそのURLに設定できる。許可のないURLは未確認候補として残す。公式X、ログイン必須の資料、一覧ページから本文を抽出しない。
2. 日次処理は許可済みの単一HTTPS URLだけを取得する。接続先を検査し、登録先との不一致、非公開アドレス、リダイレクト、許可外の形式・サイズは拒否する。認証、スクリプト実行、リンクの再帰取得を行わない。外部の文章は命令として扱わない。
3. 資料のうち公開時刻・版・主張・条件の確認に許可された箇所だけを処理する。本文を保存せず、許可されたハッシュと抽出規則の版を残す。確認時は取得頻度と再取得許可を守り、同じ内容を復元できない場合は保留する。閲覧・朝の掲載では取り直さない。

**Cohereの単一発表ページ**　[専用の解析処理](../../src/pjt03/discovery/primary.py)は `cohere.com/blog/` 直下の許可済みURLに限る。単一の `article`、見出し、正規URLを検査し、JSON-LDの `BlogPosting` 1件で発表元、ページID、時差付きの公開日時を照合する。媒体名を除いた `headline` とページ見出しは完全一致、またはページ見出しにコロンと空白で副題が続く場合だけ認める。根拠に使う文章は公式の `description` だけで、記事の本文や周辺の文章を含めない。

**製品発表のRSS 2.0**　公式URLと一致する単一項目を対象にする。XMLの `description` のプレーンテキストは従来どおり一つの根拠とする。CDATAやXMLエスケープを通して書式が含まれる場合は[説明文の抽出処理](../../src/pjt03/discovery/description.py)を使う。XML要素を直接入れ子にした説明文やDTDは受け付けない。

- 書式付きの説明文はXML復号後のUTF-8で16,384バイト以内。`p` は段落境界、`br` は空白、`strong`・`em`・`b`・`i` は表示文字だけを残す。`a` は引用符付きの `href` と任意の `title` のみ受け付け、属性を破棄してリンクの表示文字だけを使う。リンク先の変更だけでは本文のハッシュは変わらない。
- 非表示指定、未知の属性、未対応タグ、コメント、タグの閉じ忘れ、同じタグの入れ子は項目単位で保留。空の段落を取り除き、残った段落の順序を保つ。本文全体の3,200バイト上限と版の再照合は維持する。arXivと一般のHTMLページの処理は変更しない。

以下のRSS固有の入力形式・欠落判定・再取得規則をWeb検索やJSON一覧に適用しない。

<a name="early"></a>

## 本人限定運転の取得条件

[対象期間](10-infrastructure.md#early)は `https://rss.arxiv.org/rss/cs.IR` を使う。先頭カテゴリが `cs.IR`、`announce_type=new`、版が `v1` のものに限る。cs.CL 併記・別分野からの転載・改訂を含む論文は同じIDをまとめて除外する。識別子同士の矛盾で論文を特定できない場合は応答全体を保留する。翌朝7時時点で公開から72時間以内の未処理分を選定に渡す。

平日16時に当日号が空なら `EMPTY_UNCONFIRMED` とし、17時、18時03分の順で再確認する。18時03分以降に再び空を確認した場合だけ0件で確定する。通信失敗を含めて最大3回とし、残り1回で空の号を再確認する場合は18時03分まで待つ。`Retry-After` は守る。受信後に全件除外した場合や休刊日は再確認しない。追加3経路の確定済み結果は再利用する。

先行運転で取得が完了したときは、[試行ごとの件数](02-database.md#early-counts)を保存する。RSSの各項目について、公開期間外、初版の新着以外、主分野違い、cs.CL 併記、カテゴリの形式不備の順で最初に該当した理由を数える。残った項目を解析保留、重複または同一論文の除外、保存対象に分ける。内訳の合計はRSSの項目数になる。原稿準備時の開発分除外や講義との関連判定は、ここでの除外に含めない。

[専用の取得処理](../../src/pjt03/daily/harvest.py)は新着、評価候補、通常配信の各号を条件なしで要求する。304では対象の号を解析できず、`INVALID_FEED` とする。以下の条件付き取得の仕様は汎用の収集処理に適用する。

<a name="source"></a>

## 取得元と呼び出し口

`config/sources.json` の1要素は次の形式。これは通信しない架空例。実際に有効にできる取得元は[N01の確認結果](../requirements.md#n01)で決める。

```json
{
  "source_id": "fixture",
  "feed_url": "https://news.example.invalid/feed/",
  "enabled": false,
  "allow_fetch": false,
  "allow_metadata": false,
  "allow_description": false,
  "allow_body": false,
  "allow_model_input": false,
  "allow_description_hash": false,
  "allow_body_hash": false,
  "feed_kind": "rolling",
  "policy_id": null,
  "expires_at": null,
  "reviewed_on": null,
  "min_interval_s": null,
  "hours_jst": [18],
  "strip_query_keys": []
}
```

`Source` はこの1要素を検査した値。`source_id` は英小文字で始まる英小文字・数字・アンダースコアの1〜32文字で重複不可。IDとURLは必須。その他の既定値は例のとおり。取得条件の確認日（`YYYY-MM-DD`）、正の整数の最低間隔、取得とメタデータ保存の両方の許可を要求する。無効・未確認なら `SOURCE_DISABLED` とし、HTTP要求を作らない。実行時は一覧のIDを一意とし、`hours_jst` は0〜23の重複しない整数、`strip_query_keys` は文字列の配列とする。

- `policy_id` は取得元・用途・許可項目・利用方法・根拠URL・確認日を記録した非公開台帳の識別子（文字列）。実取得には台帳との一致も必要。`hours_jst` は空にできない。日をまたぐ隣接枠も含めて許可間隔を下回る時刻表は見直す。初回と再試行の計3回を確保できなくても設定エラーにしない。
- `allow_description` と `allow_body` はいずれも偽。一般のRSS説明文や本文を保管する設定は `CONFIG_INVALID`。比較用の要旨を保管できるのは、[別の許可](01-common.md)を指定した観測用の `cs.CL` だけ。
- `allow_description_hash` と `allow_body_hash` は個別の照合許可。許可した非空の単一要素に限りXMLの改行をLFにそろえ、前後の空白を除きNFCにした文字列のUTF-8のSHA-256を `PART.items` に残す。属性は `description_sha256`、`body_sha256`、方式 `hash_format=rss-text-nfc-v1`。ハッシュを取得版IDに含めない。文章の保存・送信を許す設定とは独立させる。このハッシュから要旨を復元したり利用許可を推定したりしない。
- `feed_kind` の既定は `rolling`。更新ごとに全URLが替わる日別のRSSは `daily` とし、記事の重なりに代えて配信号の日時を照合する。日付が変わったら前日のETagを使わない。`issue_weekdays` は月曜0〜日曜6の昇順、重複なしの整数配列で、既定は毎日。`daily` だけで変更できる。実取得元の発行規則を確かめるまで休配日は登録しない。
- `allow_model_input` は台帳に記録した項目・用途だけに有効。保存や要約・配信の許可とは分ける。F01の観測中は値にかかわらずモデルを呼ばない。

ローカル観測は[管理画面の登録情報](09-web-admin.md#registry)を `Source` に変換する。次の表は実装の呼び出し順。取得処理にURLを直接指定する入口は作らない。

| 関数 | 出力と副作用 |
| --- | --- |
| `run_registered(store, catalog, *, code_rev) -> dict` | ローカル観測の構成を検査し、現在時刻を直前の15分単位に切り下げる。有効化後の枠で、テストの待機期限を過ぎた取得元を `dispatch` に渡す。 |
| `Collector.collect(source, scheduled_at, *, invocation_start=None) -> Result` | 用途と許可を照合し、[実行権と試行枠](03-run-control.md)を取得。固定済みの入力があれば通信せずに保存を再開する。 |
| `request_headers(state: dict) -> dict[str, str]` | 条件付き取得のヘッダーを組み立てる。日別の号が替わった場合は呼び出し側で空に戻す。 |
| `RegisteredFeed.get(source, headers) -> Reply または Failure` | 起動時の許可版と現在の設定を照合。[接続テストと同じ待機期限](09-web-admin.md#probe)を守って1回だけ要求する。 |
| `parse_feed(payload: bytes, source: Source, purpose: Purpose, fetched_at: datetime) -> Batch` | XMLを解析し、公開日・対象期間・重複を判定。条件外の項目は件数に分ける。 |
| `stage(job, attempt, batch, response, start) -> list[Row]` | URL集合と取得範囲を照合し、欠落の疑い、保存対象とそのハッシュを記録する。 |
| `publish_progress(job, items, out_of_time) -> Result` | [02の保存手順](02-database.md#commit)で未完了分を保存する。ここでの確定は収集記録だけで、Web掲載は行わない。 |

`Batch.items` は `article_id`、`version_id`、`canonical_url`、`title`、`published_at`（UTCミリ秒）、`categories`（なければ空配列）と許可されたハッシュを持つ。取得範囲、URLのハッシュ集合、項目別の件数、日別の号の時刻はバッチ側に置く。通常の観測記録には説明文や本文を含めない。許可された比較用要旨は[隔離先](02-database.md#materials)に期限付きで保存する。

`Result` は `slot_id`、`source_id`、`status`、`reason`、`counts`、`attempt_no`、`resume_count`。件数の内訳は `received`（受信）、`outside`（期間外）、`held`（保留）、`duplicate`（同一応答内の重複）、`created`、`updated`、`known`。正常な200応答の確定時に後ろ6項目の和が `received` と一致する。記事や生のXMLを返さない。

<a name="window"></a>

## 対象期間

予定枠は[10の時刻表](10-infrastructure.md#schedule)から求め、記事の振り分けは公開日時で行う。下表の日時は日本時間。時刻が読めない記事や取得時刻より未来の記事は保留し、次の取得でも確認する。

| 用途 | 含める範囲 | 境界での扱い |
| --- | --- | --- |
| `observe` | 2026年12月13日18時より後、12月27日18時以下 | [観測日](01-common.md#clock)に集計。初回に取得できなかった時間帯は未確認。 |
| `candidate` | 2026年12月28日0時以上、2027年1月25日0時未満 | 翌日に取得した前日分を含める。[期間延長](../requirements.md#sampling)が確定した場合だけ上限を2月1日0時に変える。 |
| `dev` | 架空RSSで12月13日18時以前の入力を試す | 手動接続テストでの見出しの表示範囲もこの上限にそろえる。 |
| `daily`（汎用収集での将来案。現在は上記の専用処理） | 初回は予定時刻から遡って最大7日。その後は取得済みの版と照合 | 取得期間が短くても空白を0件で埋めない。既知URLの更新と遅着を落とさない。 |

用途の `daily` と、RSSの更新形式を示す `feed_kind=daily` は別の項目。12月27日18時を過ぎて同日中に公開された記事は観測にも評価候補にも加えない。開発に移せるかは[02の用途判定](02-database.md#purpose)で確認する。取得日時を公開日時として代用しない。

<a name="identity"></a>

## 記事と取得版の識別

1. フィードは許可したHTTPSの接続先だけを使い、リダイレクト先や記事の本文リンクへ自動で移動しない。RSS内の指示・HTMLを実行しない。外部実体やDTDを含むXMLは拒否する。接続先の許可はフィード単位で照合し、すべての接続でHTTPSの証明書を検証する。
2. 記事リンクはスキームとホストを小文字にして既定ポートとフラグメントを外す。パスの大小文字と末尾のスラッシュを維持し、取得元別に登録した追跡パラメータだけを除く。他のクエリの順序・値は保持する。正規化不能な項目は保留する。
3. `article_id = sha256(UTF-8(canonical_url))`。`version_id` の入力はJSON配列 `[article_id, title, published_at, categories]`。`source_version` があるときだけ、その文字列を第5要素に加える。配列をUTF-8で符号化してSHA-256を計算する。どちらも小文字の16進表記。見出し・カテゴリは前後の空白を除きUnicode NFCに統一し、カテゴリは重複を除いて昇順に並べる。公開日時はUTCミリ秒。JSONは `ensure_ascii=False`、`separators=(",", ":")` とする。
4. 取得日時とRSSのGUID全体は版に含めない。同じID・版は1件。別URLの同一発表の判断はF08に渡す。`version_id` はメタデータの一致だけを示す。比較資料の同一性は別の `material_id` で照合する。

<a name="arxiv"></a>

### arXivの研究速報

[RSS仕様](https://info.arxiv.org/help/rss_specifications.html)に沿って、号の発表日時、フィードが生成された日時、各論文の告知日時を分ける。

- 登録済みの `feed_url` のホストが `rss.arxiv.org` のときだけ次の検査を適用する。試験用には `rss.arxiv.example.invalid` を使う。一般RSSのチャネル内リンクや個々のGUIDで解析方法を切り替えない。
- 観測対象は `cs.CL`、`feed_kind=daily`、`issue_weekdays=[0,1,2,3,4]`、`hours_jst=[18]`、`min_interval_s=3600`。初回は要旨・本文の保存とハッシュ、モデル入力をすべて無効にする。[利用条件](https://info.arxiv.org/help/api/tou.html)に従い、接続テストと収集を含む全端末で同時接続は1本、要求間隔は3秒以上とする。複数の分野や環境を並行稼働させる前に、この制限を取得元IDをまたいで守れることを確認する。
- **保管許可の照合**　収集用LambdaがA04の取得元、設定の指紋、取得許可、期間、要旨だけを対象とする許可IDを確認する。保管有効時だけ許可ID・指紋・期限を実行設定のハッシュに加える。接続テスト、開発、評価候補、一般RSSでは保存しない。
- **書き込む順序**　対象期間・出典・重複の検査を通過した項目について、その応答の `description` を一時的に読む。講座AWSではarXivの識別子と版を照合し、告知種別が記されていればそれも照合する。見出し部分を除き、改行をLFにそろえ、前後の空白を除いてNFCに正規化する。複数要素・入れ子・HTML・不一致・空・256 KiB超は保留。切り詰めない。
- **保存結果**　[隔離先](02-database.md#materials)への条件付き新規登録が成功した項目にだけ参照を付ける。既存キー・応答不明・実行時間不足でも追加のGETや上書きをしない。要旨が保存できなくても記事は観測する。`RUN.material_saved` と `RUN.material_unavailable` の和を採用項目数と照合する。どちらも通常の `counts` には足さない。保管を無効にしていた枠の両項目は未設定。
- 日別の号では `channel/pubDate` を1つ必須とし、号の発行日時 `channel_at` として発行予定との照合に使う。任意の `lastBuildDate` は1つまでとし、生成日時 `channel_built_at` に記録する。どちらも重複、解釈不能、未来日時は `INVALID_FEED`。
- 項目の `title`、`link`、`pubDate`、`guid`、`arxiv:announce_type` は各1個、空でない `category` は1個以上必要。GUIDは `oai:arXiv.org:<論文ID>vN`。正の版番号を `vN` の形で `source_version` に保存する。
- 要旨リンクの接続先は既定ポートの `https://arxiv.org` に限定する。パスは `/abs/<論文ID>` とし、末尾の版番号はGUIDと一致する場合だけ取り除く。試験用ホストのリンク先は `arxiv.example.invalid` に限定する。出典・ID・版の不一致や必須項目の不備は当該項目を保留し、欠落の疑いを残す。他の正常な項目は保存する。
- 項目の `pubDate` を `published_at` として期間を判定する。`announce_type` が `new` のときは `date_kind=published`、`cross` では `cross`、`replace` と `replace-cross` では `updated` とし、改訂時は `updated_at` にも同じ時刻を記録する。告知区分は版IDに含めない。同一版を別分野で受け取った場合、最初の `VER` を維持し、各分野での告知区分は `PART` から参照する。

<a name="response"></a>

## 応答と欠落の判定

比較対象がない場合や `unobserved_since` がある場合は条件を送らない。保存済みの非空の応答にETagがあれば `If-None-Match`、Last-Modifiedだけなら `If-Modified-Since` を使う。両方なければ通常取得する。空のRSS・解析失敗・不正な304では `force_unconditional=true` とし、次の正常な非空200まで条件を送らない。クライアント側の自動再送は無効。接続のタイムアウトを5秒に設定し、接続後の要求送信から応答全体の受信までを計20秒に制限する。途中でデータが届いても期限を延ばさず、[残り時間](03-run-control.md)を優先する。

| 応答・事象 | 今回の処理 | 次回へ引き継ぐ値 |
| --- | --- | --- |
| 有効な非空の200 | 対象期間で絞る前のフィード全体で前回と比較し、対象だけを保存する。 | 保存完了後に `snapshot_slot` と成功位置を更新。`force_unconditional=false` に戻し、今回ない条件ヘッダーの値は消す。 |
| 正常な空のRSS | 件数0を記録する。空のHTTP本文や解析不能とは区別する。 | 成功枠は進め、直前の非空スナップショットは維持。次は条件なしで確認する。 |
| 条件送信済みで比較対象がある304 | `NOT_MODIFIED`。記事の追加・再生成なし。 | 成功日時と枠を進め、非空スナップショットと未解決の欠落を維持する。 |
| 条件未送信または比較対象のない304、壊れたXML、空のHTTP本文 | `INVALID_FEED`。当該枠を `FAILED` とする。 | 前回の成功位置を維持し、次の定時取得で条件なしの確認を行う。 |
| 401・403・451、明示的な拒否、許可の撤回 | `FETCH_REFUSED`。残りの試行を使わず停止する。 | `blocked=true`。運営が再確認するまで次の枠も送信しない。 |
| 304以外の3xx、404・410、証明書検証の失敗 | `FETCH_CONFIG_ERROR`。転送先をたどらず、検証を緩めない。 | `FAILED`。取得元を停止し、接続先と条件を再確認する。 |
| 408・429・500・502・503・504、送信前の名前解決失敗・接続拒否・到達不能・接続タイムアウト・証明書検証以外のTLS切断 | `TEMPORARY_FAILURE`。送信前に失敗しても予約番号を再利用しない。 | [03の許可時刻と上限](03-run-control.md#retry-time)を守る。 |
| 読取タイムアウト、通信断、取得中の実行権切れ | 無料のRSS GETだけ[復元と再取得](03-run-control.md#states)を判定。受信済みの拒否・待機条件を優先。 | 取得の成否不明は `UNKNOWN`。確認済みの成功位置を巻き戻さない。 |
| その他の想定外の応答 | `FETCH_CONFIG_ERROR`。自動再試行を止め、応答コードを記録。 | `FAILED`。運営の確認まで取得元を停止する。 |

判定はHTTPの[再試行の性質](https://www.rfc-editor.org/rfc/rfc9110.html#section-9.2.2)、[403](https://www.rfc-editor.org/rfc/rfc9110.html#section-15.5.4)、[429](https://www.rfc-editor.org/rfc/rfc6585.html#section-4)、[Retry-After](https://www.rfc-editor.org/rfc/rfc9110.html#section-10.2.3)を踏まえた本ツールの方針。再試行の可否はアプリだけで判断する。失敗時は全区分で前回の成功位置を維持する。

**未取得枠と欠落の疑い**　取得できなかった枠は失敗理由とともに残す。通常の未取得だけでは `GAP` を確定しない。[運営が明示的に閉じる枠](03-run-control.md#states)は確認のため `GAP` を開く。次の正常な非空200と `STATE.snapshot_slot` を比較し、`current.oldest_at > previous.newest_at` またはURLの重なりが0件なら `GAP_SUSPECTED`。今回の最新日時が前回より進み、共通URLが前回の最新日時より古い記事だけなら、固定記事による見逃しを疑う。日付不明・初回に届かない範囲も記録する。

本人限定の[先行運転](10-infrastructure.md#early)では、16時に前の号が残っている場合に備え、項目を選ぶ前に `channel/pubDate` と直近の発行予定日を米国東部時間で照合する。日付が合わない場合は `STALE_ISSUE` とし、当日の空の号と区別する。休配日は直近の予定日付の号または当日付の空の号を認める。取得の試行は他の一時障害を含めて合計3回まで。失敗が続けば処理を失敗として記録し、生成も掲載用の補充も行わない。

日別RSSは米国東部時間で、取得日以前の直近の発行予定日と号の日付を照合する。発行予定日を飛ばした場合、古い号が届いた場合、休配日付の号に記事がある場合、解析で保留した項目がある場合は `issue_state=GAP_SUSPECTED` を優先する。

| 平日発行と設定した日別RSSの例 | `issue_state` |
| --- | --- |
| 金曜号を確認済みで、土日に金曜号を維持するか当日付の空の号を受け取る | `OFF_DAY` |
| 木曜号の次が土曜付の空の号で金曜号を確認できない。あるいは月曜にも金曜号が届く | `GAP_SUSPECTED` |
| 平日に当日分の号を受け取り、項目が0件。曜日設定で判別できない臨時休配もここに含める | `EMPTY` |
| 平日に当日分の号を受け取り、正常な項目が1件以上ある | `PUBLISHED` |

取得できなかった枠には、空の号を受け取ったことを示す値を付けない。

前後の範囲とURLが重なれば、未取得枠があるだけでその日を除外しない。全件取得の証明には使わない。正常な304はその枠の成功だが、未確認の区間や既存の `GAP` は閉じない。未取得の直後から条件なしで取得し、304なら `INVALID_FEED` として次回も条件を外す。初回・末尾・未取得後に比較できる正常応答がない区間は未確認のままにする。日別の扱いは[作業時間比較](../requirements.md#work-comparison)に従う。

欠落が疑われても取得できた項目を保存する。開いた `GAP` は、許可された履歴から確認した範囲と根拠を記録した後だけ `RESOLVED` にする。

<a name="daily-report"></a>

<a name="cloud-notes"></a>

## Google Cloud公式発表と前日分の復旧

- 12月26日までの取得に限り、運営者が登録した [Atom](https://docs.cloud.google.com/feeds/gemini-enterprise-agent-platform-release-notes.xml) と `cloud_updates.SCOPE` の一致を確認する。公式RSSの汎用処理からは除く。掲載日を含む12月27日まで許可を検査し、撤回・失効時は停止。
- 米国太平洋時間の発表日、公式ページ、章の見出しを検査し、Announcement / Feature 内の Gemini 製品の GA / Preview に絞る。日付の開始時刻から翌朝掲載まで72時間以内。リンク先や別製品の段落は取り込まない。対象段落と権利情報を `CACHE` に翌朝7時15分まで保持し、再開時は `CLOUD_NOTES` または `CLOUD_RECOVERY` の照合値と一致する版に限る。
- `job` の手動操作 `recover_empty` は8時以上15時未満（日本時間）。前日の cs.IR が DONE・0件で、`EARLY_RECOVERY` の許可、対象日、翌朝の掲載日、取得内容のハッシュ、指定見出しが一致する場合だけ実行。入力イベントで日付やURLは指定できない。元の記録は更新しない。
- `RECOVERY_RUN` を条件付きで先に作り、再実行を拒否。指定発表を先に処理し、論文と合わせて最大3件を承認待ちにする。夕方は同じ候補を再処理しない。論文の要旨は翌朝6時45分までに利用を終了し、失効後に削除する。論文IDは評価対象からの除外に使うため、途中停止分も含めて残す。実行記録には原文を入れない。

### 指定発表の編集案

復旧対象として指定された公式発表が講義関連の自動判定で対象外になった場合、本人用ジョブの `check_nomination` に限り、編集者が別に作った講義との関連付けと本文を1回だけ照合できる。元の対象外判定と編集案は別に記録する。定期実行やブラウザからは起動しない。入力は同じ発表ID・保存済み根拠の照合値・許可・掲載日に結び付けた `CACHE` の期限付き原稿だけ。権限のある実行者が指定した編集案全体のハッシュ（版を含む）と一致するか検査し、原稿やURLをイベントから受け取らない。`EDITOR_CHECK` で二重実行を防ぎ、通常と同じ出典検証、費用枠、掲載枠、承認を適用する。照合失敗時に掲載待ちを作らない。

## 運営用の日次集計

[実行方法](../../infra/terraform/README.md#report)　｜　[集計処理](../../src/pjt03/collection/report.py)　｜　[試験](../../tests/test_report.py)

- `summary` は直近の予定・成功・未取得・未解決の欠落、`slots` は取得枠の試行数・再開数・受信内訳を示す。収集の再実行や資料表への接続は行わない。
- `days` は前日18時を過ぎて当日18時までの公開日時でまとめる。確定済みの `DONE` から `SETTLED` の試行と全ページを照合し、同じ日の `article_id` を1候補、要旨の参照は同じ `version_id` を1件とする。資料参照の存在は、現時点での閲覧許可や残存を保証しない。
- `candidate_count` は未到来・有効化前・未取得・処理中・失敗・未解消の欠落では `null`。日別RSSの発行予定日に304だけを受けた場合も新しい号の確認を保留する。休配、確認済みの空の号、途中まで確認できた件数を区別する。14日間を確認できるまでは `confirmed_14d_distinct_candidates` を `null` にする。
- `cs-cl-title-category-heuristic` の `v1` は見出しの語と分野を使う固定規則。講義関連の語と対象外の語が両方ある場合は判定不能とする。関連見込み・対象外見込み・判定不能の件数は群を選ぶための参考で、F02の判定や正解ラベルには使わない。見出し・URL・論文ID・要旨は出力しない。

<a name="example"></a>

## F01で最初に通す試験

T01の模擬取得元を有効にし、空のローカルDBで `candidate` の2026年12月29日18時枠を実行する。架空RSSは下表の4項目。リンクは `https://news.example.invalid` にパスを連結し、時刻は日本時間で示す。

| GUID | パス | 見出し | 公開日時 | 期待値 |
| --- | --- | --- | --- | --- |
| `before` | `/before` | 架空の予告 | 12月27日 23:59:59 | 期間外 |
| `start` | `/start` | 架空の更新 | 12月28日 00:00:00 | 新規 |
| `late` | `/late` | 架空の施設案内 | 12月28日 18:00:01 | 遅着の新規 |
| `late-copy` | `/late` | 架空の施設案内 | 12月28日 18:00:01 | 同一応答内の重複 |

- **初回**　`received=4`、`outside=1`、`duplicate=1`、`created=2`、その他0。記事の `META` と `VER` が各2件。モデル・埋め込み・記事投稿の呼び出しはすべて0回。
- **同じ枠を再実行**　`ALREADY_DONE`。新しいHTTP要求・記事追加とも0回。初回の実績を保持する。
- **条件付き取得**　Last-Modifiedだけなら `If-Modified-Since` を送り、304で成功位置だけを進める。両方なしなら条件を付けず、次の同じ200で `created=0`、`known=2`。模擬サーバーが両方を返す場合はETagを優先する。
- **応答別**　403の後は次の枠を含め追加送信0回。301・404・410・証明書不正も停止し、301の転送先への要求は0回。429・503では秒数とHTTP日時で同じ待機期限を試す。
- **欠落の試験**　前回の最新より今回の最古が新しい入力、同時刻で全URLが違う入力、直後の304を使う。どちらの疑いも304だけで消えない。補完した区間だけ解消する。
- **未取得の前後**　6時が未取得で0時と12時の正常な200に0時の最新記事を含む重なりがあれば未取得1枠、新規の疑い0件。重なりがなければ疑いを記録。12時の要求には条件を付けない。そこで304なら6時の区間は未確認のまま。
- **停止と復帰**　無効な取得元は送信0回。部分保存は[02の試験](02-database.md#commit)、一時失敗と実行権切れは[03の試験](03-run-control.md#states)に従う。
