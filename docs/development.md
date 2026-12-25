# AIE Journalの開発・再現手順

読者として試すときは、[記事一覧と簡易版の起動手順](../README.md#demo)から始めてください。以下は別の環境で動きを確かめたい人向けの手順です。すべてリポジトリ直下で実行します。Python 3.14、uv、make を使い、仮想環境は既定で `~/.cache/pjt03/venv` に置きます。Next.js版は[指定のNode.js](../web/.nvmrc)も必要です。

[デモ](#demos) · [自動試験](#local-test) · [定期実行と観測](#operations)

<a name="demos"></a>

## デモの種類

### 設問と承認を手軽に試す（静的デモ）

Node.jsは不要です。画面構成は[記事一覧の画像](images/daily.png)と異なります。

```sh
make preview
```

生成された `preview/index.html` をブラウザで開きます。「今日の記事」で問題に答え、「選定の記録」で運営側の出典確認・承認・修正依頼を試せます。再読み込みすると回答は消えます。

### 静的デモで復習の仕組みや情報源の追加を試す

「7日後の復習」で時計を進めると、判断か理由を間違えた場合に、同じ考え方を使う別の問題が表示されます。両方正解した場合は「追加の練習（任意）」を選べます。架空のプロフィールで動きを確かめる機能で、先行運転では個人の回答履歴を使った推薦は行いません。

`preview/sources.html` では架空のRSSを追加できます。接続と保存は模擬操作です。

### Node.jsを使わずに検索・採点・取り下げを試す（Python版）

```sh
make daily-demo
make daily-web
```

1. 1行目で架空の2日分を処理し、掲載が各日3件・1件で、再実行しても重複しないことを確認します。
2. 2行目で一時パスワード（ASCII英数字16文字以上）を入力します。[記事一覧](http://127.0.0.1:8765/)の検索欄に「正答率」と入力します。講義回を第4回、配信日を2026年12月2日に絞り、記事を開いて判断と理由を選びます。架空の出典リンクには接続できません。
3. [運営画面](http://127.0.0.1:8765/admin) に `admin` と一時パスワードで入り、記事を取り下げます。古い画面からも回答できなくなります。Ctrl+Cで終了するとデモの記録は消えます。

Google Chromeがあれば `make verify-daily-web` で上記の検索・採点と取り下げを自動確認できます。初回はPlaywrightを取得します。一時サーバーを自動で起動・停止するので、手動の起動やパスワードの入力は不要。

<a name="draft-reader"></a>

### 未承認原稿を確認する（非公開の入力が必要）

[Next.js版のビルド](../README.md#local-reader)後、開発用の入力10件と、その実行の完了報告を指定します。どちらもリポジトリ外に保管しています。保存済みの原稿を再検査するため、新しい取得や推論は行いません。

```sh
make reader PAPERS=/path/to/input.json REPORT=/path/to/completed-report.json
```

同じ端末で [AIE Journal](http://127.0.0.1:8766/) を開きます。終了は Ctrl+C。別のターミナルで `make verify-reader` を実行すると、起動中の画面をChromeで検証できます。操作IDの有効期間は15分。

同じ入力で `make verify-daily-papers PAPERS=/path/to/input.json REPORT=/path/to/completed-report.json` を実行すると、[一時DBでの承認・掲載・採点](detailed-design/11-testing.md#daily-test)も検証できます。モデルを再度呼び出すことはありません。

未承認原稿の確認画面には認証がありません。端末内の他のプロセスを信頼できる環境でのみ使い、ポート転送や外部公開は避けてください。[試験範囲と制約](detailed-design/11-testing.md#web-test)を参照。

<a name="local-test"></a>

## 自動試験と評価の再現

| コマンド | 確認する内容 |
| --- | --- |
| `make verify-daily-reader` | Next.jsのビルド後、Chromeで記事の検索・採点・取り下げを確認します。 |
| `make verify-submission` | ステージ済みのファイルとGit履歴を調べ、ローカル専用ファイル（`AGENTS.override.md` 等）の混入や既知の鍵形式を検出します。READMEの必須項目も確認します。 |
| `make check` | 静的検査、通常試験（`make test`）、収集デモ（`make demo`）。[架空の4項目](detailed-design/04-collection.md#example)から初回2件、再実行時0件を追加します。 |
| `make check-contract` | [契約試験](detailed-design/11-testing.md#web-test)、型の再生成差分、回答前と採点後の型の区別。事前に [Node.jsの指定版](../web/.nvmrc) で `npm --prefix web ci --ignore-scripts` を実行します。受講生用と管理用の型をまとめて更新するには `npm --prefix web run generate`、片方だけなら `generate:reader` または `generate:admin` を使います。`npm --prefix web run check:generated` は両方の差分をファイルに書き込まずに調べます。 |
| `make test-infra` | プレビュー用ZIPを生成し、5構成のTerraformモック試験を実行します。実環境の状態ファイルと認証情報は使いません。 |
| `make daily-test` | 収集・掲載・費用管理を含む[日次処理の結合試験](detailed-design/11-testing.md#daily-test)。 |
| `make model-probe` | 3社のモデルAPIへの接続を固定応答で再現します。 |
| `make verify-preview verify-sources verify-login` | Chromeで画面と模擬認証を検査します。初回はPlaywrightを取得します。 |

[GitHub ActionsのCI](../.github/workflows/ci.yml) では、すべてのpush・プルリクエスト・手動実行で `Verify Submission` が全履歴を取得し、`python3 scripts/check_submission.py` で提出物を検査します。`main` へのpushと手動実行では、以下の3種類の検査もすべて実行します。作業ブランチへのpushでは提出検査だけを行います。

プルリクエストでは[変更ファイルの判定](../scripts/ci_checks.py)に従い、該当する検査をすべて実行します。移動したファイルは移動元と移動先の両方で判定します。ベースブランチの変更時にも再実行するため `pull_request` の `edited` イベントを有効にしており、タイトルや本文を編集したときも再実行されます。

| 変更箇所 | 提出検査に加えて実行する検査 |
| --- | --- |
| `web/`（下記の生成型を除く） | Web（型の再生成差分・TypeScript・単体試験・運営画面を含む静的ビルド） |
| `tests/`・`docs/requirements.md`（Python試験が参照） | Python（`make check-local`） |
| `src/`（`infra/preview/web.tf` が参照）・`infra/` | Pythonと基盤（`make test-infra`） |
| `docs/`（`docs/requirements.md` を除く）・ルートの `README.md` | なし |
| `contracts/`・`web/src/generated/`・`config/`・`Makefile`・CI設定など上記以外、差分なし、差分取得失敗 | Python・基盤・Web |

`CI Gate`（手動実行時は `Manual CI Gate`）は変更判定と提出検査の成功を確認し、必要な検査の失敗・中止・予定外のスキップを検出します。ブランチ保護を使う場合の必須チェックは `Verify Submission` と `CI Gate` です。AWSへの配置、実モデルの呼び出し、Chromeでの操作試験はCIの対象外です。

TerraformのAWSプロバイダーを更新したときは、対象の構成ごとに `terraform -chdir=infra/<構成名> providers lock -platform=darwin_arm64 -platform=linux_amd64` を実行し、MacとCIの両方の検証値を `.terraform.lock.hcl` に記録します。

DynamoDB Localを含めて試す場合はDockerを用意し、8000番ポートを空けます。[試験スクリプト](../scripts/test_local.sh)が一時DBを起動・停止します。静的検査と収集デモも含める場合は `make check-local` を使います。

```sh
docker pull amazon/dynamodb-local@sha256:6ada631ec7aa5fc83446855eb17233e3dad184fec47477e8140c6c569cfe0c86
make test-local
```

架空20例を使った照合試験の現行版は `UV_PROJECT_ENVIRONMENT="$HOME/.cache/pjt03/venv" PYTHONPATH=src uv run --locked python scripts/compare_judge.py` で再現できます。AIは呼び出しません。旧版は [eb500fe](https://github.com/fu-rkawakami/lecture-ai-engineering-2026-pjt03/commit/eb500fe) で同じコマンドを実行します。実論文を加工した試験と実測結果の再集計には非公開の記録が必要です。

[評価用データの抽出と採点](detailed-design/08-trial-evaluation.md)は次のコマンドで再現できます。出力の `mode` が `synthetic` なら架空データの集計結果。

```sh
UV_PROJECT_ENVIRONMENT="$HOME/.cache/pjt03/venv" PYTHONPATH=src uv run --locked python -m pjt03.evaluation demo
```

<a name="operations"></a>

## 定期実行と観測

実際の運転では外部通信が発生し、AWSやAIの利用料がかかる場合があります。手元のデモとはデータと認証情報を分けてください。

- **先行運転**　[運転手順](../infra/operations/README.md#early)に従い、Terraformで `early=true`、`keep_early=true`、`enabled=true` を設定します。適用後は起動時刻・権限・停止期限を確認します。
- **比較用の観測**　記事作成とは別に、[観測用の環境](../infra/terraform/README.md)でarXivの言語処理分野（cs.CL）の新着情報を取得します。`enable_schedule=false`、`fetch_enabled=false` で配置し、権限と動作を確認後に両方を有効化します。12月14〜27日は15分ごとに起動し、毎日18時の未完了分だけを取得します。このデータはAIに送信せず、掲載にも使いません。同じ情報源を手元で並行取得しないでください。
- **端末内での再現試験・代替運転**　[Next.jsをビルド](../README.md#local-reader)してから、[日次運転の手順](detailed-design/10-infrastructure.md#daily-local)に沿って専用のDynamoDB Localとリポジトリ外の許可・除外記録を用意します。手順にある `init daily` コマンドで初期化し、同じ許可ファイルを指定して `schedule daily` と `serve daily` を別々のターミナルで起動します。18時に選定を始め、翌朝6時45分までに承認した記事を7時に最大3件掲載します。ブラウザを閉じても両プロセスは起動したままにします。`status daily` でWebの表示確認と7時15分の再確認を点検します。終了は各端末でCtrl+C。
- **端末内の情報源設定**　日次Webを終了してから `make sources` で[管理画面](http://127.0.0.1:8765/)を開きます。`config/sources.local.json` はGit管理外だが同期され得るため、秘密情報は入れません。「接続テスト」は外部へ1回アクセスします。設定はAWSに自動反映されません。[代替観測の条件](detailed-design/10-infrastructure.md#observation)を満たした場合は `make observe-once` で手元の取得枠を1回処理できます。
