AIエンジニアリング実践講座 2026 最終課題<br>
**PJT03 · AIE受講生向けニュース共有ツール**

# AIE Journal ｜ 講義で読むAIニュース

AIE Journalは、最新のAIニュースを自動で集め、日本語の要約と講義に結び付けた解説を受講生に届けるWebアプリだ。新製品やサービスの発表、企業でのAI導入事例、研究成果など、幅広い話題を想定している。

[画面を見る](#screens) · [検証結果](#verified) · [デモを試す](#demo) · [定期実行](#schedule) · [利用条件](#licenses) · [設計書と版管理](#versioning)

## 最終課題での取り組み

以下の3つの課題の解決を目指す。

| 課題 | AIE Journalでの対応 |
| --- | --- |
| 1. 受講生の情報への接触の少なさ | Slackを見逃しても、Webで毎朝の新着を一覧でき、講義回やキーワードで過去の記事を探せるようにする。 |
| 2. 講義と実社会の動向の結びつきの弱さ | 記事ごとに関連する講義回と着目点を示し、実務での判断を問う問題を添える。 |
| 3. 情報を選んで届ける運用の負担 | 収集・選定・下書き作成を自動化し、運営は出典の確認と必要な修正・承認に集中できるようにする。 |

**最も重視したのは課題2。** ニュースを読む機会が増えても、講義で学んだ知識をいつ、どう使うかは分かりにくい。そこで、新技術の採用を検討する場面などを取り上げ、受講生が自分で判断を試せるようにした。

### AIE Journalの独自性

**AIニュースを、読むだけで終わらせない。**

記事に、講義で学んだ考え方を使って実務上の判断を練習できる問題を添える。受講生は自分の判断とその理由を選び、解説を読んで考え方を振り返る。

#### 判断問題の例（架空）　通販サイトのヘルプ検索

購入者が「届いた靴を別のサイズに交換したい」と検索したとする。候補には「返品・返金の手続き」と「サイズ交換の手続き」がある。この場合は「サイズ交換の手続き」が一番上に出れば正解だ。

この通販サイトは、どの記事を上位に表示するかを決めるルールを変更し、**質問に合ったヘルプ記事が1位に表示された割合**を次のように発表した。

| 検索方式 | テストに使った質問 | 正答率 |
| --- | --- | --- |
| 旧方式 | 顧客から実際に届いた問い合わせ | 76% |
| 新方式 | よくある質問（FAQ）に載っている短い質問 | 84% |

> 正答率が上がったのは、検索の仕組みを変えたからだろうか。追加で一度だけテストできるなら、どう比べる？

新方式のテストに使った質問が、単に簡単だった可能性もある。そこで、第4回の講義で学んだ「比較条件をそろえる」という考え方を使う。**新旧の検索システムに同じ質問を入力し、1位に表示された記事を同じ基準で採点する。**

### 特に評価してほしい点

- **別の事例でも判断できるか。** [7日後の試読実験](docs/requirements.md#sec08)では、解答例を読んだ場合と、自分で判断と理由を選んでから同じ解答例を読んだ場合を、初見の事例で比較する。学習効果は未測定。復習推薦は端末内で架空プロフィールを使って検証した。
- **照合AIが見逃した誤りを、運営が確認できるか。** 実施主体・比較条件・因果関係に注意が必要な主張を示し、該当する原稿は確認を記録するまで承認できないようにした。記事と設問は別々に承認する。

<a name="screens"></a>

### 読者の画面

![AIE Journalの記事一覧。講義回や配信日で絞り込み、見出しと要約から記事を選べる。](docs/images/daily.png)

[検索の正答率を扱う記事と判断問題を見る](docs/images/question.png) · [この画面を手元で動かす](#local-reader)

画面はNext.jsの日次配信デモ。記事と配信日は架空で、2日分の計4件を表示している。

<a name="verified"></a>

### 実装と検証の範囲

#### 照合AI（LLM-as-a-Judge）と運営の確認手順

照合AIが誤りを見逃す条件で、プログラムが自動保留した件数と、保留せず運営に確認を促した件数を分けて比較した。各行の分母は誤りを1か所ずつ加えた10例。矢印は確認手順の改善前から改善後への変化を示す。

| 試験と条件 | 自動保留 | 運営に確認を促した | どちらもなし |
| --- | ---: | ---: | ---: |
| [架空の原稿](docs/evaluation/judge-comparison.md)で、AIが全件を通す応答を固定 | 4 → 4 | 4 → 6 | 2 → 0 |
| [実論文の照合を通過した開発用原稿2件](docs/detailed-design/11-testing.md#pilot-replay)から各5例を作り、誤りを加える前の照合結果を使用 | 4 → 4 | 0 → 6 | 6 → 0 |

架空の正しい対照10例への不要な注意表示は1件から0件に減った。

**照合AIの実測**　同じ架空20例を[実際のモデルで検査](docs/evaluation/judge-comparison.md)した。誤り10件はすべて該当箇所を指摘して保留し（矛盾8件、根拠不足2件）、正しい10件の誤保留は0件だった。20例は一つの架空事例をもとに作成した。未知の原稿での検出率、人が見抜いた件数、確認負担は[正式評価](docs/requirements.md#sec07)で測る。

#### 日次配信とAWSでの確認

2026年12月16日、本人限定の新着取得を始める前の状況。受講生への配信とSlack投稿は未実施。14日間の稼働率と運営の時間短縮は未測定。

| 環境 | 確かめたこと |
| --- | --- |
| 本人限定の先行運転 | 取得元はarXivの新着論文（cs.IR）に限定。 [講座AWSの3スケジュールを有効化](docs/detailed-design/11-testing.md#early)。初回の取得予定は12月16日18時18分（日本時間）。未認証のAPIアクセスは拒否。[11配信日のレポート](docs/detailed-design/09-web-admin.md#early-report)は全日が判定前。 |
| 通常配信 | [先行運転と同じAWS構成](infra/operations/README.md)で、用途と保存先を分ける。通常配信は停止中。承認から翌朝の掲載までは[模擬AWSで検証](docs/detailed-design/11-testing.md#operations-test)。 |
| 開発用の実論文 | [過去の10件](docs/detailed-design/11-testing.md#paper-results)を選定し、関連あり8件、対象外1件、HTTP 400で保留1件。上位3件すべてで原稿を生成。照合で1件を数値の不一致により保留し、通過した2件に設問を作成した。 |
| 端末内の模擬運転 | 収集・選定・照合・承認・掲載、[HTTP照合と障害復旧](docs/detailed-design/11-testing.md#daily-test)、検索・採点・取り下げを確認。7日後の推薦は架空プロフィールで検証。 |
| 先行観測（cs.CL） | 2026年12月14日18時枠の[初回取得](docs/detailed-design/10-infrastructure.md#deployment)は18時45分に完了。arXiv cs.CL のメタデータ149件、要旨保存0件。観測データはAIに送信せず、原稿生成や掲載にも使わない。 |
| 監視と評価候補 | 講座AWSの[独立監視](infra/observation-watch/README.md)で初回の完了を確認。先行観測の判定はCloudWatch Logsに残し、運営が日次報告と照合する。[12月28日以降の先行観測から評価候補収集への切り替え](infra/candidate/README.md)に向け、専用環境を停止状態で配置。Scheduler と Lambda の両方で `DISABLED` を確認。 |
| AWSの本人用日次デモ | [Cognitoで本人1名に限定](infra/journal/README.md)。固定の架空RSSと模擬応答から2日分4件を掲載。実記事・運営画面・試読・Slackは接続しない。 |

[M-1〜M-9の実装と残る確認](docs/evaluation/requirements-audit.md)を[受入試験の記録](docs/detailed-design/11-testing.md#must-check)と照合した。本人用デモの[定時運転の記録](infra/journal/README.md#timing)と、開発用の[人手採点](docs/detailed-design/08-trial-evaluation.md#dev-grade)は別々に集計する。提出前は変更をステージして `make verify-submission` を実行し、既知の秘密情報の形式とREADMEの項目を点検する。

<details>
<summary>運営画面、AWSで利用できるAPI、日次配信の試験</summary>

**本人限定の運営画面**　記事一覧の下部から「運営画面へ」を開く。「原稿」で主張と出典を照合し、必要なら修正する。同じタブの[除外点検](docs/detailed-design/09-web-admin.md#exclusion-check)で、AIが対象外とした論文を配信日ごとに最大1件確認する。結果は掲載に影響しない。

「運転実績」から先行運転11日分の日別CSVと要約Markdownを保存できる。直近7配信日の件数・推論費用・確認時間は「運転実績」で、「AI評価」で[照合AIと人の判定、修正前後の比較](docs/detailed-design/08-trial-evaluation.md#operator-quality)を確認できる。

**受講生向けWeb**　[OpenAPI](contracts/openapi.yaml)から[TypeScript型](web/src/generated/api.d.ts)を生成する。定義した7操作のうち、[AWSのPython API](src/pjt03/operations/api.py)は記事一覧・詳細・回答と試読2操作の計5操作に対応する。12月の先行運転では本人だけが一覧・詳細・回答の3操作を使える。試読2操作は無効。[復習推薦とイベント登録](docs/detailed-design/09-web-admin.md#api-contract)はAWSに未接続。通常配信の詳細閲覧数には再取得も含む。

[Next.jsの画面](web/src/reader.tsx)では掲載済みの記事を表示する。開発用の2原稿は[本人専用のプレビュー](docs/detailed-design/09-web-admin.md#owner-papers)で12月27日まで確認でき、日次の掲載件数に含めない。

**日次配信の検証**　[開発用実論文2件の掲載・採点と費用](docs/detailed-design/11-testing.md#pilot-replay)、[講座AWSの障害復旧](docs/detailed-design/11-testing.md#drill-results)を検証した。実論文は手元の一時DBで承認操作を再現し、AWSの復旧試験には架空記事を使った。

</details>

[要件別の実装状況](docs/detailed-design/README.md#alignment) · [受入試験の手順](docs/detailed-design/11-testing.md) · [開発日程](docs/requirements.md#sec10)

<a name="demo"></a>

### デモを試す

Python 3.14、[uv](https://docs.astral.sh/uv/)、make を用意し、リポジトリ直下で実行する。初回は依存パッケージを取得する。仮想環境の既定の保存先は `~/.cache/pjt03/venv`。この静的デモと下のPython版にはAWSの認証情報、APIキー、Docker、Node.jsは不要。

```sh
make preview
```

静的デモでは、生成された `preview/index.html` をブラウザで開く。架空の記事・プロフィールと固定したモデル応答を使い、再読み込みで回答が消える。例題の正解を含むため、試読実験には使わない。

1. **今日の記事**で検索の正答率について判断と理由を選び、解説を読む。
2. **7日後の復習**で時計を「直前」から「7日後」に進める。今度は分類モデルの応答時間を比べる。初回に両方正解した場合は追加練習として表示される。
3. **選定の記録**で「確認を開始」→「主張ごとの照合を見る」を開く。事実の出典と考察の前提を確認し、承認や修正依頼を試す。

`preview/sources.html` では架空のRSSを追加できる。接続と保存は模擬操作。AWSでの[本人限定プレビュー](infra/preview/README.md)は旧静的デモ用。[架空記事の日次デモ](infra/journal/README.md)と[新着の先行運転](infra/operations/README.md#early)はそれぞれ別の環境で動く。

<details>
<summary>日次Webで必須要件の検索・配信を試す（手元のPython版）</summary>

```sh
make daily-demo
make daily-web
```

1. 1行目で架空の2日分を処理し、掲載が各日3件・1件で、再実行しても重複しないことを確認する。
2. 2行目で一時パスワード（ASCII英数字16文字以上）を入力する。[記事一覧](http://127.0.0.1:8765/)で「正答率」、第4回、2026年12月2日に絞り、判断と理由を選ぶ。サーバーが採点してから正解を返す。架空の出典リンクには接続できない。
3. [運営画面](http://127.0.0.1:8765/admin) に `admin` と一時パスワードで入り、記事を取り下げる。古い画面からも回答できなくなる。Ctrl+Cで終了するとデモの記録は消える。

Google Chromeがあれば `make verify-daily-web` で上記の検索・採点と取り下げを自動確認できる。初回はPlaywrightを取得する。一時サーバーを自動で起動・停止するので、手動の起動やパスワードの入力は不要。

</details>

<a name="local-reader"></a>

<details>
<summary>Next.jsで日次配信を試す（架空記事のみで実行可）</summary>

[Node.jsの指定版](web/.nvmrc)を用意する。静的ビルドと契約試験は公開リポジトリだけで実行できる。

```sh
npm --prefix web ci --ignore-scripts
make check-web
```

**承認済みの記事を読む**　ビルド後に以下を実行する。1行目でChromeの操作を自動確認できる。2行目は自分で操作する場合に使う。

```sh
make verify-daily-reader
make daily-reader
```

一時パスワード（英数字16文字以上）を入力し、[Next.jsの日次画面](http://127.0.0.1:8767/)を開く。[運営画面](http://127.0.0.1:8765/admin)で架空記事を取り下げ、一覧に戻って変化を確認する。終了は Ctrl+C。

**未承認原稿を確認する**　次はリポジトリ外で保管する、開発用の10件の入力と同じ実行の完了報告を指定する。保存済みの原稿を再検査し、新しい取得や推論は行わない。

```sh
make reader PAPERS=/path/to/input.json REPORT=/path/to/completed-report.json
```

同じ端末で [AIE Journal](http://127.0.0.1:8766/) を開く。終了は Ctrl+C。別のターミナルで `make verify-reader` を実行すると、起動中の画面をChromeで検証できる。操作IDの有効期間は15分。「あとで読む」はタブを再読み込みすると消える。

同じ入力で `make verify-daily-papers PAPERS=/path/to/input.json REPORT=/path/to/completed-report.json` を実行すると、[一時DBでの承認・掲載・採点](docs/detailed-design/11-testing.md#daily-test)も検証できる。モデルを再度呼び出すことはない。

原稿は未承認。端末内の他のプロセスを信頼できる環境で使う。認証を付けていないため、ポート転送や外部公開は行わない。[試験範囲と制約](docs/detailed-design/11-testing.md#web-test)を参照。

</details>

<a name="local-test"></a>

<details>
<summary>自動試験と評価の再現手順</summary>

| コマンド | 確認する内容 |
| --- | --- |
| `make check` | 静的検査、通常試験（`make test`）、収集デモ（`make demo`）。[架空の4項目](docs/detailed-design/04-collection.md#example)から初回2件、再実行時0件を追加する。 |
| `make check-contract` | [契約試験](docs/detailed-design/11-testing.md#web-test)、型の再生成差分、回答前と採点後の型の区別。事前に [Node.jsの指定版](web/.nvmrc) で `npm --prefix web ci --ignore-scripts` を実行する。定義を変更したときは `npm --prefix web run generate` で型を更新する。 |
| `make daily-test` | 収集・掲載・費用管理を含む[日次処理の結合試験](docs/detailed-design/11-testing.md#daily-test)。 |
| `make model-probe` | 3社のモデルAPIへの接続を固定応答で再現する。 |
| `make verify-preview verify-sources verify-login` | Chromeで画面と模擬認証を検査する。初回はPlaywrightを取得する。 |

[GitHub ActionsのCI](.github/workflows/ci.yml) は `main` へのpush・プルリクエストと手動実行で起動する。Python側は全履歴を使い、`make check-local` と `make verify-submission` を実行する。Web側はロックファイルから依存を導入し、OpenAPIから生成した型の差分、TypeScript、運営画面を含む静的ビルドを検査する。AWSへの配置、実モデルの呼び出し、Chromeでの操作試験はCIの対象外とする。

DynamoDB Localを含めて試す場合はDockerを用意し、8000番ポートを空ける。[試験スクリプト](scripts/test_local.sh)が一時DBを起動・停止する。静的検査と収集デモも含める場合は `make check-local` を使う。

```sh
docker pull amazon/dynamodb-local@sha256:6ada631ec7aa5fc83446855eb17233e3dad184fec47477e8140c6c569cfe0c86
make test-local
```

架空20例を使った照合試験の現行版は `UV_PROJECT_ENVIRONMENT="$HOME/.cache/pjt03/venv" PYTHONPATH=src uv run --locked python scripts/compare_judge.py` で再現できる。AIは呼び出さない。旧版は [eb500fe](https://github.com/fu-rkawakami/lecture-ai-engineering-2026-pjt03/commit/eb500fe) で同じコマンドを実行する。実論文を加工した試験と実測結果の再集計には非公開の記録が必要になる。

[評価用データの抽出と採点](docs/detailed-design/08-trial-evaluation.md)は次のコマンドで再現できる。出力の `mode` が `synthetic` なら架空データの集計結果。

```sh
UV_PROJECT_ENVIRONMENT="$HOME/.cache/pjt03/venv" PYTHONPATH=src uv run --locked python -m pjt03.evaluation demo
```

</details>

<a name="schedule"></a>

### 定期実行の設定

AWSでの運営はブラウザで行う。開発端末を停止した状態での収集から掲載・監視までの実測はこれから行う。以下の運転では外部通信や費用が発生し得る。時刻は日本時間。

- **12月の先行運転（cs.IR）**　[情報検索分野の新着](docs/requirements.md#early)を本人だけで確認する。16〜26日の夕方に取得し、翌朝6時45分までに承認した記事を17〜27日朝7時に最大3件掲載する。28日0時に終了する。[運転と停止](infra/operations/README.md#early)を参照。
- **通常配信**　[専用AWSの準備と停止](infra/operations/README.md)に従う。初期状態は停止。先行運転中は通常配信の初期化を行わない。運営者がブラウザで根拠と原稿を照合し、翌朝6時45分までに承認する。未承認の版は掲載しない。
- **講座AWSの先行観測（cs.CL）**　[Terraformの設定手順](infra/terraform/README.md)に沿って `enable_schedule=false`、`fetch_enabled=false` で配置し、権限と動作を確認後に両方を有効化する。2026年12月14〜27日は15分ごとに起動し、毎日18時の未完了分だけを取得する。同じ取得元を手元で並行稼働させない。

<details>
<summary>端末内での代替運転・情報源設定</summary>

- **端末内での再現試験・代替運転**　[Next.jsをビルド](#local-reader)してから、[日次運転の手順](docs/detailed-design/10-infrastructure.md#daily-local)に沿って専用のDynamoDB Localとリポジトリ外の許可・除外記録を用意する。手順にある `init daily` コマンドで初期化し、同じ許可ファイルを指定して `schedule daily` と `serve daily` を別々のターミナルで起動する。18時に選定を始め、翌朝6時45分までに承認した記事を7時に最大3件掲載する。ブラウザを閉じても両プロセスは起動したままにする。`status daily` でWebの表示確認と7時15分の再確認を点検する。終了は各端末でCtrl+C。
- **端末内の情報源設定**　日次Webを終了してから `make sources` で[管理画面](http://127.0.0.1:8765/)を開く。`config/sources.local.json` はGit管理外だが同期され得るため、秘密情報は入れない。「接続テスト」は外部へ1回アクセスする。設定はAWSに自動反映されない。[代替観測の条件](docs/detailed-design/10-infrastructure.md#observation)を満たした場合は `make observe-once` で手元の取得枠を1回処理できる。

</details>

<a name="licenses"></a>

### 情報源・ライセンスと利用条件

自作のソースコードは [Apache License 2.0](LICENSE) で公開する。実際の論文・教材、試読用の問題と正解、非公開の観測・評価記録、APIキー、依存パッケージを含むLambda用ZIPは配布しない。

観測・評価候補・通常配信用の [arXiv cs.CL](https://rss.arxiv.org/rss/cs.CL) と先行運転用の [cs.IR](https://rss.arxiv.org/rss/cs.IR) を分けて新着論文の情報を取得する。[arXivのAPI利用条件と脚注1](https://info.arxiv.org/help/api/tou.html)に基づき、要旨を含む記述メタデータをCC0 1.0の対象として扱う。本文・PDFの権利は個別に扱い、記事には出典と要旨ページへのリンクを添える。取得・保存・モデル入力・再配信の可否は個別に確認する。[取得元別の方針](docs/requirements.md#n01)を参照。

<details>
<summary>外部ライブラリ・APIのライセンスと利用条件</summary>

| 区分 | 利用するものと確認先 |
| --- | --- |
| Python実行時の直接依存 | [Boto3](https://github.com/boto/boto3) は Apache-2.0、[defusedxml](https://github.com/tiran/defusedxml) は Python Software Foundation License v2。 |
| APIの入出力検査 | jsonschema・referencing・PyYAML と関連する attrs・jsonschema-specifications・rpds-py は MIT。Pythonの[ロックファイル](uv.lock)に版を記録。 |
| Webの実装 | Next.js・React・Radix UI・Tailwind CSS・PostCSS・clsx・tailwind-merge は MIT、class-variance-authority は Apache-2.0、lucide-react は ISC。 |
| 題字の書体 | [Newsreader](https://github.com/productiontype/Newsreader)（@fontsource-variable/newsreader 5.3.1 の Latin・標準可変フォント）を同一サイトから配信。[SIL Open Font License 1.1 と著作権表示](web/public/newsreader-OFL.txt)を同梱。 |
| Webの型生成・検査 | openapi-typescript は MIT、TypeScript は Apache-2.0。[npmのロックファイル](web/package-lock.json)に開発用依存の版とライセンスを記録。 |
| AWS SDKの間接依存 | botocore・s3transfer は Apache-2.0、jmespath・six・urllib3 は MIT。[python-dateutil](https://github.com/dateutil/dateutil) は同梱のBSD条項と、対象の寄与分に適用されるApache-2.0の記載を参照。 |
| 開発・試験 | [Moto](https://github.com/getmoto/moto) は Apache-2.0、[pytest](https://github.com/pytest-dev/pytest) と [Ruff](https://github.com/astral-sh/ruff) は MIT。ブラウザ試験の [Playwright](https://github.com/microsoft/playwright-python)、[DynamoDB Local](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/DynamoDBLocal.html)、環境構築用の [Terraform](https://github.com/hashicorp/terraform) と [AWS Provider](https://github.com/hashicorp/terraform-provider-aws) は別途取得し、使用版の条件を確認する。 |
| 外部API・クラウド | 生成・照合等には [OpenAI](https://openai.com/policies/)、[Gemini API](https://ai.google.dev/gemini-api/terms)、[Amazon Bedrockを含むAWS](https://aws.amazon.com/service-terms/) を利用する経路がある。契約、入力データの送信許可、保存条件、費用上限を実行前に確認する。講座のAWS環境は利用できる権限と期間の範囲で使う。 |

Pythonの依存関係は [pyproject.toml](pyproject.toml) と [uv.lock](uv.lock) を参照。上記のPythonライブラリのライセンス表記は開発環境の配布メタデータと同梱LICENSEに基づく。別環境やパッケージを同梱する配布物では、実際に含む全依存の版・著作権表示・ライセンス文・NOTICEの有無を確認する。

</details>

<a name="versioning"></a>

## 設計書と版管理

2026年12月15日に全件レビューを経た設計書3種を、開発の基準 **v1.0.0** とした。アプリの版は [pyproject.toml](pyproject.toml) で別に管理する。

| 文書 | ここで管理する内容 | 初回の開発基準を示すGitタグ |
| --- | --- | --- |
| [要件定義書](docs/requirements.md) | 目的、要件、評価指標、受入条件 | `docs/requirements/v1.0.0` |
| [基本設計書](docs/basic-design.md) | 構成、処理の流れ、設計判断の理由 | `docs/basic-design/v1.0.0` |
| [詳細設計書](docs/detailed-design/README.md) | 入出力、保存形式、判定条件、試験手順 | `docs/detailed-design/v1.0.0` |

- **版の単位**　3文書は独立して管理し、変更した文書の冒頭に版と更新日を記す。詳細設計書は全章で1つの版を使い、索引だけに記す。
- **番号の決め方**　`vMAJOR.MINOR.PATCH` の順。`v1.0.0` を例にすると、誤字修正や意味を変えない補足は `v1.0.1`、既存の要件と両立する機能追加は `v1.1.0`、従来の設計や受入条件と両立しない変更は `v2.0.0`。複数に当てはまる場合は最も大きい区分を上げ、下位の番号を0に戻す。
- **変更履歴**　Gitに一本化する。コミットに変更理由と関連する要件・試験IDを残し、`git log --oneline -- docs/` で確認する。設計書には現行の仕様と判断理由を記す。レビュー後に開発基準を確定するときは、表の形式で文書別にタグを付ける。
