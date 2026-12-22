# 開発用論文を使う一度限りの試運転

[入力条件](../../docs/detailed-design/05-editorial.md#paper-input)・[予算と続行条件](../../docs/detailed-design/03-run-control.md#paper-budget)・[集計結果](../../docs/detailed-design/11-testing.md#paper-results)

運用用ZIPの作成時は pdftotext と、リポジトリ外の発注書v1.0を指す環境変数 PJT03_ORDER_PDF が必要。--fixture-only はオフラインのインポート試験専用。

## まず手元で確認する

通常の検証は外部通信を使わない。リポジトリ直下で次を実行する。

```sh
make check
```

[10件の架空入力を使う試験](../../tests/test_paper_pilot.py)はAWSと推論応答を模擬する。実データは含まない。試験中の収集関数やCognitoのデモと独立している。

## 入力と実行環境

実行には個別の対象・費用・送信先の許可が必要。初回試験の台帳は処理済みのため、そのまま再実行できない。台帳を削除したり、成功扱いで未精算額を解放したりしない。

1. [arXiv API](https://info.arxiv.org/help/api/user-manual.html) の `id_list` で開発用の既知の論文をまとめて取得する。[利用条件](https://info.arxiv.org/help/api/tou.html)を確認し、単一接続で3秒以上の間隔を空ける。実観測とは別に、初版と対象版の日時を確認し、比較・最終評価から除くIDを記録する。
2. Atomの各エントリから版付きID、タイトル、要旨、初版・更新日時を取り出し、カテゴリに `cs.CL` があるものに絞る。文字列の空白を `" ".join(value.split())` で整え、[指定の6項目](../../docs/detailed-design/05-editorial.md#paper-input)を10件の配列として固定する。記事データはGitの外に置く。本文、PDF、教材、正解集合は使わない。
3. `PJT03_MANIFEST` には配列を `pjt03.common.config.encoded` で直列化したSHA-256を使う。対象と順序の一致を確かめる。入力の出所と利用条件は担当者が事前に確認する。
4. [認証確認の手順](../editorial-check/README.md)と同じ固定版の依存ライブラリを用意する。Terraformの状態、作業先、ZIPはこの実行用の同期外の別ディレクトリに置く。`scripts/build_paper_pilot.py --order-pdf "$PJT03_ORDER_PDF"` に依存先とZIP出力先を渡す。論文や秘密値をZIPに入れない。

## 講座AWSでの手動実行

- 講座の個人用SSOで割当先を照合し、専用のローカルバックエンドでこのディレクトリだけを初期化する。変数は `account_id`、`zip_path`、`manifest_sha256`。初回は `read_until` を省略する。新規リソースは関数、IAMロール、インラインポリシー、費用台帳、ログ、非同期再試行設定の6件。
- コードハッシュ、ロールと権限、入力ハッシュ、定期起動や関数URLがないことを確認する。空の配列は `MANIFEST_MISMATCH`。試験中だけ `read_until` に30分以内のUTC期限を指定する。ポリシーと関数の期限だけが変わる計画を確認する。
- AWS SDKの試行総数を1に固定し、読取タイムアウトを関数の720秒より長くする。`RequestResponse` で `papers` に承認済みの配列を渡す。HTTPやモデルの生の応答をログに出さない。同期応答を非公開領域に保存する。途中で通信が切れた場合は台帳を照合する。
- 最初の選定1件のみが未確定なら[未送信分の続行](../../docs/detailed-design/03-run-control.md#paper-budget)を検討する。通常の入力に `continue_after` を加える例外操作で、先の予約額を合計に含める。自動起動しない。
- 終了直後に `read_until` を外して再適用する。IAMの読み戻しで鍵の参照権限がないこと、関数の期限設定が空であること、台帳の支出と未精算額、最終計画の差分なしを確認する。

## 端末内で結果を見る

`PAPERS` と `REPORT` は非公開の入力配列と同期応答のパス、`PAGE` はGit管理外の新しいHTMLのパス。書き出したファイルには要旨や正解が入る。共有サイトへの配置と試読には使わない。

```sh
umask 077
PYTHONPATH=src uv run --locked python -m pjt03.entrypoints.paper_review "$PAPERS" "$REPORT" "$PAGE"
uv run --locked --with playwright==1.66.0 python scripts/verify_paper_review.py "$PAGE"
```

ブラウザの検査は原稿が1件以上ある場合に実行する。表示中は回答を保存せず、原文へのリンクを開いたときだけarXivに移動する。
