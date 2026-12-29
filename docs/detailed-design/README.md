# PJT03 詳細設計書

**v3.5.0**　2026年12月30日 更新　｜　[版管理](../../README.md#versioning)

[要件定義書](../requirements.md)と[基本設計書](../basic-design.md)をもとに、機能ごとの入出力、保存形式、判定条件、試験手順を定める。実装済みの範囲と残る作業は[設計と実装の照合](#alignment)を参照。

[報道RSSの直接収集](04-collection.md#media-intake)・[掲載時の鮮度](06-delivery.md#age-policy)・[GitHubの発表日と提供状況の突合（検証限定）](04-collection.md#copilot-pair)・[モデルカードの照合](04-collection.md#hub-card)・[定期運転と検証の予算](03-run-control.md#allocation)・[配信ごとの進捗](09-web-admin.md#funnel)

[記事生成の開発用入力](08-trial-evaluation.md#development-input)は発表単位で4組に分ける。従来の[改修前後の比較](08-trial-evaluation.md#regression)は、開発用候補の固定、重複の点検、同じ原稿での照合集計をオフラインで行う。

[過去分の再検証](08-trial-evaluation.md#retrospective)は、日別の素材数を比較し、利用可能な候補から日ごとの合格稿数と合格がない日数を測る。[手動運転](09-web-admin.md#manual-day)ではこの過去集計や既存原稿を読み込まない。

[日別合算と繰越の試算](08-trial-evaluation.md#combined-supply)・[文字列検査の診断](05-editorial.md#text-hold)・[6媒体のリンク取得試験](04-collection.md#media-probe)・[個別確認した発表の原稿化](04-collection.md#press-intake)・[翌日への繰越候補](09-web-admin.md#reserve-suggestion)

[教材検索](05-editorial.md#course-index)は既定で無効。実教材と開発用論文で[候補検索と入力サイズ](../evaluation/requirements-audit.md#retrieval-check)を検証した。[選定AIの比較](../evaluation/requirements-audit.md#course-pairs)では参考判定との一致は両条件とも7/10件。[受講生限定の試読](08-trial-evaluation.md#trial-ui)の集計は架空データで確認した。

[本人限定の繰り越し](06-delivery.md#one-more-day)と[現在公開中の件数](08-trial-evaluation.md#current-listing)は、過去の朝の掲載記録に影響しない。

**API費用の内訳**　[本人限定の照会と表示](09-web-admin.md#api-costs)で、予約日基準の利用額と未精算額を区別する。

[Google Cloudの公式発表と前日分の復旧](04-collection.md#cloud-notes)は本人限定運転でのみ利用する。

**本人限定運転と通常配信の4経路**　[情報源](../requirements.md#discovery) → [取得・正規化](04-collection.md#discovery) → [根拠と順位](05-editorial.md#attention) → [受入試験](11-testing.md#discovery)。Web Searchの[費用予約](03-run-control.md#search-cost)を含む。[実装](../../src/pjt03/discovery/)は有効な取得許可と確認済みの出典を照合し、編集用の入力を組み立てる。日次の取得処理に追加3経路を接続した。[個別登録と出典の継続許可](09-web-admin.md#feed-rules)に対応し、[自動照合](04-collection.md#feed-match)は模擬試験で検証した。[ニュースの編集処理](../../src/pjt03/operations/releases.py)は追加の利用許可を必要とする。追加経路は既定で無効。[停止検証用の構成](../../infra/discovery-check/)は別に管理する。[Web検索の単発試験](11-testing.md#search-probe)では製品発表の候補を取得した。[初期の本人限定試験](11-testing.md#early)ではarXivを使った。ニュースは模擬応答での掲載・撤回を経て、[本人限定の実原稿](../evaluation/release-replay.md)でも掲載と却下を確認した。

**公式フィードの原稿生成と自動評価**　[4施策の切替条件](05-editorial.md#bulletin-stages)・[比較の手順](11-testing.md#bulletin-stages)・[固定セットでの結果](../evaluation/bulletin-stages.md)・[出典との文単位の照合](../evaluation/bulletin-fidelity.md)。

**本人限定の5媒体**　[公式フィードの選定と公開記録の利用条件](04-collection.md#bulletins)・[固定50件と7配信日の検証](../evaluation/bulletin-supply.md)。

**記事の出典**　[報道RSSの照合](04-collection.md#recurring-checks) → [出典登録と読者画面](09-web-admin.md#source-labels) → [生成と照合](05-editorial.md#evidence-kind) → [掲載試験](11-testing.md#secondary-tests)。報道などを使えるのは、許可と内容を確認できた資料の範囲に限る。

**12月23日配信分の補完試験**　[本人限定の選定・生成・照合と確認待ちの集計](05-editorial.md#fact-replay)。当初の候補と個別に確認した出典を結ぶ。正式評価の母集団には加えない。

**公式RSSによる製品の発見（本人限定・初期状態は無効）**　[個別の許可と取得条件](04-collection.md#product-intake-next)・[承認と撤回の結合試験](11-testing.md#product-intake-test)。新たに許可した1本だけを対象にする。

**ニュース候補の確認**　[優先表示・検索の引用・段階別の件数](09-web-admin.md#search-citations)を[模擬試験](11-testing.md#brief-tests)で確認した。[モデル公開の短報](04-collection.md#release-record)は許可・版・鮮度の検査に加え、[固定応答で原稿作成と照合](../../tests/test_brief_review.py)を試験。[過去分の検証](11-testing.md#record-replay)では許可した記録の一致を確かめ、選定、[5項目の短報作成](05-editorial.md#record-article)、主張ごとの照合を試す。[日次の短報](11-testing.md#brief-tests)は既定で無効。同時発表の複数モデルも含め、架空資料で承認・掲載・撤回まで検証した。本人限定ではモデル公開記録に対する個別の許可がある期間に限って有効。

**本人限定の特集**　[公開一覧の実測と原稿の確認](11-testing.md#product-check) → [承認・閲覧と採点](09-web-admin.md#products)。論文とニュース特集を同じ原稿一覧で審査し、承認後は本人の記事一覧で一緒に表示する。特集の掲載処理と集計は日次から分離する。

## 設計と実装の状況

実装欄はこのリポジトリで確認できる範囲を示す。実環境での確認結果は対象を明記する。観測データ・設定の実値・生成したデモは公開しない。

番号は参照用。観測の入口と停止条件は [10](10-infrastructure.md#deployment)、設定は [01](01-common.md)、記録と資料の分離は [02](02-database.md)、再開は [03](03-run-control.md)、取得と日次集計は [04](04-collection.md) を参照する。

| 設計書 | 仕様の範囲 | 設計 | 実装・検証 |
| --- | --- | --- | --- |
| [01 共通仕様](01-common.md) | Python、時刻、設定、理由コード、ログ | F01分を作成 | ローカルの時刻・設定・例外処理を検証 |
| [02 データと権限](02-database.md) | キー・属性・索引、用途ごとの許可、保存の確定条件 | 収集と編集の試験分を作成 | 用途分離、架空の許可台帳と費用行を検証 |
| [03 実行管理](03-run-control.md) | 実行権、試行枠、費用予約、要照合、再開 | 共通部分を作成 | RSSの実行権、編集の費用予約・精算・競合・要照合をローカルで検証 |
| [04 収集](04-collection.md) | 取得先、HTTP・RSSの入力、記事の識別、対象期間、欠落検知 | F01分を作成 | 一般RSS、arXiv、Web検索、公開記録、モデル一覧を架空データで試験。講座AWSで `cs.CL` の初回取得、[`cs.IR` の再開後の取得](11-testing.md#early)、[単発のWeb検索](11-testing.md#search-probe)を確認 |
| [05 編集](05-editorial.md) | F02・F03・F06・F08、D01・D02の生成と検査、承認の単位 | 実論文の試運転まで作成 | 主張別の照合と上位候補の補充を固定応答で検証。講座AWSで[実論文の推論](11-testing.md#paper-results)を確認 |
| [06 公開と通知](06-delivery.md) | F04・F05・F07、公開と失効 | AWSのAPI照合と端末内のHTTP確認 | 掲載順・締切・取り下げ・監視を模擬試験。Slack投稿は未接続 |
| [07 練習・復習](07-learning.md) | D02・D03の採点と推薦、D04の集計 | 判定部分を作成 | 架空プロフィールの12件と匿名回答の重複を検証 |
| [08 試読と評価](08-trial-evaluation.md) | X01の進行と撤回、評価記事の抽出・採点、作業時間比較 | 試読設定と集計の入出力を作成 | 13問の初稿で6割り付け・54回答を模擬。人による試読は未実施 |
| [09 Webと運営画面](09-web-admin.md) | 読者・運営・試読の認証、情報源候補と運転状態 | [AWS用Web](09-web-admin.md#operations)、[過去分を含む論文の点検](09-web-admin.md#exclusion-check)と[確認時間・運転実績・AI評価](09-web-admin.md#operator-quality)を実装 | [全11日分の出力](09-web-admin.md#early-report)は[模擬試験](11-testing.md#operator-quality)済み。[AWS反映と初回前の実表照合](11-testing.md#early)済み。ログイン後の保存と掲載実績の照合は未実施 |
| [10 インフラ](10-infrastructure.md) | 配置方式、IAM、秘密情報、Scheduler、Lambda、ログ | 観測、接続試験、本人用デモ、[受講生用Web](10-infrastructure.md#web-stack)を分離 | 講座AWSで観測の定期起動と、別のLambdaからのモデル情報取得を確認。本人用デモの[定時記録](../../infra/journal/README.md#timing)を配置 |
| [11 結合試験](11-testing.md) | 試験環境、結合・再現手順、[T01〜T11](../requirements.md#sec09)の証拠 | [Web移行試験](11-testing.md#web-test)を定義 | 既存画面と案Aの端末内の操作を確認。受講生としてログイン後の通し試験は未実施 |

<a name="alignment"></a>

## 設計と実装の照合

[12月19日の要件別確認](../evaluation/requirements-audit.md)にニュースの再現試験と照合の結果を記載した。以下は12月17日時点の記録。

[受入試験](../requirements.md#sec09)と実装を照合した。講座AWSと開発用実論文の記載を除き、架空入力・ローカル環境での結果。配信や試読の効果は今後測定する。

| 領域 | 確認したこと | 実運用までに残ること |
| --- | --- | --- |
| F01・F06・N01 情報源 | 保存した設定から有効なRSSを選択して観測処理に渡す。テストと収集で待機期限を共有し、停止時は古い設定で送信しない。 | 講座AWSで初回のメタデータ取得を確認。追加の媒体ごとに利用条件・応答・稼働を確かめる。 |
| F01・N05〜N07 収集・復旧 | 講座AWSで先行観測と[独立監視](10-infrastructure.md#intake-watch)を起動。評価候補の初期化・重複排除・障害復旧と[通常配信](10-infrastructure.md#web-stack)は模擬結合済み。講座AWSの[隔離した障害復旧試験](11-testing.md#drill-results)で同一版の再確認を検証。 | 評価候補の停止配置後の初期化・移行、通常配信での運営用Slack通知と停止時の手動確認、14日間の稼働測定は未実施。 |
| F02・F03・F08・D01 編集 | 論文を対象に全件選定、上位3件と補充、根拠と前提の区別、原稿の版、支出予約を架空例で検証。AWSから[OpenAIとGoogleの認証を確認](11-testing.md#auth-results)。架空原稿の形式検査はGeminiで合格、Nova Liteで保留。 開発試験の実論文2件を使い、[根拠の表示・費用・照合の限界](11-testing.md#pilot-replay)を確認。 | 通常配信用の許可台帳、原稿の品質、請求明細との照合、運営による再選定は未検証。 |
| F04〜F07 公開・承認 | 承認・掲載・表示・通知候補抽出時に全出典の許可版と期限を再確認。[編集後の承認無効化と再照合](09-web-admin.md#desk-recheck)を模擬応答で、再起動後の検索と承認版をDynamoDB Localで検証。[端末内の日次Web](11-testing.md#daily-test)でNext.jsとPython APIを接続し、HTTP照合、検索、採点と取り下げを確認。 | 署名付きAPI照合は模擬試験済み。別端末からの確認は未実施。受講生へのSlack配信は対象外。 |
| 情報源別実績 | 候補と公開中の出典から算出し、集計値だけを保存・再読込できる。デモで4媒体の違いを確認。 | 通常配信の確定・訂正後の集計更新は未接続。実績なしを0%で表示しない。 |
| U01〜U04・X01 受講生向けWeb | 通常配信用の一覧・詳細・回答、試読の進行を[模擬AWSで検証](11-testing.md#operations-test)。 | 実認証、別端末からの閲覧と実測は未実施。U04は架空プロフィールでの検証に限る。 |
| 本人用日次デモ | [講座AWSに配置](10-infrastructure.md#owner-journal)。架空記事4件の掲載、再実行、認証前の拒否を確認。評価候補の環境は停止状態で配置済み。 | 本人ログイン後の実機確認と定時運転の継続測定が残る。 |
| 旧静的プレビュー | [CognitoとJWT認証](09-web-admin.md#owner-preview)を設定。架空の2画面だけを許可する。[模擬認証と拒否条件](11-testing.md#owner-test)を検証。 | 実アカウントでの初回ログインと別端末からの確認は別に記録する。試読・通常配信には転用しない。 |
| D02〜D04 練習と復習 | 架空の回答で採点・7日後の推薦・匿名集計を確認。静的デモは採点例を含む。 | 通常Webでは回答後に正解を返す。外部認証、集計の永続化、実閲覧の測定が必要。 |
| X01・比較・評価 | 13問の登録と再開、採点・撤回・終了処理を架空入力で確認。評価候補を観測から分離し、分割前に生成しない。 | 本試読、実記録による比較・消去確認は今後行う。 |

**運用と再現試験**　[配信基盤](../../infra/operations/README.md)は運営画面を含めAWSで完結する構成。架空記事の本人用デモから独立して配置し、[共通の配信表](02-database.md#delivery-grants)と[読者API](09-web-admin.md#products)を使う。[認証前の検証](11-testing.md#operations-test)を終え、[本人限定の先行運転](10-infrastructure.md#early)と[その試験](11-testing.md#early)を追加。12月27日まで本人限定。受講生向けの配信は停止中。AWSの情報源候補は専用表に登録し、日次処理の許可と区別する。端末内の情報源設定と接続テストは開発・代替観測用で、AWSに同期しない。

<a name="open-gaps"></a>

## 通常配信の受入前に解消する設計と実装の差

2026年12月20日時点。下表の要件は維持し、該当する試験で実装を確認するまで達成扱いにしない。

| 対象 | 現行の動作 | 受入時に確認すること |
| --- | --- | --- |
| F01・F05・T05　取得失敗 | [経路別の記録](../../src/pjt03/daily/route_outcomes.py)で正常な0件と一部失敗を区別し、日次・14日間の判定に反映する。 | 実際の各経路の成否と運転実績を照らし合わせる。 |
| F05・T05　監視の独立性 | [独立監視](../../src/pjt03/operations/watch.py)が起動漏れと朝の掲載・確認漏れを検出する。 | 別のSchedulerと読取専用関数の実行記録を確認する。 |
| F02・T02　候補の順位 | [日次処理](../../src/pjt03/daily/jobs.py)で一括選定。確認枠が空いている間は[選定済みの次候補](05-editorial.md#draft-ties)を予算内で試す。[差し戻しと却下後の補充](09-web-admin.md#return-draft)も同じ枠で扱う。 | 利用許可を確認した製品発表と論文を実際に同日に選定し、本人承認後の掲載を確認する。 |
| F06・T08　設問の追加 | [掲載後の承認予約](09-web-admin.md#question-schedule)と翌朝の追加を[自動試験](../../tests/test_question_schedule.py)で確認。 | 通常配信で掲載日の維持、設問の反映と取り下げ時の非表示を確認する。 |
| F05・T05　朝の実行時間 | [通常配信の朝](03-run-control.md#morning)は処理90秒、タイムアウト120秒、実行権180秒。[境界試験](../../tests/test_morning_run.py)とTerraformの模擬試験で確認。先行運転の共用関数は720秒。 | 通常配信のAWSで実際の設定値・起動時刻・引き継ぎと重複の有無を確認する。 |

## 変更するときの参照先

- 要件と合否は[要件定義書](../requirements.md#sec09)、方針と判断の理由は[基本設計書](../basic-design.md#principles)を参照する。詳細設計には型、キー、条件、失敗時の動作、試験例を置く。同じ設定値は一か所で定義する。
- 02が保存形式、03が状態を変更できる条件を定める。04〜07は03の共通処理を使う。09は04〜07の判定結果を表示する。08の実験集計は07の製品指標と混ぜない。
- モデルへの指示文の本文は実装時にリポジトリ直下の `prompts/` で管理する。05は型、検査と版の付け方を定める。実行結果にモデルID、指示文の相対パス・内容のSHA-256、設定の版、コードのコミットを結ぶ。
- 例と公開試験には自作の架空データを使う。試読13問と正解、最終評価の正解集合はリポジトリ外の `pjt03-private/` で管理する。許可された比較資料は[用途別に隔離](02-database.md#materials)し、実データ、アカウント固有値、認証情報は掲載しない。
- 個別ファイルの冒頭には対象・基本設計・実装先・試験への対応だけを書き、実装先のパスは着手前の予定を含む。

## 次に設計・検証する範囲

期限と代替手順は[開発計画](../requirements.md#sec10)を参照する。各作業の開始時に該当する入出力と試験例を補い、結合結果は[11](11-testing.md#must-check)に集約する。

1. **実記事の確認と収集の切替**　02・04・05・06・10で、開発用の原稿、先行観測の比較資料、評価候補、通常配信の境界を試す。許可が切れた場合や再実行時も同じ区分を維持する。
2. **予備試読の準備**　試読専用アカウントで認証、途中再開と撤回を確認し、予備試読と本試読の教材・参加者・環境を分ける。
3. **通常配信と効果測定**　06・07・10で外部の表示確認、復習、匿名集計を検証する。08の評価記録を通常の閲覧履歴から分け、11に判定結果を残す。

設計・実装・検証に人が使った時間を分け、週次で[工数と縮小判断](../requirements.md#checkpoints)に反映する。
