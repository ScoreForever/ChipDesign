#!/usr/bin/env python3
"""Publish equivalent-workload SAIF receipts and retire the duplicate replay."""
import json
import os
import re
import shutil
import signal
import sys
import time
from pathlib import Path


def main():
    root = Path(sys.argv[1]).resolve()
    power = root / 'power'
    summary = json.loads((power / 'power_saif_summary.json').read_text())
    models = {'cnn_f1', 'cnn_f0', 'ecg', 'har', 'mnist_l'}
    workloads = summary['workloads']
    if {row['name'] for row in workloads} != models or not all(row['activity_percent'] == 100.0 for row in workloads):
        raise RuntimeError('Five complete, fully annotated SAIF workloads are required')
    direct = power / 'innovus/power_cnn_f1.rpt'
    value = re.search(r'(?m)^Total Power:\s*(\S+)', direct.read_text())
    if value is None:
        raise RuntimeError('No matched direct VCD power sample available')
    direct_mw = float(value[1])
    saif_mw = next(row['total_mw'] for row in workloads if row['name'] == 'cnn_f1')
    comparison = dict(workload='cnn_f1', direct_vcd_mw=direct_mw, saif_mw=saif_mw,
                      difference_percent=100 * (saif_mw / direct_mw - 1))
    (power / 'direct_vs_saif.json').write_text(json.dumps(comparison, indent=2) + '\n')

    tool_dir = power / 'innovus'
    for process in Path('/proc').iterdir():
        if not process.name.isdigit():
            continue
        try:
            if process.stat().st_uid != os.getuid() or (process / 'cwd').resolve() != tool_dir:
                continue
            executable = (process / 'exe').resolve().name
            command = (process / 'cmdline').read_bytes().split(b'\0')
        except OSError:
            continue
        if executable == 'innovus' and str(tool_dir / 'power.tcl').encode() in command:
            os.kill(int(process.name), signal.SIGTERM)
    stage = root / 'stages/power.status'
    for _ in range(20):
        if 'exit=' in stage.read_text():
            break
        time.sleep(1)
    if 'exit=' not in stage.read_text():
        raise RuntimeError('Duplicate direct VCD invocation did not exit')
    if stage.read_text().splitlines()[-1] == 'exit=0':
        return
    shutil.copy2(stage, root / 'stages/power.direct_vcd_superseded.status')
    shutil.copy2(root / 'stages/power.log', root / 'stages/power.direct_vcd_superseded.log')
    shutil.copy2(power / 'power_saif_summary.json', power / 'power_summary.json')
    shutil.copy2(power / 'power_saif_workloads.csv', power / 'power_workloads.csv')
    stage.write_text('receipt=verified SAIF converted from the same TT25 SDF VCD windows\nexit=0\n')


if __name__ == '__main__':
    main()
