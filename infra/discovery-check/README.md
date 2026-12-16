# 4経路の配信準備を確認する停止構成

[通常配信の配置条件](../../docs/detailed-design/10-infrastructure.md#discovery)のうち、昼夜の関数と権限を分けられることを確認する。講座AWSの米国東部（バージニア北部）で、通常配信・本人用先行運転とは別の状態ファイルを使用する。

| 関数名 | ハンドラー | 確認対象 |
| --- | --- | --- |
| `pjt03-course-discovery-check-night` | `bootstrap.job` | 夜の編集側。実際の編集・検索は停止 |
| `pjt03-course-discovery-check-morning` | `bootstrap.morning` | 朝の掲載側。実際の掲載・監視は停止 |

各関数に専用の実行ロール、インラインポリシー、保持1日のロググループを作る。構成全体で8リソース。関数は同じPython 3.14用のZIPを使い、既定の予約済み同時実行数はどちらも0。Scheduler、HTTP経路、イベントソース、シークレット、データ表を作らない。

- 環境変数は `CHECK_ONLY=true`、`LIVE_ENABLED=false`、`PURPOSE=daily`、`TABLE=pjt03-course-discovery-check` のみ。表名は未使用の識別子。ZIPには両ハンドラーで外部通信前に処理を打ち切る検査を含める。
- 各ロールで許可する操作は自分のロググループへの `logs:CreateLogStream` と `logs:PutLogEvents` の2種類に限る。`Deny` と `NotAction` でそれ以外の操作を明示的に拒否する。Secrets Managerの鍵取得、DynamoDBへの読み書き、別のLambdaの起動も対象に含む。
- `reserve_zero=false` は講座アカウントで予約済み同時実行数を設定できない場合の代替。設定値は `-1` となり、手動呼び出し自体は可能になる。両ハンドラーの停止検査とIAMの拒否設定を確認し、起動元を接続しない。IAMによる拒否は一般のHTTPS通信までは止めない。

## 検査手順

[模擬試験](guard.tftest.hcl)は架空のアカウントと模擬プロバイダーを使う。リポジトリ直下で実行し、プロバイダー用ディレクトリは同期・Git管理の対象外に置く。

```sh
export TF_DATA_DIR="${WORK:?}/discovery-check-test"
terraform -chdir=infra/discovery-check init -backend=false -lockfile=readonly
terraform -chdir=infra/discovery-check fmt -check
terraform -chdir=infra/discovery-check validate
terraform -chdir=infra/discovery-check test
```

実環境の確認では `TF_VAR_account_id` に照合済みの講座アカウントID、`TF_VAR_bundle_path` に確認済みZIPの絶対パスを使う。専用の `TF_DATA_DIR` に切り替え、ローカルバックエンドの `path` はこの構成専用の非公開ファイルに固定する。

1. 計画の対象を両関数・各ロール・各ポリシー・各ロググループに絞り、既存環境の変更がないことを確認する。
2. 配置後に関数のハンドラー、ZIPのハッシュ、ロール、同時実行数、環境変数、ログ保持期間を読み戻す。鍵や実記事は使用せず、IAMの権限シミュレーションで鍵取得・表へのアクセス・関数起動の拒否を確認する。
3. この結果と、[運用環境](../operations/README.md)で行う個々の起動先・検索費用・掲載の実測は分けて記録する。停止構成には自動削除の設定がない。撤去時もこの構成専用の状態ファイルと対象8リソースを照合する。
