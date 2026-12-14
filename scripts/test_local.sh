#!/bin/sh
# Fail before pytest if the dedicated loopback port is already in use.
set -eu
image=amazon/dynamodb-local@sha256:6ada631ec7aa5fc83446855eb17233e3dad184fec47477e8140c6c569cfe0c86
container=$(docker run --pull=never --rm -d -p 127.0.0.1:8000:8000 "$image" \
  -jar DynamoDBLocal.jar -inMemory -sharedDb -disableTelemetry)
trap 'docker stop -t 1 "$container" >/dev/null' EXIT
trap 'exit 1' INT TERM
for n in $(seq 1 40); do
    if docker inspect -f '{{.State.Running}}' "$container" | grep -qx true &&
        curl --silent --output /dev/null --max-time 1 --noproxy '*' http://127.0.0.1:8000/; then
        "$@"
        exit 0
    fi
    sleep 0.5
done
exit 1
