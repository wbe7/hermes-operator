"""Read declared channels from the immutable bundle; emit no runtime data."""
from pathlib import Path
import json
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from health import healthy
from supervisor import channels, dashboard_healthy
if __name__ == '__main__':
    if len(sys.argv) != 2 or sys.argv[1] not in ('live', 'ready'):
        raise SystemExit(2)
    try:
        declared=channels(json.loads(Path('/operator/config/input.json').read_text()))
        home=Path('/opt/data')
        ok = healthy(home, readiness=sys.argv[1] == 'ready', telegram_enabled=declared['telegram'])
        if ok and declared['web']:
            ok = dashboard_healthy()
    except Exception:
        ok = False
    raise SystemExit(0 if ok else 1)
