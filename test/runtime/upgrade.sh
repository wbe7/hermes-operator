#!/bin/sh
# Exercise an actual SQLite upgrade without networking or a second polling bot.
set -eu
cd "$(dirname "$0")/../.."
home=$(docker volume create)
trap 'docker volume rm "$home" >/dev/null' EXIT
old=nousresearch/hermes-agent@sha256:99641e57ec762c59e54cb44aa6746b7fc68c18b3c5ddb088af54234c613d9294
new=${HERMES_RUNTIME_IMAGE:-wbe7/hermes:v1.0.3}
run_image() {
  image=$1
  shift
  docker run --rm --pull=never --network none --read-only --tmpfs /tmp \
    --user 10000:10000 --cap-drop ALL --security-opt no-new-privileges \
    -e HOME=/opt/data -e HERMES_HOME=/opt/data -v "$home:/opt/data" \
    -v "$PWD/internal/workload/v103/assets:/operator/runtime:ro" \
    --entrypoint /opt/hermes/.venv/bin/python "$image" -I "$@"
}
docker run --rm --network none --pull=never --entrypoint chown -v "$home:/opt/data" --user 0:0 "$old" 10000:10000 /opt/data
run_image "$old" -c '
from gateway.config import GatewayConfig, Platform
from gateway.session import SessionSource, SessionStore
from pathlib import Path
import json
p = Path("/opt/data")
store = SessionStore(p/"sessions", GatewayConfig())
entry = store.get_or_create_session(SessionSource(platform=Platform.TELEGRAM, chat_id="123", user_id="123"))
store.append_to_transcript(entry.session_id, {"role":"user","content":"preserve history"})
store.close_all_db_handles()
(p/"check-sid").write_text(entry.session_id)
for name in ("SOUL.md", "memories/MEMORY.md", "workspace/sample.txt"):
    path = p/name
    path.parent.mkdir(exist_ok=True)
    path.write_text("synthetic data")
model = dict(default="synthetic",provider="custom",base_url="http://127.0.0.1:10240/v1",api_key="no-key-required")
bundle = dict(schema=1, release="v1.0.3", channels=dict(telegram=False, web=False),
              config=dict(model=model), env={}, ownedEnv=[], ownedPaths=[["model", k] for k in model])
(p/"input.json").write_text(json.dumps(bundle))
'
run_image "$new" /operator/runtime/bootstrap.py --bundle /opt/data/input.json --restore-only
run_image "$new" -c '
from gateway.config import GatewayConfig, Platform
from gateway.session import SessionSource, SessionStore
from pathlib import Path
import sqlite3
p = Path("/opt/data")
store = SessionStore(p/"sessions", GatewayConfig())
entry = store.get_or_create_session(SessionSource(platform=Platform.TELEGRAM, chat_id="123", user_id="123"))
assert entry.session_id == (p/"check-sid").read_text()
assert "preserve history" in str(store.load_transcript(entry.session_id))
store.close_all_db_handles()
for name in ("SOUL.md", "memories/MEMORY.md", "workspace/sample.txt"):
    assert (p/name).read_text() == "synthetic data", name
assert sqlite3.connect(p/"state.db").execute("pragma integrity_check").fetchall() == [("ok",)]
print("Session, transcript, personality, memory, workspace and SQLite integrity passed")
'
