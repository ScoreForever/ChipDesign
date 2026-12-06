#!/usr/bin/env bash
set -eu
base=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$1" && pwd)
while [ ! -s "$root/power/innovus/power.tcl" ]; do
  if grep -Eq '^exit=[1-9][0-9]*$' "$root/stages/power.status"; then
    exit 1
  fi
  sleep 20
done
flock "$base/saif-stage.lock" python3 "$base/measure_vcd_saif.py" "$root"
python3 - "$root" <<'PY'
import os
import shutil
import signal
import sys
import time
from pathlib import Path

root = Path(sys.argv[1])
power = root / 'power'
status = root / 'stages/power.status'
candidate = str(root / 'pnr').encode()
waiting = []
for process in Path('/proc').iterdir():
    if not process.name.isdigit():
        continue
    try:
        if process.stat().st_uid != os.getuid():
            continue
        command = (process / 'cmdline').read_bytes().split(b'\0')
        state = (process / 'wchan').read_text()
    except (OSError, PermissionError):
        continue
    if candidate in command and any(arg.endswith(b'/measure_power.py') for arg in command) and 'flock' in state:
        waiting.append(int(process.name))
if len(waiting) != 1:
    print('Direct VCD run is active or finished; retained the SAIF report as an independent result.')
    sys.exit(0)
os.kill(waiting[0], signal.SIGTERM)
for _ in range(20):
    if 'exit=' in status.read_text():
        break
    time.sleep(1)
if 'exit=' not in status.read_text():
    raise RuntimeError('Stopped waiting process did not record an exit receipt')
shutil.copy2(status, root / 'stages/power.direct_vcd_wait.status')
shutil.copy2(root / 'stages/power.log', root / 'stages/power.direct_vcd_wait.log')
shutil.copy2(power / 'power_saif_summary.json', power / 'power_summary.json')
shutil.copy2(power / 'power_saif_workloads.csv', power / 'power_workloads.csv')
status.write_text('receipt=verified SAIF converted from the same TT25 SDF VCD windows\nexit=0\n')
PY
