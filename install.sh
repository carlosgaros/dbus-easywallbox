#!/bin/sh
set -eu
BASE=/data/dbus-easywallbox
mkdir -p "$BASE/service/log" /data/log/dbus-easywallbox
cp "$BASE/run" "$BASE/service/run"
cp "$BASE/log-run" "$BASE/service/log/run"
chmod 755 "$BASE/service/run" "$BASE/service/log/run"
chmod 600 "$BASE/config.json"
if [ "${1:-}" != "--service-only" ]; then
    python3 - <<'PY'
from pathlib import Path
import shutil
import time
p = Path('/data/rc.local')
text = p.read_text() if p.exists() else '#!/bin/sh\n'
line = '/data/dbus-easywallbox/install.sh --service-only'
if line not in text.splitlines():
    if p.exists():
        shutil.copy2(p, '/data/rc.local.easywallbox-backup-' + time.strftime('%Y%m%d-%H%M%S'))
    lines = text.splitlines()
    index = next((i for i, existing in enumerate(lines) if existing.strip() == 'exit 0'), len(lines))
    lines[index:index] = ['', '# easyWallbox BLE EV charger', line]
    p.write_text('\n'.join(lines) + '\n')
p.chmod(0o755)
PY
fi
if [ -e /service/dbus-easywallbox ] || [ -L /service/dbus-easywallbox ]; then
    if [ "$(readlink /service/dbus-easywallbox)" != "$BASE/service" ]; then
        echo 'Existing service belongs to another installation' >&2
        exit 1
    fi
else
    ln -s "$BASE/service" /service/dbus-easywallbox
fi
echo 'easyWallbox service installed; no charging commands sent by installation.'
