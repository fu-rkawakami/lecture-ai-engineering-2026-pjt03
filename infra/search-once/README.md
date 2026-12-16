# 話題のニュース検索の単発検証

2026年12月17日（日本時間）の手動検証用。米国東部（バージニア北部）に `pjt03-course-search-once` 専用の Lambda、実行ロール、ロールポリシー、DynamoDB テーブル、保持1日のロググループを作る。定期起動、外部からの呼び出し許可、既存の観測・配信環境へのアクセスは設定しない。Terraform は検索を起動しない。

## 入力

| 変数 | 値 |
| --- | --- |
| `account_id` | 本人の講座アカウントの12桁のID |
| `bundle_path` | `bootstrap.search_once` を含む検証済みZIPの絶対パス |
| `search_secret_arn` | 同一アカウント・リージョンの専用シークレット `pjt03-course-editorial/search-api-key` の完全なARN。鍵の値は入力しない |
| `expires_at` | UTCの秒単位の終了時刻（`YYYY-MM-DDTHH:MM:SSZ`）。日本時間の12月17日0時より後、同日13時まで |

## 実行時の確認

1. リポジトリ直下で `python scripts/build_search_once.py --deps <依存先> --output <ZIPの絶対パス>` を実行する。AWS への配置は下記の計画確認後に行う。
2. ほかの有料試験を止め、先行運転の台帳に含まれない当日の利用・予約額の合計を百万分の1米ドル単位で確認する。日本時間12時58分より前かつ権限の有効期間内に `PYTHONPATH=src python scripts/run_search_once.py --other-micro-usd <合計>` を1度だけ実行する。実行者が先行運転の夜の完了と当日の利用・予約を読み取る。日額3米ドルから両方を引き、24,132マイクロ米ドルを確保できない場合は止める。
3. `~/.local/state/pjt03/search-once/` の `.attempt` と `.result.json` を非公開で保持し、消費額または未確定の予約額を以降の当日予算から差し引く。応答が失われても実行記録を削除してやり直さない。

- 状態ファイル・計画・変数・ZIPをリポジトリ外の専用領域に置く。既存環境の状態ファイルは共用しない。計画で新規5リソースだけを確認する。
- 手動の同期呼び出しは1回限りとする。関数側で検索前に日時と残り時間を確認し、固定キーの条件付き書き込みで実行権を確保する。成否不明でも再送しない。ログには鍵や検索本文を出さない。
- シークレットは関数から `VersionStage=AWSCURRENT` を明示して読み取る。台帳への操作は `pk=ONCE` に対する GetItem と PutItem に限る。どちらの権限も終了時刻に失効する。
- TTL 属性 `expires_at` は Unix 秒で設定する。TTL による削除には時間差がある。実行記録が有効期間内に消えないことを確認し、検証後はこのスタックだけを削除する。専用シークレットは別管理。

## 模擬試験

専用の作業ディレクトリで `terraform init -backend=false`、`terraform fmt -check`、`terraform validate`、`terraform test` を行う。試験はモックプロバイダーを使用し、実際の検索や AWS への配置を行わない。
