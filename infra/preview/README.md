# PJT03 本人用プレビュー

このTerraform構成は開発者本人のための架空デモを扱う。講座の演習、定時収集、編集用Lambdaの状態や認証情報は使わない。ブラウザからAWSマネジメントコンソールに入る必要はない。

- 公開するファイルはログインの案内、CSS、JavaScriptの3つ。非公開S3からCloudFront経由で配信する。
- [Cognitoで自己登録を無効化](https://docs.aws.amazon.com/ja_jp/cognito/latest/developerguide/user-pool-settings-admin-create-user-policy.html)し、本人1名を招待する。初回の仮パスワードはメールで受け取る。
- [API GatewayのJWT認証](https://docs.aws.amazon.com/ja_jp/apigateway/latest/developerguide/http-api-jwt-authorizer.html)と専用Lambdaで本人を確認し、許可した画面だけを返す。アカウントを追加しただけではデモ本体を取得できない。
- 設問の正解と模擬承認を含む。試読用の問題や実記事は入れない。実際の管理画面を開く経路、配信、収集、モデル呼び出しはない。

## 手元で確認する

リポジトリ直下で実行する。Python 3.14、uv、Chrome、Terraform（1.11以上、2.0未満）とAWSプロバイダーが必要。初回の依存パッケージの取得以外はテスト用データで完結する。テスト用のTerraform作業領域と実際の配置用の状態を分ける。

```sh
make verify-login
make test
export TF_DATA_DIR="$(mktemp -d)/terraform"
terraform -chdir=infra/preview init -backend=false -lockfile=readonly
terraform -chdir=infra/preview validate
terraform -chdir=infra/preview test
unset TF_DATA_DIR
```

`make preview-zip` で毎回、架空の固定入力から生成し直す。配信用の `preview/owner.zip` には `owner_preview.py`、`index.html`、`sources.html` だけを入れる。既存のHTMLや作業用設定は取り込まない。配信画面のスクリプトとログイン画面のCSPは同じリビジョンから作る。

## 講座AWSに設置するとき

対象は米国東部（バージニア北部）。実際の適用でリソースの料金が発生し得る。初回に指定アドレスへ招待メールが届く。運営の許可範囲、宛先、適用先のアカウント、削除予定を確認する。個人のメールアドレスと識別子が状態・計画に残るため、作業場所は同期対象外にして所有者だけにアクセスを許す。変数やURLをリポジトリに記録しない。

講座用のSSOにログインし、対象プロファイルを `AWS_PROFILE` に指定する。以下はmacOSの例。変数の入力には本人だけが確認できる端末を使う。

```sh
umask 077
folder="$HOME/Library/Application Support/pjt03/owner-preview"
mkdir -p "$folder"
export TF_DATA_DIR="$folder/.terraform"
make preview-zip
terraform -chdir=infra/preview init -lockfile=readonly -backend-config="path=$folder/state.tfstate"
terraform -chdir=infra/preview plan -out="$folder/owner.tfplan"
```

`account_id` はSSOで確認した講座のアカウントID、`owner_email` は本人の確認済みメール1件。初回は追加だけで、既存の観測用リソースや編集用権限に変更がないことを確認する。宛先・アカウントが誤っていたら適用しない。

```sh
terraform -chdir=infra/preview apply "$folder/owner.tfplan"
terraform -chdir=infra/preview output -raw preview_url
```

1. CloudFrontのURLからログイン画面を開く。未認証では架空記事が返らず、S3の直読と認証なしのAPIが拒否されることを確認する。
2. 受信した仮パスワードで初回ログインし、新しいパスワードを設定する。デモの表示、情報源との往復、ログアウトを確かめる。パスワード、認可コード、トークンを記録しない。
3. 別の端末でも本人が試す。実測と模擬確認は[試験項目](../../docs/detailed-design/11-testing.md#owner-test)に従って分ける。管理者向けの実データや通常の試読課題を含めない。

## 停止と片付け

一時停止するには同じ状態で `owner_enabled=false` を指定して計画・適用する。再開までこの指定を維持する。Cognitoの利用者とLambdaの許可をともに停止し、変更反映後に再取得を拒否する。既に閲覧者に届いた内容は消去できない。

利用終了時は同じ状態を使い、`terraform -chdir=infra/preview plan -destroy` でこの構成だけが削除対象であることを確認する。状態ファイル・計画・ログ・URLは公開リポジトリに含めない。
