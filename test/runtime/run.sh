#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
image=${HERMES_RUNTIME_IMAGE:-nousresearch/hermes-agent@sha256:a573bcc2879965f535d2f4be4dae7165df041f162872afde5ad5d87064682761}
docker run --rm --pull=never --network=none --user 10000:10000 --read-only --cap-drop=ALL --security-opt=no-new-privileges --tmpfs /tmp:rw,nosuid,nodev --entrypoint /opt/hermes/.venv/bin/python -v "$root/runtime:/runtime:ro" -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/runtime:/opt/hermes -e HERMES_HOME=/tmp/hermes-test -e HOME=/tmp/hermes-test "$image" -m unittest discover -s /runtime/tests -v
