# M-1〜M-9の実装と受入状況

2026年12月17日、本人限定運転の初回掲載と製品ニュースの単発検索後に照合。[要件と試験の対応](../requirements.md#mapping)・[基本設計の受入条件](../basic-design.md#verification)・[詳細設計の確認記録](../detailed-design/11-testing.md#must-check)を基準とした。各行の試験番号は受入条件を示す。正式評価の結果は測定後に判定する。

12月17日の本人用RSSは初回の受信が0件。原稿の選考による除外とは区別する。同日、別途手動で取得し、[実論文4件の再生成・照合](llm-as-a-judge.md)で1件が承認待ちになった。製品候補43件は原稿作成の許可が0件で、製品の生成・照合は未測定。12月18日は14時45分まで空の号が続いたため、[19日から取得・再確認の時刻を変更](../detailed-design/11-testing.md#late-rss)。経路別の欠測判定、独立監視と共通の選定を本人用で検証する。12月の記録は2月の14日間に算入しない。

[通常配信の4経路](../requirements.md#discovery)の収集と重複の統合、製品ニュースの原稿作成から承認・掲載・撤回までは[模擬試験](../detailed-design/11-testing.md#discovery)で確認した。実データを使った経路と、[通常配信に向けた設計と実装の差](../detailed-design/README.md#open-gaps)を区別する。

**自動収集の評価対象外**　[本人限定の製品特集](../detailed-design/09-web-admin.md#products)は編集済み2件を承認後に論文と同じ一覧に掲載し、日次とは別に集計する。[単発検索](../detailed-design/11-testing.md#search-probe)では4リンク中3件が個別の公式発表だった。検索ツールの呼び出し上限は単発検証で3回、通常配信で1回。通常配信の設定での実検索は未確認。

| 要件・試験 | 実装と確認できた範囲 | 残る確認・未接続の機能 |
| --- | --- | --- |
| M-1 自動収集　T01 | [収集処理](../../src/pjt03/daily/harvest.py)を用途別に分離。講座AWSの比較用 cs.CL は初回149件。本人用 cs.IR は初回0件、[手動で再開した後の定時取得](../detailed-design/11-testing.md#early)で33件中11件を保存。 | 初回0件の理由は不明。[公開記録とHubの単発取得](../detailed-design/11-testing.md#product-check)は確認済み。通常配信の検索上限と定期取得は未確認。以後は成功した試行の内訳と、観測終了後の[評価候補への切り替え](../../infra/candidate/README.md)を確認する。AWSの情報源候補の登録だけでは取得先は変わらない。 |
| M-2 講義との関連　T02・T03 | [選定](../../src/pjt03/editorial/selection.py)を開発用実論文10件で実行。関連あり8件、対象外1件、HTTP 400で保留1件。[除外点検](../detailed-design/09-web-admin.md#exclusion-check)の抽出・記録・集計は架空データで検証。 | 本人用の新着で点検し、誤除外と作業時間を記録する。正式評価では人手による正解と照合する。 |
| M-3 要約と解説　T02 | [開発試験](../detailed-design/11-testing.md#paper-results)で3件を生成。2件が照合を通過し、1件は数値検査で保留。[先行運転初日](../detailed-design/11-testing.md#early)は初稿4件を保留。3件の改稿と1件の数詞照合の修正後、4件を承認画面に表示。操作テストで3件を承認、1件を却下した。[架空4例の再検査](../detailed-design/11-testing.md#summary-pairs)では数値・単位を照合できた例が1件から3件に増えた。 | 要約と解説を別々に人が採点し、数値の誤りと検査の誤判定を切り分ける。 |
| M-4 検索付きWeb　T03・T08 | [端末内の通し試験](../detailed-design/11-testing.md#pilot-replay)で検索・採点・取り下げを確認。[本人限定AWS](../detailed-design/11-testing.md#early)で入口と未認証時の拒否を確認。 | 受講生の実アカウントで検索・回答・取り下げ後の非表示を確かめる。受講生への提供は認証付きWebに限る。 |
| M-5 定期実行と復旧　T01・T05・T08・T10 | [隔離したAWS環境](../detailed-design/11-testing.md#drill-results)で架空記事の復旧を検証。架空記事デモの12月16日分は手動準備と定時掲載が混在し、成功日数に含めなかった。本人限定の12月17日朝は3件を掲載し、Web照合・監視を含む[日次判定](../../src/pjt03/operations/early_report.py)は `OK`。 | 12月18〜27日の承認・掲載・監視を引き続き実測。通常配信では[追加経路の失敗と起動漏れ](../detailed-design/README.md#open-gaps)を検証する。2月8〜21日の定時完了目標は14日中13日以上で、12月分を合算しない。 |
| M-6 利用条件と転載防止　T04・T07 | [許可の失効](../../tests/test_revocation_race.py)と[長文一致の境界](../../tests/test_editorial.py)を模擬試験。開発用の完成原稿2件は長文一致の警告0件。 | 取得元ごとに利用範囲を再確認し、要旨の期限後の消去、取り下げの反映、提出物の引用範囲を点検する。 |
| M-7 効果の確認　T07・T11 | [開発用20例](judge-comparison.md)で固定応答の改善差と実モデルの判定を区別。[LLM-as-a-Judge の実論文4件](llm-as-a-judge.md)で照合到達と保留理由を記録。[試読の進行](../../tests/test_operations_trial.py)は同意・撤回を含め模擬参加者で検証。[講義判定の比較](../detailed-design/08-trial-evaluation.md#lecture-match)は架空データで集計を確認。 | [正式評価](../requirements.md#sec07)の独立例、実記事、人の作業時間、[7日後の応用](../requirements.md#sec08)を測る。 |
| M-8 機密情報　T05・T07・T10 | [運営API](../../src/pjt03/operations/api.py)で役割を制限。[提出前検査](../../scripts/check_submission.py)でHEADからたどれる履歴とステージ済みファイルの既知の鍵形式・ファイル名を確認。 | 実ログと提出する画像・説明資料を目視し、自動検査が扱わない個人情報や非公開資料の混入を確認する。 |
| M-9 README　T07 | [README](../../README.md)に重点課題、実装・検証、起動・定期実行、利用条件、工夫した点を記載。検査で必須語句を確認。 | 公開ファイルのみでNext.jsのビルド、ブラウザ試験、簡易版の生成を確認。提出前に定期実行を再現し、[納品条件](../requirements.md#delivery)を最終照合する。 |

12月27日までの本人限定運転では受講生への配信、比較用 cs.CL のモデル入力、評価候補の収集を行わない。評価候補用の環境は停止状態で、開始には別の許可が必要になる。
