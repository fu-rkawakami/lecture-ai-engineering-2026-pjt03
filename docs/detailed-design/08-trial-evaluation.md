# 08 試読と評価

対象 M-7・N02・D03・D04 ｜ [基本設計](../basic-design.md) ｜ 実装 `src/pjt03/evaluation/` ｜ [T11](../requirements.md#t11)

<a name="trial-ui"></a>

## X01 試読の進行

[試読API](09-web-admin.md#api-contract) は試験番号ごとに教材版・割り付け・現在の提示IDと進捗をサーバーで保持する。[実験手順](../basic-design.md#evaluation)に従い、初日はAに要約のみ、Bに候補の閲覧（`observe`）、Cに候補の選択（`decision`）を提示する。Bは `continue`、Cは `select` のみで次に進み、両者に同じ `example` を返す。初日は同意を含め計8画面、7日後は計12画面。7日後の9問の正解・解説は測定中の応答に含めない。13問や正解ファイルはビルド環境に置かない。

提示IDと操作IDを照合して回答保存と進捗更新を一括で確定する。再訪時は最初の未完了箇所から再開し、同じ操作で二度進めない。別人の提示ID、期限外、撤回後、段階を飛ばす操作は拒否する。通常記事の集計には書き込まない。

**事前の動作確認**　非公開の `questions` と `lookup` だけを含むJSONを使う。リポジトリ直下で `PYTHONPATH=src uv run --locked python scripts/verify_trial.py "$PRIVATE/material.private.json"` を実行する。仮の6人で、初日・6日後の待機・7日後・集計・消去を確認する。正答を入力する動作試験で、参加者の得点や学習効果には使えない。実参加者のIDや本番の保存先は使わない。

**参加条件**　予備試読・本試読ともAIE2026の受講生が任意で参加する。講義Slackでは協力を呼びかけるだけにし、アプリの設置や別ワークスペースへの招待はしない。講座AWSの認証付きWebが使えないときは[延期](../requirements.md#checkpoints)する。手元では架空の参加者でのみ試験する。

### AWSでの登録と終了

[試読画面](../../web/src/trial.tsx)と[試読処理](../../src/pjt03/operations/trial.py)は、匿名の試読用アカウントを使う。下記は設定・動作の手順であり、実際の参加者を登録した記録ではない。

1. 1環境につき1回の試読を設定する。異なる参加者群や教材、予備試読の実施には別の表と認証環境を使う。運営者が試読専用のアカウントを用意し、氏名やメールアドレスを登録せず、本人に利用方法を案内する。参加者は1〜6人。本試読を行う場合は、試読期間だけでなく集計・消去まで運転できることを事前に確認する。
2. リポジトリ外で初日 `day`（日本時間の暦日）、試読専用Cognitoの `sub` の配列 `subjects`、教材 `questions`、検索課題 `lookup` の4項目から成るJSONを作る。`questions` には形式練習、教材X・Y・Z、Xの3問、Yの3問、Zの3問を順に置く。全13問それぞれの `event` を一意にし、形式練習では本題と異なる論点を使う。各選択肢・理由・条件は3個ずつ。教材と検索課題の合計はUTF-8に変換後240,000バイト以内。
3. 運営が全員の受講資格を確認し、管理画面で確認欄を選ぶ。画面が設定に `course_only: true` を加え、`POST /api/admin/trial` に `{"config": …}` として送る。運営本人のIDや正規のUUID表記でない `sub` は拒否する。登録時に教材版と無作為な試験番号を固定し、再登録は拒否する。以下は形式の例で、1問だけのため登録できない。

```json
{
  "day": "2027-02-08",
  "subjects": ["00000000-0000-4000-8000-000000000001"],
  "questions": [
    {
      "event": "fiction-00", "topic": "practice",
      "summary": "架空の題材", "explanation": "架空の解説",
      "challenge": {
        "situation": "形式練習", "choices": ["甲", "乙", "丙"], "reasons": ["一", "二", "三"]
      },
      "solution": {
        "choice": 0, "reason": 1, "rationale": "採点根拠の例",
        "conditions": ["条件A", "条件B", "条件C"]
      }
    }
  ],
  "lookup": {
    "target": "二つ目の例を探す",
    "items": [{"entry_id": "a", "title": "例1"}, {"entry_id": "b", "title": "例2"}],
    "correct": "b"
  }
}
```

初日は `consent` を最初に提示する。`action: "consent"`、`enrolled: true`、`agree: true` のすべてが必要。サーバーで同意時刻を記録し、設問の得点・回答数には含めない。受講確認のない旧設定や、同意記録なしで途中まで進んだ状態は再開できない。最後の `reuse` は真偽値または未回答の `null` に限り、自由記述は受け付けない。

4. 試読者は初日とその7日後に同じ経路でログインする。`GET /api/v1/trial` で現在の1画面を取得し、`POST /api/v1/trial/responses` で進める。[OpenAPI](../../contracts/openapi.yaml) の `TrialStep` と `TrialResponse` に従う。初日の完了後から7日後までは待機画面のみを返す。同意後に初日を終えずに翌日以降に戻った場合、7日後までは `missed` を返し、回答の再開を拒否する。本人は引き続き撤回できる。最後の送信と同じ内容の再送では次へ二度進まない。検索時間は一覧の提示処理から正しい記事の選択を受け付けるまでをサーバーで計測し、秒未満を切り上げる。誤った選択やリロードでは計時をリセットしない。端末の描画時間を含む実際の詳細表示までの時間とは区別する。
5. 参加者は `POST /api/v1/trial/withdraw` に `{}` を送り、自分の参加を撤回できる。対象者はセッションから決める。運営による代行は `POST /api/admin/withdraw` と `{"subject":"対象のsub"}`。進捗・試験番号・同意時刻・回答を消し、以後は再開も集計もしない。
6. 初日から8日後の0時以降、運営が `GET /api/admin/results` で匿名集計を確認する。個人の回答・自由記述・識別子は返さない。照合を終えたら直ちに `POST /api/admin/trial/close` に集計結果の `{"version":"照合した版"}` を渡し、教材と各人の回答・試験番号を同時に消す。確認後に撤回があれば版が変わるため再確認する。終了後は集計結果だけを再取得できる。未処理のまま初日から15日後の0時になると、教材・進捗の利用を停止し、TTLの削除対象にする。自動削除には遅れがあり、期限までに照合しなければ集計できない。

DynamoDBの `TRIAL` 区画に教材と試読用アカウントのハッシュ、`TRIAL_PROGRESS` に対応する進捗を保存する。教材にアカウント一覧を含めない。通常閲覧への誤移行を防ぐため、撤回・期限切れ・集計完了後も、試読者のハッシュに対応する登録済みフラグは環境の廃棄まで残す。通常閲覧を希望する場合は別アカウントを使用する。[架空の結合試験](../../tests/test_operations_trial.py)は実際の問題を使わず、提示順と権限・再送・欠測・集計・消去を確認する。

## X01 試読の採点

[実験の割り付け](../requirements.md#sec08)を `metrics.ALLOCATION` で固定する。AWSでは試読終了後に保存記録から集計し、オフライン再現時は運営が入力を用意する。初日には形式練習と教材Cのみ回答を求め、採点対象は7日後の9問のみとする。試読画面の認証・日程制御・表示の検査はこの集計器の対象外。

- `trial.questions` は形式練習1問、教材X・Y・Z、確認問題X・Y・Z各3問の順。各行に一意の `event`、`topic`、`key` を置く。論点は形式練習以外、順にK04・K05・K10。正解は判断と理由の0始まりの番号の組。
- `trial.participants` は匿名の割付番号 `01`〜`06` をキーとする。欠席者の行は省く。各行の `delayed` はX・Y・Zそれぞれ3組。両方一致で1点、回答見送りは `[]` で0点、提示不能は `null` で欠測。各条件の得点率は提示できた全問を分母とする。個人差の平均には比較対象の6問をすべて提示できた人だけを数える。
- 任意の `lookup_s` は指定記事への到達秒、`reuse` は再利用希望の真偽値、`intent` は題材別の初日・7日後の5段階評定の組。未回答者は各指標の分母から除く。欠測理由・時間の内訳は非公開の運営記録に残す。

## オフライン実行

Python 3.14のプロジェクト環境でリポジトリ直下から実行する。次の最初のコマンドだけで、架空入力の選定、分割、採点、工数・費用の集計を再現できる。結果の `mode=synthetic` は実測値として使わない。

```sh
PYTHONPATH=src python -m pjt03.evaluation demo
python -m pytest -q tests/test_evaluation.py
```

実測は非公開ディレクトリに入力を用意し、各段階の出力JSONを次の入力の該当キーにオブジェクトとして入れる。次は `private` に作業ディレクトリを設定済みの場合。CLIは外部接続せず、絶対パスに解決してリポジトリ内の入出力、上書き、重複キーを拒否する。結果は0600で新規作成する。記事・正解・採点前の記録と出力はGitに入れない。

```sh
export PYTHONPATH=src
python -m pjt03.evaluation compare "$private/observation.json" "$private/groups.json"
python -m pjt03.evaluation order "$private/candidates.json" "$private/order.json"
python -m pjt03.evaluation split "$private/labeled.json" "$private/split.json"
python -m pjt03.evaluation report "$private/measurements.json" "$private/report.json"
```

各段階の入力例は [demo.py](../../src/pjt03/evaluation/demo.py) の `observation()`、`selection()`、`labeled(order)`、`records()` を参照。出力の `sha256` は自分自身を除くキー順固定のUTF-8 JSONのハッシュ。後続処理は種別とハッシュを検証する。これは取り違えの検出用で、原記録の真正性や権限を証明しない。実行時のGitコミット、取得元・許可の版、母集団の抜け、欠測の理由も別途保存する。

<a name="retrospective"></a>

### 過去分の再検証（開発用）

- [実績](../../src/pjt03/operations/early_report.py)の集計、日次と特集の状態別件数、モデル別件数・費用、退避時のコード版と指示文の照合値を非公開で保管する。後から作った原稿や締切後の操作を当時の朝の掲載に加算しない。集計は本文の復元には使えない。
- [日別の再現](../../scripts/replay_bulletins.py)は専用プロセスで行う。12月1〜23日分を調べる場合は、資料側の日付の下限を12月1日、仮想配信日を12月2〜24日とする。前日18時03分までに発表された資料を対象に翌朝7時の鮮度を判定する。Google Cloudの専用・総合、Cloudflareの2本、Kubernetesの同じ入力で72時間と168時間を比較する。各条件の中で日をまたいで既出を除く。過去のRSSの到着時刻や当時の版、他の経路との枠の競合は復元できない。
- [集計保存](../../scripts/replay_snapshot.py)は同じ日付・取得成功を確認し、退避記録の照合値に結び付けて `REPLAY#SUPPLY` に新規作成する。取得失敗を0件扱いしない。研究論文・公開記録・有料検索の件数は加算しない。
- [初回試行と追加検証](../../scripts/replay_sample.py)では、168時間の追加4フィードから利用条件と版を確認できる未送信の資料を使う。専用フィードは候補数に含め、追加のAI送信からは除く。教材・正解・再送禁止分は送らない。設問と掲載は対象外。
- 初回試行は各日最大1件で、結果を `REPLAY#ONE#20261224` に記録する。追加検証は `REPLAY#EXPANDED#20261224` に分ける。初回の候補と順序を再現し、配信日、版、出来事IDを照合する。初回の合格・保留・除外を再利用し、同じ候補を再送しない。
- 追加分は先に全日分を選定する。仮想配信日の朝を基準に日次と同じ優先順位で原稿化し、照合の指摘には1回まで自動改稿する。本人用の1日5件の枠には初回の合格分も含める。全日に機会が回るように順番に処理し、未合格の日を優先する。初回との全件一括の再順位付け、論文との枠競合、当日の予算残高、人の承認は再現しない。
- `PLAN` に入力の照合値、`DAY#`（初回）または `ITEM#`（追加）に判定、`TRY#` に呼び出し履歴、`CANDIDATE#` に合格原稿と根拠を隔離する。追加検証の `COST` は初回費用を含め、上限内で予約・精算する。結果不明時は自動再送しない。承認や掲載の対象にはしない。
- 選定除外・保留・照合合格を検証済みとして集計し、枠到達や予算不足の見送り、結果待ち、利用対象外は別に扱う。検証済みがあり結果待ちがない日のうち、合格がない日数を示す。合格稿数は実際の掲載数や正確性の保証には使わない。
- [開発用の検証](../../src/pjt03/operations/replay_report.py)は非公開の処理から呼び出す。全期間の検証記録を管理APIで直接返さない。[プレ本番](09-web-admin.md#rehearsal-week)では本人が指定した7日分だけを読み取り専用で再構成する。許可と版を照合し、2026年12月27日7時15分（日本時間）、許可期限、記録期限のうち最も早い時刻から利用を拒否する。物理消去はTTLで遅れることがある。
- 別途本人が許可した審査に限り、[取り込み処理](../../src/pjt03/operations/retrospective.py)で完了済みの合格稿と根拠を確認する。発表の識別子、原稿、講義、出典、利用条件、仮想配信日を照合値に含める。同じURLで異なる発表をまとめない。未完了、重複、改変、再取り込みは拒否する。本人用の特集台帳と、期限付きの本文・根拠（同じパーティションの `REVIEW#20261224`）を権限版と台帳版を条件に一括登録する。台帳には照合値と判断の記録だけを持たせる。検証結果の原本は変更しない。
- [本人の判断](../../src/pjt03/operations/products.py)では対象版、期限、出典の許可を再検査する。失効や改変があれば、承認済みでも表示しない。[試験](../../tests/test_replay_report.py)で同意なし・旧版・別人・失効・改変の拒否、設問なしの記事の掲載と取り下げ、日次原稿と既存特集への影響を確認する。

<a name="combined-supply"></a>

### 日別合算と翌日への繰越試算

[比較関数](../../scripts/replay_coverage.py)は連続した配信日ごとに製品の検証済み件数 `tested`、合格数 `products`、翌日に回せる数 `carryable`、論文の確認待ち到達数 `papers` を受け取る。論文は本人用の日次原稿のうち製品発表の情報を持たず確認待ちに達したものを1回だけ数える。後の承認や却下で減らさない。欠測は `None` とし、その日をまたいで繰り越さない。製品の検証数0は合格稿の供給0として残し、合否率の分母にしない。

当日分を最低1件確保できる場合に限り、新着から最大1件を翌日に回す。前日分を先に消化し、再繰越や期間外への持ち出しはしない。上限5件を超えた数は別計上。論文を回す仮定を加える場合は `paper_carryable` も必須とする。翌朝7時15分で公開後72時間以内のものを試算対象にする。当時の本人承認、審査資料の保持、配信許可を再現しないため、試算を実際の掲載予定に変換しない。[集計結果](../evaluation/release-replay.md#supply-simulation)と非公開の日別明細を分ける。

<a name="regression"></a>

### 開発用の固定候補と照合の比較

[対象と測定手順](../evaluation/development-regression.md)に従い、非公開ディレクトリで実行する。いずれも取得・推論・掲載を行わない。入力の架空例は[試験コード](../../tests/test_development_regression.py)にある。

```sh
export PYTHONPATH=src
python -m pjt03.evaluation regression "$private/shortlist.private.json" "$private/manifest.private.json"
python -m pjt03.evaluation separate "$private/guard.private.json" "$private/checked.private.json"
python -m pjt03.evaluation caps "$private/caps.private.json" "$private/summary.private.json"
```

- `regression` は `cases` と `excluded` に同じ形式の行を受け取る。各行は出来事ID `event`、仮区分 `group`（paper / product / weak）、`source`、日付 `day`、出典内の版を指す `ref`、`input_sha256`。論文は `primary` と `includes_cl=false` も必要。件数の上限は順に20・20・10。不足を `shortfall` に残す。
- 照合値は `digest(encoded(value))`。arXivは空白を正規化した `title, abstract, published` のオブジェクト、curveは発表行の `briefs.FIELDS`、cloudは見出しと事実の配列。gcprssは日別のHTMLをh3開始タグで区切り、次のh2より前の可視テキストを空白1個で連結・正規化する。位置だけで一致とみなさない。
- `separate` は `manifest` と他用途の `records`（各行は `event, source, ref, input_sha256`）を受け、出来事、出典と参照先の組、照合値のいずれかが重なると停止する。論文の版違いは同じ参照先。照合値の取得が許されない場合は比較を保留する。既存の抽出処理に先立つ独立検査で、抽出処理には自動連結しない。
- `caps` は `manifest, mode, availability, before, after` を受ける。`availability` は論文の出来事IDをキーに、利用可能 ready、許可不足 policy、版の不一致 version、重複 overlap、原稿なし no_draft、未確認 unverified のいずれかを全件記録する。ready以外の試行を拒否し、利用可能数・欠測理由と候補不足を分ける。両条件に `cap`、上限以外の共通設定の `settings_sha256`、`attempts` を指定する。同じ `event` の `input_sha256, draft_sha256` は一致させる。試行ごとに `visible, thinking, micro_usd` と `result` を記録する。通過・AI保留・機械保留は `pass, judge_hold, validation_hold`。トークン数から終了理由を推定せず、応答で上限による打ち切りが確認できた時だけ `output_limit`、形式不正は `invalid`、結果不明は `unknown`（数値3項目はnull）。
- `overall` は各条件の全試行。`paired` は両条件で確定した組。`unresolved_pairs` は結果不明を含む組、`unmatched` は片側のみ。`full_coverage` は論文20件がすべて確定した場合のみ真。合成例は `mode=synthetic` とする。

<a name="paired-judge"></a>
### 照合指示を変えるときの比較

[比較用の関数](../../scripts/judge_pair.py)は外部通信を行わない。日次の論文・製品の指示文が変わるときは `ARMS` に比較対象の配信日を指定する。試験前に対象IDと版、処理順、モデル、推論強度、上限、費用枠、既知の誤りの位置を固定する。生成し直した別の原稿は同じ組にしない。

1. 選定・生成を各1回まで実行する。対象外、生成の中断、原稿検査で止まった件数を残す。自動修正と出題は行わない。
2. `requests` に選定、原稿、利用許可の識別子を渡す。両条件を組み立ててから、指示文だけが異なることを検査する。片側の入力超過時はどちらも送らない。送信する場合は順序を交互にし、送信ごとの入力と指示文の照合値、使用量、費用を非公開で記録する。
3. `decision` は全主張と参照先の検査後、判定と指摘された欄を返す。判定不能は `invalid` とし、否定的な判定と区別する。新旧の入力照合値と精算を照合し、両側の確定した組だけを `summarize` に渡す。片側未実施、結果不明は別記して再送しない。
4. 実記事と正誤を設定した自作例は別に集計する。自作例の正解は採点時にだけ結合する。誤りを入れた欄を照合AIが指摘できたかを採点し、数値検査だけで止まった場合や別の欄だけを指摘した場合は検出に加えない。正しい例では誤った指摘を数える。分母が0なら未測定とする。[試験](../../tests/test_judge_pair.py)

## 比較群と評価セット

**共通の入力**　記事の識別にはF01で正規化済みの `canonical_url`、人が付けた出来事ID `event`、任意の公式URL `official` を使う。URLまたは出来事IDの一致を推移的に統合する。開発済みの識別子を `development` 配列に記録する。記事行にはさらに `source, language, version_id, primary, published_at, fetched_at` が必要。primaryは一次情報の真偽値、時刻はUnixミリ秒。本文と要旨は渡さない。

1. **compare**　観測終了後 `closed=true` とし、確認済みの日付を `complete_days`、全候補を `observe` に入れる。各行に既読の真偽 `seen`、`title, categories`、任意の `announce_type` を付ける。18時区切りで正常な0件の日を含めた候補数の中央値を計算する。未確認、既読、開発利用、0件の日を選定から除く。中央値との差、対象外見込み率と全体の差、日付の順に、出来事の重複がない日を最大6日選ぶ。候補数の差、対象外見込み率の差、取得元と言語の同時分布の全変動距離の合計が最小の組合せを採る。同点なら日付順。出力には日別の候補のハッシュを残す。見出しとURLは出さない。
2. **order**　`compare` に前段の出力を置く。`development` は既存の除外を維持し、比較群を含めない。`sources` に事前登録した取得元の配列、`extended=false`、`candidates` に全候補を入れる。記事行ごとに許諾等を満たすかを `usable`、モデル・埋め込み利用歴を `model_used` で入力する。利用歴ありは処理を拒否する。開発・比較と重なる出来事を除き、[代表と固定順](../requirements.md#sampling)を適用する。入力と除外理由は運営側で保持する。
3. **split**　`order` に前段の出力を置き、`labels` を代表の `id` ごとに記録する。各ラベルには `class`（related・ai・other）、`lectures`（講義回の配列、対象外は空）、`topic`（論点IDまたはnull）、`reason, facts`（文字列）を付ける。人手で順に判定し、途中を飛ばせない。必要数に届くと判定を打ち切る。最終30・5・5件、調整15・3・2件。不足なら `state=extend` となり両集合を出さない。延長時は全期間を `extended=true` で再処理し、初回のsplit出力を `prior` に付ける。旧候補・除外対象・取得元の維持を検査する。`state=fixed` で初めて集合が確定する。未充足は `missing` に残す。

<a name="products-sample"></a>

## 製品発表の補足枠

[製品評価](../requirements.md#products-sample)は `python -m pjt03.evaluation products INPUT.json OUTPUT.json` でリポジトリ外に固定する。入力は候補 `rows` （配列）と既使用分 `excluded`。後者には開発・作業時間比較・調整・論文評価の4配列 `development, comparison, tune, papers` をすべて用意する。いずれかが空または未確定なら抽出を止める。各行に `source, language, version_id, event, canonical_url, primary, published_at, fetched_at` を持ち、元発表の個別URLが分かれば `official` も記録する。時刻はUnixミリ秒、primary は一次資料ならtrue。取得許可と除外台帳の完全性は別途確認する。

[抽出器](../../src/pjt03/evaluation/products.py)は版・出来事・正規化URLを通じてつながる記録をまとめ、期間外の既使用分と一致するグループも除外する。The Durability Curveの一覧とGoogle CloudのGemini・BigQueryの日別更新一覧はURLを共有するため、出来事IDを製品・版・発表単位で統一する。候補の版ID重複はエラー。期間内の一次資料、公開日時、URL等の順で代表を決め、`PJT03-product-v1|` と代表の出来事IDを連結したUTF-8のSHA-256昇順で先頭10件を選ぶ。

出力は `kind=products-v1, ids, eligible, shortfall, exclusion_counts, input_hash, sha256`。除外台帳の各区分の件数と、各配列を並べ直した入力のハッシュを残す。原文・正解は含めない。分割と正解の固定後に人が[評価項目](../requirements.md#products-sample)を別表で集計する。論文用の `accuracy` には入力しない。

## report の入力と判定

`mode` に `measurement` または `synthetic` を指定し、下表の項目を1つ以上添える。未入力の項目は報告しない。割合は `n, d, rate`、分母0の率や未検証の達成判定は `null`。集計値には識別用の原文・正解・個別回答を出さない。

| キー | 入力と扱い |
| --- | --- |
| trial | 上記の試読記録。 |
| accuracy | 確定した `split`、`settings_version`、`settings_fixed_at, first_run_at`（Unixミリ秒）、最終評価ID別の `results`。設定固定前の実行を拒否する。各結果に同一の `version_id` と主講義回 `primary`（対象外はnull、未判定は0）。関連の各行に `draft_correct`（生成失敗はnull）、`held`、誤りなら `reversed, same_error`、`approved_correct`（未承認はnull）、`question`（as_is・revise・reject・unavailable）を付ける。設問なしは却下。最終40件に満たない場合は参考値。 |
| artificial | N02の独立した最大20行の配列。各行に一意の `id`、人の判定 `has_error`、機械の保留 `held`。誤りの `type` は number・unit・actor・comparison・cause 各2件。 |
| operations | `days` は2月8〜21日の配信日別。各行に `completed_at`（時差付きISO日時か未完了はnull）、`candidates`（締切時候補数）、`published`（新規掲載数）、`notified, duplicate`（真偽）、`failures`（internal・external・unknownの配列）、任意で配信後照合済みの誤り件数 `errors`。通常配信は `web_only=true` とし、`notified=false`、`web_confirmed` に表示確認結果を指定する。一部取得失敗でも定刻に配信した日は配信率に算入。 |
| operations 内の費用 | `charges` 各行に一意の `id`、`delivery_day`、`reserved_micro_usd, actual_micro_usd`（整数、未精算の実額はnull）。未掲載・失敗分を配信日に含め、`ledger_complete` が真かつ全14日精算済みで目標判定。任意の `infrastructure_micro_usd` を別掲。単価の根拠や自己負担額は台帳に保存。 |
| work | `compare` と基準日ごとの `measurements`。各行に `selected, selection_s, active_s, wait_s, same_policy`。基準日18時を鮮度判定に使い、実際の作業秒は別の時計で測る。絞り込みだけなら合計秒はnull。3件を両方式で同条件で完了した3組で判定。任意の一括事後判定 `post`（日付別の対象外数と判定不能数の組）は全6群、`timing_locked=true`、`judge_version` が必要。 |
| engagement | `web_days` は2月16〜22日の日付をキーに、通常読者の記事詳細の延べ取得件数を入れる。観測不明は `null`。 |
| lecture_sets | [主講義の複数正解と関連講義の点検](#lecture-sets)。正解の固定日時と初回実行日時、出来事単位の結果。 |
| lecture_match | [教材検索の有無による講義判定の比較](#lecture-match)。独立した人手判定とAI支援付きの参考判定を別々に入力する。 |
| recommendation | 架空履歴の初回確認記録の配列。設問 `id`、`topic`、時差付きISO日時 `published_at`、前半7日の設問は7日後同時刻の `checked_at` と `result`（hit・withdrawn・none・same_event・unapproved）。撤回、期間外は別掲。 |

このCLIは隔離・許可済みの記録の抽出と再計算を担当する。取得漏れの判定、利用許可、設定固定時刻、モデル利用歴、閲覧の除外、D03の候補判定などは元の記録と照合する。試読者の募集や実際の運転、外部モデル採点、時間計測の実施を架空例の成功から推定しない。

**閲覧の集計**　運営画面の `metrics.web_days` は日本時間で前日までを表示する。通常読者の一覧取得は `STATS` の `日付#LIST` に記録し、詳細の取得件数には加えない。一覧のみなら詳細0件。記録のない日は、通常閲覧の開放と計測の正常性を確認できたときだけ0に補う。未開放や障害で不明な日は欠測とし、分母に含めない。日別件数から人数は求めない。

<a name="lecture-sets"></a>
### 主講義と補足を別々に測る

`lecture_sets` の `reference` は独立判定なら `human`、Quri等の支援を受けた場合は `assisted`。正解を固定した `labels_fixed_at` が初回の `first_run_at` より前であることをUnixミリ秒で検査する。原本の版と独立判定の記録は非公開で保存する。

- `rows` は一意の `event`、主講義として許容する回の配列 `accepted`（対象外は空）、予測 `primary`（`accuracy` と同じく対象外null、未判定0）、表示した `related`（空または1回）、補足の判定 `related_valid`（妥当ならtrue、不適切ならfalse、未点検・表示なしならnull）。
- 主講義の的中率は正解集合に入った数を関連全件で割る。対象外の誤採用と未判定も別記する。正式評価の `accuracy` の層別判定を維持する。過去の単一正解の比較は遡って採点し直さない。
- 補足は要約の根拠、関連講義の論点、主講義と異なる判断の3点で点検する。適合率は妥当数を点検済み数で割り、表示数、点検率、未点検数を併記する。分母0は未測定。すべての関連講義を列挙する課題ではないため再現率とF1は使わない。
- 次の開発比較は論文、製品、第9〜13回、対象外を含む20件を用意し、2名が独立に判定して相違を解消する。選定を固定して解説補助の有無を比べる。各条件3回の揺れ、修正数、承認時間と試読者の反応を記録する。照合AIは根拠不足の候補を示す。人の正解には代用しない。

<a name="lecture-match"></a>

### 教材検索の有無で講義判定を比較する

#### 外部送信前の確認

[事前検査](../../scripts/check_course_retrieval.py)は、配布ZIP内のSQLiteと展開済みファイル、[指定講義表](05-editorial.md#assigned-catalog)、開発用論文10件と参考判定を照合する。各ファイルはGit管理外に置く。

```sh
PYTHONPATH=src python scripts/check_course_retrieval.py \
  --archive "$ARCHIVE" --index "$INDEX" --order-pdf "$ORDER_PDF" \
  --batch "$BATCH" --reference "$REFERENCE"
```

参考判定は `reference`（`assisted` または `human`）、`batch_sha256`（入力リストを `digest(encoded(batch))` で固定）、`by_version`（版付き論文IDから0〜13の整数への対応）を持つ。資料の表示順では照合しない。版の違い、重複、欠測、基準入力の上限超過は検査失敗にする。

- 第1〜8回が参考判定の論文に限り、検索1位・上位3候補での一致と、入力上限を適用した後の上位3候補での一致を数える。
- 第9〜13回と対象外はそれぞれ、検索候補が入力可能だった割合を記録する。候補があってもAIが選ぶとは限らない。分母0は未測定。
- 標準出力は集計と入力の照合用ハッシュだけ。検査は送信許可を与えない。結果は非公開で保管する。

#### AIによる選定の比較

両条件で指定講義表と論点表を固定する。教材検索ありの入力にだけ候補と読み方を加える。講義回の参考判定は入力に含めない。出来事ID順に検索あり・なしの実行順を交互に入れ替える。モデル利用の確認と[非公開配置の条件](10-infrastructure.md#course-layer)がそろうまで外部送信しない。

[選定](05-editorial.md#course-index)の前後で同じ出来事、正解、モデル、推論設定、選定条件を使う。比較用の入力はリポジトリ外に置き、`python -m pjt03.evaluation report INPUT.json OUTPUT.json` で再集計する。以下は形式を示す架空例。

```json
{"mode":"synthetic","lecture_match":{"reference":"assisted","rows":[{"event":"example","expected":5,"before":2,"after":5}]}}
```

実測は `mode=measurement`。独立した人手判定は `human`、Quri等で支援した参考判定は `assisted`。出来事IDは重複不可。正解は主な講義回1〜13または対象外0とし、判定不能の予測は `null` で誤りに含める。正解別に第1〜8回、第9〜13回、対象外の3群で一致率と改善・悪化の件数を返す。改善・悪化は判定不能から一致、一致から判定不能への変化も含む。各群の `missing_before` と `missing_after` に判定不能数を示す。補助指標 `paired_before` と `paired_after` は両条件で判定できた同一の出来事だけを分母にする。対象外を選んだ回答は有効な判定として残す。空の群は未測定。これは主な回の一致を調べる補助指標で、複数の許容回を扱う正式評価は別に行う。

拡張集計では全行に真偽値 `judge_held`（AIの保留）、`review_prompt`（自動保留せず再確認を促したか）、`operator_held`（人の最終保留）を付ける。AIの保留は機械全体の保留に含める。確認を促しただけの例は検出数に加えず、その後に人が誤りを保留できた数と、正しい例を人が新たに保留した数を別に返す。N02の目標判定には機械全体の結果を使う。

<a id="dev-grade"></a>

## 開発用実論文の人手採点

開発用入力と保存済み応答だけを使う。全ファイルをリポジトリ外の非公開フォルダに置く。以下は `$PRIVATE` をその絶対パスに設定し、各段階のJSONをブラウザから同じ場所に保存する例。HTMLはオフラインで開く。

```sh
export PYTHONPATH=src
grade_pilot() {
  uv run --locked python scripts/grade_pilot.py --papers "$PRIVATE/input.json" --report "$PRIVATE/report.json" "$@"
}
grade_pilot --sheet "$PRIVATE/lectures-blind.html"
# 原題と要旨だけで講義回または対象外を選び、理由とともに保存する
grade_pilot --lectures "$PRIVATE/pilot-lectures.private.json" --sheet "$PRIVATE/accuracy-blind.html"
# 出典の文番号に基づいて要約と解説をそれぞれ判定し、結果を保存する
grade_pilot --answers "$PRIVATE/pilot-lectures.private.json" "$PRIVATE/pilot-accuracy.private.json"
```

採点を中断するときは「途中保存」を押す。保存先を確認し、同じシートの「途中版を開く」で再開する。途中版には `format=pilot-progress-v1`、版、段階、回答が入る。異なる資料、版、段階、不正な選択肢を拒否し、全問入力済みの途中版も集計に使わない。保存の完了はブラウザのダウンロード履歴で確認する。

第1段階に原稿やAIの選定結果を含めない。全資料の回答が揃うと第2段階の原稿を出力できる。入力・応答・講義一覧の版と回答ID集合が一致する場合だけ集計する。人が関連ありとした全件を講義一致率の分母とし、AI未判定は正解に含めない。人が対象外とした資料では誤採用と未判定を分ける。要約・解説が両方とも根拠と整合する原稿だけを正解とする。回答未提出時は `human=null`。開発者本人の事前知識や回答ファイルの編集は防げないため、独立した最終評価には流用しない。

## cs.CL の収集記録を order に渡す

[候補の取り出し](../../src/pjt03/daily/export.py)の `candidate_input(store, permit, now)` は、candidate 用の許可を読み出し前後で確認し、現行の許可または明示的に引き継いだ候補用許可の確定分だけから非公開の入力ひな形を作る。除外対象は版なし出来事IDで全版を除き、除外した版の件数を `excluded_count` に残す。見出し・要旨・照合ハッシュ・許可の内容は出力しない。同じ論文の改訂は共通の版なしURLでまとめ、版は `version_id` で固定する。言語は取得記録から確定できないので `und` とする。

1. ひな形の `development` に開発で使った出来事とURLを反映し、`compare` に実際の比較群の出力全体（`sha256` を含む）を追加する。ハッシュは電子署名ではない。比較対象が0群の場合も、実際の観測結果から compare を実行して不足を記録する。架空の群で代用しない。
2. 取り出した候補は許可済みのメタデータの範囲で `usable=true`、収集経路内では `model_used=false` とする。実行前に利用権と別経路での処理履歴、別報道の出来事ID、取りこぼしを照合する。取得0件は未確定・許可版の違いでも生じる。件数だけで収集完了を判定しない。モデルへの送信許可はこの操作では付与されない。
3. 期間延長では `extended` の変更で許可の版が変わる。旧版の記録の利用が引き続き認められ、除外条件にも変更がないことを確認して、同じ台帳の `renew` を経て、初回分と延長分を合わせて再出力する。同一版が再出現した場合は初回記録を維持する。初回入力をそのまま含まない場合は split の照合に失敗する。撤回・期限切れ・条件変更時は旧記録の再利用を止め、不足理由を記録する。

接続試験は `python -m pytest -q tests/test_daily_export.py tests/test_evaluation.py`。架空のRSSからMoto上の候補用保存先を経て、除外と版の統合を行う。

<a name="ledger-input"></a>

### 台帳からの評価入力

**作業時間比較**　12月28日0時13分以降、最終枠の実行権の満了と収集停止を確認してから、運営が既存の[観測レポート](../../infra/terraform/README.md#report)のコマンドに `--comparison-records "$PRIVATE/development-and-seen.json" --output "$PRIVATE/records-candidate.json"` を追加する。出力先はリポジトリ外の新規ファイル。通常レポートは引き続き件数だけを返す。入力JSONには `development` と `seen` を指定する。各配列は開発に使った論文と、計測前に内容を見た論文の原記録で、各行が `canonical_url` を持つ。閲覧がなければ seen は空配列とする。

比較群作成時のみ、[観測レポート](../../src/pjt03/entrypoints/report.py)が本人限定の先行運転表から取得成功分のURLを自動で開発分に加える。版を外したURLから出来事IDを再計算し、同じ論文を含む日を選定から外す。先行運転表や初期化記録を読めなければ出力を中止する。識別不能で取得全体を保留した回は、原稿化も閲覧もできないので対象に含めない。

[比較群作成](../../src/pjt03/evaluation/observed.py)では取得完了とページの整合性を検証し、完全な日だけを選定対象とする。見出しとカテゴリを機械判定に使い、出力は `compare`（群・欠測・ハッシュ）、`development`、`comparison`（照合用URLと出来事ID）に絞る。要旨を読み出さず、6群に足りなければ不足を残す。観測期間中と標準出力への書き出しは拒否する。

**候補収集**　`coverage.slots` に対象日と最終補完を時刻順で記録する。ZERO は正常0件、MISSING は起動記録なし、FUTURE は未到来、INCOMPLETE は解析保留あり。失敗、復旧、試行数も記録する。延長時の旧補完と同日夕方の枠は別のキーを使う。抽出前に `coverage.complete` と取得元の掲載範囲を確認する。全枠成功でもRSSから消えた論文の存在は検出できない。抽出順序の記録に実施状況とハッシュを引き継ぐ。

**通常配信**　`export daily` は日別のISSUE・WEB_CHECK・MONITOR・NIGHTと有料要求のTRY、予約日ごとのTOTALを照合する。掲載前の失敗も費用に含め、配信日と予約日を別に保持する。6時45分の検査済み候補数、掲載時刻、承認版のハッシュ、掲載数と重複、監視の成否を記録する。候補数不明なら承認込み配信率を未測定とする。[費用判定](../../src/pjt03/evaluation/metrics.py)は `DAILY_API_TARGET_MICRO_USD` に配信日数を掛け、期間合計と整数で比較する。14日分の記録、精算、費用照合がそろうまで `costs.target` は未確定とする。インフラ費は判定に含めない。[境界試験](../../tests/test_evaluation.py)で目標総額とその前後1マイクロ米ドル、欠測、照合未完了を確認する。人手による誤り判定とインフラ費は未入力のまま区別する。

**端末内のWeb単独運転**　`web_only=true` のとき、`listed_at` はDB確定時刻、`completed_at` は[同一版のHTTP照合](06-delivery.md#local-check)が期限内に成功した時刻とする。成功記録がなければ後者は `null`。旧形式を含め、`web_confirmed=true` と定刻内の確認時刻がそろわない日は配信率の分子、実配信日数、システム成功日数に算入しない。配信確認後に7時15分の再確認でWeb停止を検知した日は配信済みかつシステム失敗とし、ローカルWebに起因する障害は `internal` に含める。Slack送達、人の閲覧、学習効果はこの記録から推定しない。

```sh
uv run --locked python -m pjt03.daily export daily --policy "$PRIVATE/daily.json" --out "$PRIVATE/operations.json"
uv run --locked python -m pjt03.evaluation report "$PRIVATE/operations.json" "$PRIVATE/metrics.json"
```

<a name="operator-quality"></a>

## 先行運転での確認時間とAI評価

[集計処理](../../src/pjt03/operations/insights.py)は[収集開始時刻](../../src/pjt03/daily/early.py)を境に、集計対象の末日を当日から翌日に切り替える。日本時間で先行運転は16時、通常配信は18時。末日を含む7配信日を集計し、前日に準備した原稿と翌朝の掲載を同じ配信日に数える。承認済みは現在の状態、掲載は朝の掲載記録、監視の正常率は結果がある日を分母とする。確認時間は保存された操作の合計。推論費用は失敗を含む精算済み試行の推定額で、精算待ちや記録不足は未確定。支出上限は従来どおり予約日で管理する。

<a name="current-listing"></a>

管理画面の `published` は朝の確定件数。原稿の審査は初回予定日、掲載は実際の配信日に帰属する。`visible` は閲覧権限を確認した一覧を掲載日別に数え、追加掲載の内数を `features`、全期間の合計を `visible_total` とする。朝の記録も追加掲載もない日は未測定。朝の掲載が0件のときだけ `zero_reason` に審査状況・期限・収集結果等から判定した理由を返す。判断コメントと原文は返さない。

- 人が明示的に正誤を選び、AIの通過・内容上の保留が確定した原稿を数える。通信障害、形式不備や判定不明は除く。設問だけの変更は同じ原稿とし、同一の論文・記事修正回数では最後の有効な判定を使う。
- 一致率は全判定、検出率と見逃し率は人が誤りありとした件数、誤保留率は誤りなしとした件数を分母とする。分母0は未測定。保留理由と人が見つけた誤りが同一かまでは判定しない。
- 初稿全体と修正版全体は母集団が異なる。同じ論文の初稿と最後に判定した修正版がそろった組について、誤りの解消・残存・新規発生を別に数える。人がAI判定を見てから評価するため、指示文別の差だけで改善効果を断定しない。

### 先行運転の全期間を比較する際の分母

前夜の試行は翌朝に帰属させる。[全期間レポート](09-web-admin.md#early-report)では監視予定の7時15分までを判定前とし、監視が届かない日は起動の受付猶予が終わる7時18分に欠測とする。Web確認の締切は7時15分のまま。夜間処理・掲載枠・監視の欠測を分母に残す。掲載版の一致、期限内のWeb確認、掲載数、夜間処理、監視の正常性がそろった日だけ正常に数える。再確認で復旧した日を内訳で区別する。

日別の掲載は確定時点で数える。推定単価は判定前を除いた日の推定費用合計を同期間の掲載数合計で割る。掲載0件の日の費用も含める。件数か費用が未確定、または掲載総数0なら単価を出さない。判定前の日を含むモデル別の予約・精算状況は別表にする。
