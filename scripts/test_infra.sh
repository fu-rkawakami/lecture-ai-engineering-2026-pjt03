#!/bin/sh
# Only run mock_provider suites. Never use deployment data directories or state.
set -eu
export CHECKPOINT_DISABLE=1 TF_IN_AUTOMATION=1
unset TF_CLI_ARGS TF_CLI_ARGS_init TF_CLI_ARGS_test TF_WORKSPACE
root=$(mktemp -d "${TMPDIR:-/tmp}/pjt03-infra.XXXXXXXX")
trap 'rm -rf "$root"' EXIT
export TF_PLUGIN_CACHE_DIR="$root/cache"
mkdir "$TF_PLUGIN_CACHE_DIR"
for module in candidate discovery-check operations preview search-once; do
    export TF_DATA_DIR="$root/$module"
    echo "Testing infra/$module"
    terraform -chdir="infra/$module" init -backend=false -lockfile=readonly -input=false
    terraform -chdir="infra/$module" test
done
