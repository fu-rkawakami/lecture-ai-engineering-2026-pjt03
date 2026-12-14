# PJT03 AIE受講生向けニュース共有ツール

## 最終課題での取り組み

講義で学んだ判断を、別のニュースでも使えるか試す。手元では架空RSSから出典をまとめ、固定したモデル応答を検査して朝の3件を選び、判断問題の採点と7日後の復習まで再現できる。実ニュースを使う配信はまだ開始していない。

[要件定義書](docs/requirements.md) · [基本設計書](docs/basic-design.md) · [詳細設計書](docs/detailed-design/README.md) · [F01の入出力例](docs/detailed-design/04-collection.md#example)

### 1. 架空のニュースで7日後の復習を試す

Python 3.14、[uv](https://docs.astral.sh/uv/) と make を用意し、リポジトリ直下で実行する。初回はロックされた依存パッケージを取得する。仮想環境の既定の保存先は `~/.cache/pjt03/venv`。デモと通常のテストには、AWSの認証情報もDockerも必要ない。

```sh
make preview
```

生成した `preview/index.html` をブラウザで開く。サーバーの起動は不要。自作の架空記事、固定したモデル応答、架空プロフィールだけを使う。授業の試読用問題や実ユーザーのデータは含まない。ページの再読み込みで回答が消える。

1. **今日の記事**　出典2件を見比べ、同じ発表が1件にまとまったことを確かめる。設問版ごとに選択肢と理由を並べ替えている。判断と理由を一つずつ選ぶと、講義とのつながりや各案が成立する条件を確認できる。
2. **7日後の復習**　時計を直前と7日後で切り替える。同じ「比較条件をそろえる」という判断を、検索の正答率から分類モデルの応答時間に題材を変えて練習する。初回が両方正解なら任意の追加練習として表示する。
3. **選定の記録**　7項目から2媒体の同一発表をまとめ、対象外2件と数値不一致の1件を除いて3件を模擬掲載。「確認を開始」で出典の根拠番号と要約案・解説案を見比べ、模擬承認か修正依頼を選ぶ。確認時間は画面内だけで表示する。別の操作で記事を取り下げ、設問と復習が同時に止まることも試せる。

Chromeがある環境では、任意の `make verify-preview` で[画面テスト](scripts/verify_preview.py)を実行できる。初回はテスト専用のPlaywrightを取得する。テストは空のプロファイルを使い、オフラインで5通りの画面幅を確認する。PC幅とスマートフォン幅の結果は `preview/screenshots/` に出力する。生成したHTMLと画像はGit管理外。

[編集の判定](docs/detailed-design/05-editorial.md) · [復習の判定](docs/detailed-design/07-learning.md) · [結合試験](docs/detailed-design/11-testing.md)

### 2. 収集だけを架空の4件で試す

```sh
make demo
```

[架空の入力](tests/fixtures/boundary.xml)を順に処理し、3行の結果を表示する。日時は日本時間。毎回、Motoで独立した空のテーブルを作り、デモ終了時に破棄する。

| 操作 | 模擬GET | 今回の新規 | 確認できること |
| --- | ---: | ---: | --- |
| 12月29日18時の初回 | 1 | 2 | 4件から期間外1件と同じ応答内の重複1件を除く |
| 同じ枠を再実行 | 0 | 0 | `ALREADY_DONE` で初回の集計を返す |
| 翌日18時に同じRSSを受信 | 1 | 0 | 保存済み2件を `known` として区別する |

「枠の確定件数」は保存済みの実行記録。「今回の新規」だけが今回増えた件数を示す。

### 3. 試験とレビュー

```sh
make test   # 外部接続を禁止したテスト
make check  # 静的検査、書式、テスト、デモ
```

[DynamoDB Local](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/DynamoDBLocal.DownloadingAndRunning.html) で保存処理を確認する場合は、専用のテスト用インスタンスを `http://127.0.0.1:8000` で起動してから `make test-local` を実行する。書式検査と収集デモも一緒に試すなら `make check-local` を使う。DBの試験には毎回ランダムな接尾辞を持つテーブルを作成し、自分で作成したテーブルだけを終了時に削除する。デモの試験は引き続きMotoを使う。実際の観測用DBとは分ける。

| 注目点 | 実装 | 試験 |
| --- | --- | --- |
| 時刻の境界、正規化、XMLの拒否、許可した項目の照合 | [RSSの解析](src/pjt03/collection/feed.py) | [T01・T11](tests/test_feed.py) |
| 実行権の競合、記事ごとの保存、中断後の復旧 | [トランザクション](src/pjt03/adapters/dynamo.py)・[保存処理](src/pjt03/collection/persistence.py) | [T01・T05](tests/test_progress.py) |
| 取得元の停止、再試行、次の定時取得を優先する条件 | [実行管理](src/pjt03/run_control/job.py)・[再試行](src/pjt03/run_control/policy.py) | [T05](tests/test_retry.py)・[追加の境界例](tests/test_edge_cases.py)・[版の変更と並行実行](tests/test_revision_recovery.py) |
| 用途・接続先を制限し、記事や例外の内容を出力しない | [共通設定](src/pjt03/common/config.py)・[実行入口](src/pjt03/entrypoints/collect.py) | [設定と例外](tests/test_boundaries.py) |
| 最終成功枠、未起動、未取得、未解消の欠落を別々に数える | [稼働確認](src/pjt03/collection/monitor.py) | [14日間の模擬運転](tests/test_observation.py) |
| 観測と評価候補の切り替え | [取得制限の引き継ぎ](src/pjt03/collection/handover.py) | [T05・T11](tests/test_handover.py) |
| 同一発表の判定、選定、出典と生成結果の照合 | [編集処理](src/pjt03/editorial/workflow.py) | [T02・T04・T09](tests/test_editorial.py) |
| 版別の承認、掲載順、別事例の推薦 | [掲載](src/pjt03/delivery/edition.py)・[復習](src/pjt03/learning/practice.py) | [T03・T06・T08](tests/test_practice.py) |
| 模擬掲載、採点と推薦の組み合わせ、取り下げ | [デモ生成](src/pjt03/entrypoints/preview.py) | [出力と用途の検査](tests/test_preview.py) |

**2026年12月14日の検証記録**　Python 3.14.6で入力違いを含む245ケースを試した。Moto 5.2.7では244件成功し、同時書き込みの1件は対象外。DynamoDB Local 3.3.2を使う構成では245件すべて成功した。Ruffの静的検査・書式検査も通過。デモはChromeのオフライン環境で幅320・390・830・1,024・1,392pxを試し、検索、回答前の手がかりの非表示、採点、推薦、模擬承認、修正依頼、取り下げ、リセット、外部要求0件を確認した。実機での試読や学習効果の測定は未実施。

### 4. 定期実行の検証範囲

入口の `dispatch` は予定日時と、呼び出し元から渡した取得処理・取得元一覧を使う。イベントから接続先や用途を変更できない。1回の起動で全取得元が10分の処理時間を共有する。未取得の枠があれば次のGETから条件を付けず、範囲を確認する。条件を付けずに304を受けた場合は成功位置を進めない。実行中に版が変わったときは、[旧枠の終了と照合](docs/detailed-design/03-run-control.md#states)に従う。

[模擬運転](tests/test_observation.py)では2026年12月14〜27日の時計を15分ごとに進める。初回の取得に成功し、その後に変更がない場合の例で、1,344回の起動に対し、6時間ごとの取得元が56回、日次の2取得元が各14回、合計84回の模擬GETになる。待機中の確認をGETとして数えない。この試験結果は講座AWSでの連続運用の実績には含めない。

### 5. 情報源と利用範囲

デモとテストでは自作データと `.invalid` のURLを使う。[実取得元の設定](config/sources.json)は空。実データの取得・定期起動は無効で、個別の取得元の採用も未確定。講座環境への配置予定は[インフラ設計](docs/detailed-design/10-infrastructure.md)を参照。

- 記録対象はメタデータ。RSS全文、説明文、本文、認証情報は保存しない。比較用のSHA-256は説明文・本文ごとに許可した項目だけを記録する。ハッシュから元の文章は復元できない。
- 通信を始める前に、利用条件、取得間隔、実行環境、対象期間を確認する。保存・生成・外部送信・配信の判断は[取得元の管理方針](docs/requirements.md#n01)に従い、別々に行う。
- 既存の一覧を順次更新するRSSと、日別の更新で項目が入れ替わるRSSを区別する。日別の試験では米国東部の配信日を使う。休配日の例外、発行元固有の書式は実取得前に検証する。

### 6. 実環境で確かめる項目

[原稿検査用の架空20例](tests/fixtures/news/checks.json)では、通過12件、数値不一致4件、判断見送り2件、書式不正2件が想定どおりになった。検査の境界を試すために件数を決めた例で、Bedrockの保留率や評価用20件の測定値には使わない。

選定内容、要約、独立した照合結果、設問は[固定応答](tests/fixtures/news/synthetic.json)。入力との照合、保留、順位、承認の版管理、採点、推薦はPythonで行う。デモの運営操作は模擬入力で、ブラウザには事前計算した結果と例題の正解も含まれる。実配信や試読実験には使わない。

今後は利用条件を確認した取得元との接続、許可された資料の隔離保存、講座AWSの権限と定期起動、実モデルによる関連判定・生成・検査、承認履歴と回答集計の永続化、認証付きWebとSlack送達を個別に検証する。
