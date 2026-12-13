#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
image=${HERMES_RUNTIME_IMAGE:-nousresearch/hermes-agent@sha256:a573bcc2879965f535d2f4be4dae7165df041f162872afde5ad5d87064682761}
assets="$root/internal/workload/v103/assets"
if [ "${HERMES_RUNTIME_VERSION:-v1.0.3}" = v2026.9.14 ]; then
  assets="$root/internal/workload/assets"
fi
docker run --rm --pull=never --network=none --user 10000:10000 --read-only --cap-drop=ALL --security-opt=no-new-privileges --tmpfs /tmp:rw,nosuid,nodev --entrypoint /opt/hermes/.venv/bin/python -v "$assets:/runtime:ro" -v "$root/runtime/tests:/checks:ro" -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/runtime:/opt/hermes -e HERMES_HOME=/tmp/hermes-test -e HOME=/tmp/hermes-test "$image" -m unittest discover -s /checks -v
