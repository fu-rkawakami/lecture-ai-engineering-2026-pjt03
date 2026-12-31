# PJT03 詳細設計書

**v4.1.0**　2026年12月31日 更新　｜　[版管理](../../README.md#versioning)

[要件定義書](../requirements.md)と[基本設計書](../basic-design.md)をもとに、機能ごとの入出力、保存形式、判定条件、試験手順を定める。章別の実装状況に続き、[受入試験との照合記録](#alignment)と[通常配信までの確認事項](#open-gaps)を示す。

## 設計と実装の状況

新規記事は[主講義を1回に絞り](../requirements.md#topics)、[6項目](../requirements.md#f03)で作る。旧稿の論点ID、関連回、選択式設問は互換性の確認に限って扱う。以下の検証実績には旧形式を含む。

実装・検証の欄には、このリポジトリで確認できる範囲と実環境で確認した対象を記す。観測データ・設定の実値・生成したデモは公開しない。

| 設計書 | 仕様の範囲 | 設計 | 実装・検証 |
| --- | --- | --- | --- |
| [01 共通仕様](01-common.md) | Python、時刻、設定、理由コード、ログ | F01分を作成 | ローカルの時刻・設定・例外処理を検証 |
| [02 データと権限](02-database.md) | キー・属性・索引、用途ごとの許可、保存の確定条件 | 収集と編集の試験分を作成 | 用途分離、架空の許可台帳と費用行を検証 |
| [03 実行管理](03-run-control.md) | 実行権、試行枠、[予算](03-run-control.md#allocation)と費用予約、要照合、再開 | 共通部分を作成 | RSSの実行権、編集の費用予約・精算・競合・要照合をローカルで検証 |
| [04 収集](04-collection.md) | 取得先、HTTP・RSSの入力、記事の識別、対象期間、欠落検知、日次集計 | F01分を作成 | 一般RSS、arXiv、Web検索、公開記録、モデル一覧を架空データで試験。講座AWSで `cs.CL` の初回取得、[`cs.IR` の再開後の取得](11-testing.md#early)、[単発のWeb検索](11-testing.md#search-probe)による製品発表候補の取得を確認 |
| [05 編集](05-editorial.md) | F02・F03・F06・F08、D01・D02の生成と検査、承認の単位 | 実論文の試運転まで作成 | 主張別の照合と上位候補の補充を固定応答で検証。講座AWSで[実論文の推論](11-testing.md#paper-results)を確認 |
| [06 公開と通知](06-delivery.md) | F04・F05・F07、公開と失効、[掲載時の鮮度](06-delivery.md#age-policy) | AWSのAPI照合と端末内のHTTP確認 | 掲載順・締切・取り下げ・監視を模擬試験。Slack投稿は未接続 |
| [07 練習・復習](07-learning.md) | D02・D03の採点と推薦、D04の集計 | 判定部分を作成 | 架空プロフィールの12件と匿名回答の重複を検証 |
| [08 試読と評価](08-trial-evaluation.md) | [受講生限定の試読（X01）の進行と撤回](08-trial-evaluation.md#trial-ui)、評価記事の抽出・採点、作業時間比較 | 試読設定と集計の入出力を作成 | 13問の初稿で6割り付け・54回答を模擬。人による試読は未実施 |
| [09 Webと運営画面](09-web-admin.md) | 読者・運営・試読の認証、情報源候補と[配信ごとの進捗](09-web-admin.md#funnel) | [AWS用Web](09-web-admin.md#operations)、[過去分を含む論文の点検](09-web-admin.md#exclusion-check)と[確認時間・運転実績・AI評価](09-web-admin.md#operator-quality)を実装 | [AWS反映と初回前の実表照合](11-testing.md#early)済み。ログイン後の保存と掲載実績の照合は未実施 |
| [10 インフラ](10-infrastructure.md) | [配置と停止条件](10-infrastructure.md#deployment)、IAM、秘密情報、Scheduler、Lambda、ログ | 観測、接続試験、本人用デモ、[受講生用Web](10-infrastructure.md#web-stack)を分離 | 講座AWSで観測の定期起動と、別のLambdaからのモデル情報取得を確認。本人用デモの[定時記録](../../infra/journal/README.md#timing)を配置 |
| [11 結合試験](11-testing.md) | 試験環境、結合・再現手順、[T01〜T11](../requirements.md#sec09)の証拠 | [Web移行試験](11-testing.md#web-test)を定義 | 既存画面と案Aの端末内の操作を確認。受講生としてログイン後の通し試験は未実施 |

**収集から掲載までの参照先**

| 対象 | 設計と確認結果 |
| --- | --- |
| 本人限定運転と通常配信の4経路 | [情報源](../requirements.md#discovery) → [取得・正規化](04-collection.md#discovery) → [根拠と順位](05-editorial.md#attention) → [受入試験](11-testing.md#discovery)。[Web検索の費用予約](03-run-control.md#search-cost)を含む。[日次処理](../../src/pjt03/discovery/)に追加した3経路は既定で無効。有効な取得許可と確認済みの出典を照合して編集用入力を作る。[ニュース編集](../../src/pjt03/operations/releases.py)には別途許可が必要。[停止検証](../../infra/discovery-check/)は別構成。 |
| 候補と出典 | [表示・引用・件数](09-web-admin.md#search-citations)と、[個別登録・継続許可](09-web-admin.md#feed-rules)による[自動照合](04-collection.md#feed-match)を模擬試験で確認。[報道RSSの直接収集](04-collection.md#media-intake)・[モデルカード](04-collection.md#hub-card)・[GitHubの突合（検証限定）](04-collection.md#copilot-pair)。 |
| 報道記事 | [報道RSSの照合](04-collection.md#recurring-checks) → [出典登録と読者画面](09-web-admin.md#source-labels) → [生成と照合](05-editorial.md#evidence-kind) → [掲載試験](11-testing.md#secondary-tests)。許可と内容を確認した範囲に限る。 |
| 本人限定の公式情報 | [Google Cloudの発表と前日分の復旧](04-collection.md#cloud-notes)。製品発見用の公式RSSは既定で無効。[新たに許可した1本](04-collection.md#product-intake-next)に限り、[承認と撤回](11-testing.md#product-intake-test)を検証。 |
| モデル公開の短報 | [許可・版・鮮度](04-collection.md#release-record)と[固定応答での原稿作成・照合](../../tests/test_brief_review.py)を検査。[過去分](11-testing.md#record-replay)は記録の一致、選定、[5項目の短報](05-editorial.md#record-article)、主張別の照合を検証。[日次の模擬試験](11-testing.md#brief-tests)は同時発表の複数モデルも承認・掲載・撤回まで確認。日次の短報は既定で無効。本人限定ではモデル公開記録の個別許可が有効な期間に限る。 |
| 本人限定の特集 | [公開一覧の実測と原稿の確認](11-testing.md#product-check) → [承認・閲覧と採点](09-web-admin.md#products)。論文と審査・閲覧の一覧を共有し、掲載処理と集計は日次から分離。ニュースは模擬応答で掲載・撤回、[本人限定の実原稿](../evaluation/release-replay.md)で掲載・却下を確認。 |
| 繰り越しと費用 | [本人限定の繰り越し](06-delivery.md#one-more-day)・[翌日候補](09-web-admin.md#reserve-suggestion)・[日別合算の試算](08-trial-evaluation.md#combined-supply)。[現在公開中の件数](08-trial-evaluation.md#current-listing)と繰り越しは過去の朝の掲載記録を変えない。[本人限定の費用内訳](09-web-admin.md#api-costs)では予約日基準の利用額と未精算額を区別。 |

**開発試験と評価**

- [記事生成の開発用入力](08-trial-evaluation.md#development-input)の配分と進捗は[評価台帳](../evaluation/README.md#article-quality)を参照。従来の[改修前後の比較](08-trial-evaluation.md#regression)では候補の固定・重複点検と同一原稿の照合集計をオフラインで行う。
- [教材検索](05-editorial.md#course-index)は既定で無効。実教材と開発用論文で[候補検索と入力サイズ](../evaluation/requirements-audit.md#retrieval-check)を検証した。[選定AIの比較](../evaluation/requirements-audit.md#course-pairs)では参考判定との一致は両条件とも7/10件。[文字列検査の診断](05-editorial.md#text-hold)も参照。
- 本人限定の[5媒体の選定と利用条件](04-collection.md#bulletins)・[固定50件と7配信日の検証](../evaluation/bulletin-supply.md)。公式フィードの[4施策の切替条件](05-editorial.md#bulletin-stages)・[比較の手順](11-testing.md#bulletin-stages)・[固定セットでの結果](../evaluation/bulletin-stages.md)・[出典との文単位の照合](../evaluation/bulletin-fidelity.md)。
- **12月23日配信分の補完試験**　[本人限定の選定・生成・照合と確認待ちの集計](05-editorial.md#fact-replay)。当初の候補と個別に確認した出典を結ぶ。正式評価の母集団には加えない。

<a name="alignment"></a>

## 設計と実装の照合

12月17日時点の[受入試験](../requirements.md#sec09)との照合結果を示す。講座AWSと開発用実論文を明記した箇所以外は架空入力・ローカル環境で確認した。配信や試読の効果は未測定。ニュースの再現試験と照合は[12月19日の要件別確認](../evaluation/requirements-audit.md)を参照。

| 領域 | 確認したこと | 実運用までに残ること |
| --- | --- | --- |
| F01・F06・N01 情報源 | 保存した設定から有効なRSSを選び、講座AWSで初回のメタデータ取得を確認。テストと収集で待機期限を共有し、停止時は古い設定で送信しない。 | 追加の媒体ごとに利用条件・応答・稼働を確かめる。 |
| F01・N05〜N07 収集・復旧 | 講座AWSで先行観測と[独立監視](10-infrastructure.md#intake-watch)を起動。評価候補は停止状態で配置。初期化・重複排除・障害復旧と[通常配信](10-infrastructure.md#web-stack)は模擬結合済み。講座AWSの[隔離した障害復旧試験](11-testing.md#drill-results)で同一版の再確認を検証。 | 評価候補の停止配置後の初期化・移行、通常配信での運営用Slack通知と停止時の手動確認、14日間の稼働測定は未実施。 |
| F02・F03・F08・D01 編集 | 論文を対象に全件選定、上位3件と補充、根拠と前提の区別、原稿の版、支出予約を架空例で検証。AWSから[OpenAIとGoogleの認証を確認](11-testing.md#auth-results)。架空原稿の形式検査はGeminiで合格、Nova Liteで保留。開発試験の実論文2件を使い、[根拠の表示・費用・照合の限界](11-testing.md#pilot-replay)を確認。 | 通常配信用の許可台帳、原稿の品質、請求明細との照合、運営による再選定は未検証。 |
| F04〜F07 公開・承認 | 承認・掲載・表示・通知候補抽出時に全出典の許可版と期限を再確認。[編集後の承認無効化と再照合](09-web-admin.md#desk-recheck)を模擬応答で、再起動後の検索と承認版をDynamoDB Localで検証。[端末内の日次Web](11-testing.md#daily-test)でNext.jsとPython APIを接続し、HTTP照合、検索、採点と取り下げを確認。署名付きAPI照合は模擬試験済み。 | 別端末からの確認は未実施。受講生へのSlack配信は対象外。 |
| 情報源別実績 | 候補と公開中の出典から算出し、集計値だけを保存・再読込できる。デモで4媒体の違いを確認。 | 通常配信の確定・訂正後の集計更新は未接続。実績なしを0%で表示しない。 |
| U01〜U04・X01 受講生向けWeb | 通常配信用の一覧・詳細・回答、試読の進行を[模擬AWSで検証](11-testing.md#operations-test)。 | 実認証、別端末からの閲覧と実測は未実施。U04は架空プロフィールでの検証に限る。 |
| 本人用日次デモ | [講座AWSに配置](10-infrastructure.md#owner-journal)。架空記事4件の掲載、再実行、認証前の拒否を確認。 | 本人ログイン後の実機確認と定時運転の継続測定が残る。 |
| 旧静的プレビュー | [CognitoとJWT認証](09-web-admin.md#owner-preview)を設定。架空の2画面だけを許可する。[模擬認証と拒否条件](11-testing.md#owner-test)を検証。 | 実アカウントでの初回ログインと別端末からの確認は別に記録する。試読・通常配信には転用しない。 |
| D02〜D04 練習・復習と関心の集計 | [興味あり](../requirements.md#d04)の選択・取消と記事別・主講義別の集計。旧設問は架空の回答で採点・7日後の推薦を確認。 | 外部認証を通した実環境での動作確認と実閲覧の測定が必要。 |
| X01・比較・評価 | 13問の登録と再開、採点・撤回・終了処理を架空入力で確認。評価候補を観測から分離し、分割前に生成しない。 | 本試読、実記録による比較・消去確認は今後行う。 |

**運用と再現試験**　[配信基盤](../../infra/operations/README.md)は運営画面を含めAWSで完結する構成。架空記事の本人用デモから独立して配置し、[共通の配信表](02-database.md#delivery-grants)と[読者API](09-web-admin.md#products)を使う。[認証前の検証](11-testing.md#operations-test)を終え、[本人限定の先行運転](10-infrastructure.md#early)を追加。[初期の試験](11-testing.md#early)ではarXivを使った。本人限定の期間は12月27日まで。受講生向けの配信は停止中。AWSの情報源候補は専用表に登録し、日次処理の許可と区別する。端末内の情報源設定と接続テストは開発・代替観測用で、AWSに同期しない。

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
