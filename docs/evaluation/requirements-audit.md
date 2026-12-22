# M-1〜M-9の実装と受入状況

2026年12月21日、本人限定運転と開発試験を照合。[要件と試験の対応](../requirements.md#mapping)・[基本設計の受入条件](../basic-design.md#verification)・[詳細設計の確認記録](../detailed-design/11-testing.md#must-check)を基準とした。各行の試験番号は受入条件を示す。正式評価の結果は測定後に判定する。

12月17日の本人用RSSは初回の受信が0件。原稿の選考による除外とは区別する。同日、別途手動で取得し、[実論文4件の再生成・照合](llm-as-a-judge.md)で1件が承認待ちになった。製品候補43件は原稿作成の許可が0件で、製品の生成・照合は未測定。12月18日は14時45分まで空の号が続いたため、[19日から取得・再確認の時刻を変更](../detailed-design/11-testing.md#late-rss)。経路別の欠測判定、独立監視と共通の選定を本人用で検証する。12月の記録は2月の14日間に算入しない。

[通常配信の4経路](../requirements.md#discovery)の収集と重複の統合、製品ニュースの原稿作成から承認・掲載・撤回までは[模擬試験](../detailed-design/11-testing.md#discovery)で確認した。実データを使った経路と、[通常配信に向けた設計と実装の差](../detailed-design/README.md#open-gaps)を区別する。

**自動収集の評価対象外**　[本人限定の製品特集](../detailed-design/09-web-admin.md#products)は編集済み4件を承認後に論文と同じ一覧に掲載し、日次とは別に集計する。[単発検索](../detailed-design/11-testing.md#search-probe)では4リンク中3件が個別の公式発表だった。この単発検証と別に、日次処理は日本語・英語各1要求、各要求の検索ツールの上限を10回に変更した。

### 12月18・19日の記録と再現試験

| 条件 | 分かったこと |
| --- | --- |
| 定時取得の再現 | 18日44件、19日40件の候補を変更前後の実装で比較した。表示順は両日とも変化なし。19日の定時Web検索は日英とも使用量を確定できず保留。 |
| 19日締切後の別試験 | 検索上限を変更後に得た10 URLのうち、登録した提供元のパスに一致したものは4件から8件に増加。言語違いの重複をまとめると7件。提供元を認識した件数であり、記事の正確さや利用許可の有無は別に確認する。 |
| 製品の原稿化 | 19日に追加した製品特集2件は本人承認後に掲載済み。定時の成功件数に加えない。12月20日は、出典を個別に指定し設問を補って承認した製品1件を7時00分18秒に掲載。7時00分23秒にWeb照合を完了した。前日の検索保留を受け7時15分の監視は要確認。日次経路での多言語引用からの自動原稿化は[架空のRSSで検証](../../tests/test_release_locales.py)。 |
| 朝の処理 | 18日・19日は新規掲載0件。Webの表示確認と監視が動いても、読める新着が増えたことにはならない。 |

### 12月20日の再集計

[The Durability Curveの公開記録](https://durabilitycurve.com/chart/releases.json)（[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)）を翌日の配信日から3日前までの暦日で絞って集計した。18日・19日の保存記録はともに12月15日基準で、全222件のうち該当0件。20日8時52分の単独確認は12月18日基準で、全226件のうち該当2件。いずれも既に扱った話題だった。20日分の定時実績や掲載可能件数には算入しない。

12月19日にHubで取得した40件のうち、18件は既出、22件は初検出。初検出のうち対象18社の組織と一致した2件は、[Metaのモデル](https://research.meta.ai/blog/muse-glimmer-1-5)と[Appleの研究](https://apple-aiml-research.github.io/ml-flito/)。前者を日次原稿に回した後の39件は、既出18件、登録企業1件、その他20件だった。39件すべてが利用許可だけで原稿化できるわけではない。18日も初検出は22件、対象の組織は[Mistralの同じ発表](https://mistral.ai/news/mistral-5/)に関係する2モデルだった。再集計は保存中の取得記録から行い、日次実績は変更していない。

[Google Cloudの12月18日付の更新](https://docs.cloud.google.com/gemini-enterprise-agent-platform/release-notes#December_18_2026)では、従来の解析でモデルの一般提供だけを抽出し、CodeMenderでのプレビュー提供を見落とした。改修後の[架空の2発表を分ける試験](../../tests/test_operations_cloud.py)と実際の原稿作成を区別する。

| 要件・試験 | 実装と確認できた範囲 | 残る確認・未接続の機能 |
| --- | --- | --- |
| M-1 自動収集　T01 | [収集処理](../../src/pjt03/daily/harvest.py)を用途別に分離。講座AWSの比較用 cs.CL は初回149件。本人用 cs.IR は初回0件、[手動で再開した後の定時取得](../detailed-design/11-testing.md#early)で33件中11件を保存。 | 初回0件の理由は不明。[公開記録とHubの単発取得](../detailed-design/11-testing.md#product-check)は確認済み。変更後の上限での定時実績を確認する。以後は成功した試行の内訳と、観測終了後の[評価候補への切り替え](../../infra/candidate/README.md)を確認する。AWSの情報源候補の登録だけでは取得先は変わらない。 |
| M-2 講義との関連　T02・T03 | 旧講義表で[選定](../../src/pjt03/editorial/selection.py)を開発用実論文10件で実行。関連あり8件、対象外1件、HTTP 400で保留1件。[除外点検](../detailed-design/09-web-admin.md#exclusion-check)の抽出・記録・集計は架空データで検証。 | [指定表](../detailed-design/05-editorial.md#assigned-catalog)で講義判定を再測定する。本人用の新着で点検し、誤除外と作業時間を記録する。正式評価では人手による正解と照合する。 |
| M-3 要約と解説　T02 | [開発試験](../detailed-design/11-testing.md#paper-results)で3件を生成。2件が照合を通過し、1件は数値検査で保留。[先行運転初日](../detailed-design/11-testing.md#early)は初稿4件を保留。3件の改稿と1件の数詞照合の修正後、4件を承認画面に表示。操作テストで3件を承認、1件を却下した。[架空4例の再検査](../detailed-design/11-testing.md#summary-pairs)では数値・単位を照合できた例が1件から3件に増えた。[日付を含む架空12組](release-replay.md#calendar-pairs)で機械検査の誤保留と見逃しを比較した。 | 要約と解説を別々に人が採点し、数値の誤りと検査の誤判定を切り分ける。 |
| M-4 検索付きWeb　T03・T08 | [端末内の通し試験](../detailed-design/11-testing.md#pilot-replay)で検索・採点・取り下げを確認。[本人限定AWS](../detailed-design/11-testing.md#early)で入口と未認証時の拒否を確認。 | 受講生の実アカウントで検索・回答・取り下げ後の非表示を確かめる。受講生への提供は認証付きWebに限る。 |
| M-5 定期実行と復旧　T01・T05・T08・T10 | [隔離したAWS環境](../detailed-design/11-testing.md#drill-results)で架空記事の復旧を検証。架空記事デモの12月16日分は手動準備と定時掲載が混在し、成功日数に含めなかった。本人限定の12月17日朝は3件を掲載し、Web照合・監視を含む[日次判定](../../src/pjt03/operations/early_report.py)は `OK`。 | 12月21〜27日の承認・掲載・監視を引き続き実測。通常配信では[追加経路の失敗と起動漏れ](../detailed-design/README.md#open-gaps)を検証する。2月8〜21日の定時完了目標は14日中13日以上で、12月分を合算しない。 |
| M-6 利用条件と転載防止　T04・T07 | [許可の失効](../../tests/test_revocation_race.py)と[長文一致の境界](../../tests/test_editorial.py)を模擬試験。開発用の完成原稿2件は長文一致の警告0件。 | 取得元ごとに利用範囲を再確認し、要旨の期限後の消去、取り下げの反映、提出物の引用範囲を点検する。 |
| M-7 効果の確認　T07・T11 | [実原稿7件](llm-as-a-judge.md#early-seven)で人との一致3件、見逃し2件、誤保留2件。[開発用20例](judge-comparison.md)で固定応答の改善差と実モデルの判定を区別。[LLM-as-a-Judge の実論文4件](llm-as-a-judge.md)で照合到達と保留理由を記録。[試読の進行](../../tests/test_operations_trial.py)は同意・撤回を含め模擬参加者で検証。[講義判定の比較](../detailed-design/08-trial-evaluation.md#lecture-match)は架空データで集計を確認。 | [正式評価](../requirements.md#sec07)の独立例、実記事、人の作業時間、[7日後の応用](../requirements.md#sec08)を測る。 |
| M-8 機密情報　T05・T07・T10 | [運営API](../../src/pjt03/operations/api.py)で役割を制限。[提出前検査](../../scripts/check_submission.py)でHEADからたどれる履歴とステージ済みファイルの既知の鍵形式・ファイル名を確認。 | 実ログと提出する画像・説明資料を目視し、自動検査が扱わない個人情報や非公開資料の混入を確認する。 |
| M-9 README　T07 | [README](../../README.md)に重点課題、実装・検証、起動・定期実行、利用条件、特に評価してほしいポイントとR-1・O-1〜O-6の状況を記載。検査で必須語句を確認。12月21日、`08bc627` の公開ファイルだけを空のディレクトリに展開し、新しい仮想環境と依存キャッシュでNext.js版の検索・採点・取り下げ、簡易版の生成とChromeでの5画面サイズを確認。 | 提出前に定期実行を再現し、[納品条件](../requirements.md#delivery)を最終照合する。 |

12月27日までの本人限定運転では受講生への配信、比較用 cs.CL のモデル入力、評価候補の収集を行わない。評価候補用の環境は停止状態で、開始には別の許可が必要になる。

<a name="official-probe"></a>

## 12月22日　製品発表の供給を増やせるか

12月17〜20日は朝のWeb確認が期限内に4/4日、朝の新着は順に3、0、0、1件で掲載日は2/4日。20日は出典を運営が指定し、設問を補った。稼働率だけでは自動で届いた記事の数が分からない。21日の統合表示43件も独立した発表の数ではない。根拠ありは1件で機械検査保留、初回承認待ち0件。18社の優先表示と自動照合の許可は別で、21〜22日分の継続許可はGoogle CloudのGemini向け1件だった。

[BigQueryの公式更新一覧](https://docs.cloud.google.com/bigquery/docs/release-notes)が案内する[Atom](https://docs.cloud.google.com/feeds/bigquery-release-notes.xml)を[読み取り専用](../../scripts/check_official.py)で調べた。12月22日の取得で日別30項目のうち、12月1日以降にAI関連語が見つかったのは現地日付の1・17・18日。各日には複数の更新を含み得る。記事数、鮮度条件の通過数、掲載増加の実績には数えない。[Gemini Code Assist](https://docs.cloud.google.com/gemini/docs/codeassist/release-notes)は取得時点で最新項目が8月、既存の厳格な日付・リンク照合にも適合せず採用を見送った。

再現は `PYTHONPATH=src python scripts/check_official.py --live bigquery`。本文を保存せず、候補日と公式リンクを返す。出典の個別条件と対象段落、同じ発表の別報道を点検し、許可前は日次処理と外部AIに接続しない。追加の効果は同じ期間の重複除外後の新規発表、根拠確保、原稿化、承認待ちの増分で判断する。

## 12月22日　比較の前提

[Nova Liteの接続試験](../detailed-design/11-testing.md#model-probe)は通信と精算に成功し、原稿は形式検査で保留となった。原因の詳細は未記録。1件で優劣は判断しない。[共通20例の比較計画](../requirements.md#api-cost)に従い、通信失敗・形式不備・事実誤認を分け、未生成も分母に含める。通常運転の経済性と比較試験の費用は別に報告する。
