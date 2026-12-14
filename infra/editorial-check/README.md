# 講座AWSから編集用モデルの認証を確認する

[設計と結果コード](../../docs/detailed-design/10-infrastructure.md#editorial-check) · [実測結果](../../docs/detailed-design/11-testing.md#auth-results)

この構成は手動のモデル情報取得だけを行う。通常の変更確認には `make check` を使う。講座AWSで実行するとSecrets Manager、Lambda、ログなどの利用料が発生し得る。

## 事前確認

- [観測用の構成](../terraform/README.md)とは状態ファイル、作業フォルダ、関数、ロールを分ける。リージョンは `us-east-1`。講座SSOの接続先を自分の割当と照合する。
- 対象2件はSecrets Managerで管理する。値はAPIキー1行、暗号化は同一アカウントのAWSマネージドキー。Terraformでは名前からARNを取得する。実値やバージョンを変数・状態・ZIPに入れない。
- キーを読む権限に加え、関数とロールの変更・引き渡し権限も確認する。実行ロールの制限だけでアカウント管理者から隔離することはできない。意図しない利用者に権限がある場合は起動しない。
- 以下はリポジトリ直下から実行する。`WORK` は同期対象外の専用ディレクトリの絶対パス、`AWS_PROFILE` は講座用プロファイル、`TF_VAR_account_id` は照合済みのアカウントIDを事前に設定する。同じ環境の再試験では以前の状態ファイルを使う。

## 配置

初回は空の依存先に、固定したLinux用ライブラリだけを展開する。ZIPには接続確認に必要なPythonモジュールだけを含める。

```sh
set -eu
umask 077
: "${WORK:?}" "${AWS_PROFILE:?}" "${TF_VAR_account_id:?}"
export AWS_PROFILE TF_VAR_account_id AWS_REGION=us-east-1
export TF_DATA_DIR="$WORK/.terraform" TF_VAR_zip_path="$WORK/editorial-check.zip"
export AWS_MAX_ATTEMPTS=1
test "$(aws sts get-caller-identity --query Account --output text)" = "$TF_VAR_account_id"
mkdir -p "$WORK"
uv export --locked --no-dev --no-emit-project --format requirements-txt -o "$WORK/requirements.txt"
uv pip install --target "$WORK/deps" --python-version 3.14 --python-platform x86_64-manylinux_2_28 \
  --only-binary :all: --require-hashes -r "$WORK/requirements.txt"
python3 scripts/build_editorial_check.py "$WORK/deps" "$TF_VAR_zip_path"
unset TF_VAR_read_until
terraform -chdir=infra/editorial-check init -lockfile=readonly -backend-config="path=$WORK/terraform.tfstate"
terraform -chdir=infra/editorial-check validate
terraform -chdir=infra/editorial-check plan -out="$WORK/initial.tfplan"
```

初回はロググループ、ロール、ログ用権限、関数、非同期再試行の設定だけを作る。削除や既存の観測リソースの変更がないことを確認してから適用する。

```sh
terraform -chdir=infra/editorial-check apply "$WORK/initial.tfplan"
```

## 手動の確認と終了

1. 関数のコードハッシュ・ロール・環境設定と、URLやイベントソースがないことを確認する。権限付与前に下の同期呼び出しを1社で試し、`SECRET_DENIED` を確認する。
2. `TF_VAR_read_until` に現在から30分以内のUTC期限を設定する。例としてmacOSでは `export TF_VAR_read_until="$(date -u -v+30M '+%Y-%m-%dT%H:%M:%SZ')"` を使う。上の計画・適用を `limited.tfplan` で行う。差分は専用のインラインポリシー1件に限定する。対象の完全なARNが2件あることと、関数・期限・版の条件を確認する。
3. 権限の反映後、次の同期呼び出しをモデルごとに実行する。選定は `openai`、照合は `openai-check` を指定する。Googleは `provider` に `google` を指定する。応答の `result` と `http` を確認する。通信の結果が不明なときは自動で再送しない。

```sh
aws lambda invoke --function-name pjt03-course-editorial-check \
  --invocation-type RequestResponse --log-type None --cli-binary-format raw-in-base64-out \
  --payload '{"provider":"openai"}' "$WORK/result.json"
```

4. 成否にかかわらず、直ちに `unset TF_VAR_read_until` して `closed.tfplan` で計画し、読み取り権限だけを外す差分を適用する。中断時もIAMの期限を過ぎると許可は失効する。
5. IAMの読み戻しでログ用権限だけが残ったことを確かめる。両社で `SECRET_DENIED`、最終計画で差分なしを確認する。観測の定期起動と推論用の費用台帳には触れない。
