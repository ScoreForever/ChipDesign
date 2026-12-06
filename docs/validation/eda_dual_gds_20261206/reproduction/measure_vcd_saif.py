#!/usr/bin/env python3
"""Measure the same TT25 gate activity via aggregate SAIF, retaining both hashes."""
import csv
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

MODELS = ('cnn_f1', 'cnn_f0', 'ecg', 'har', 'mnist_l')
WINDOW = re.compile(r'WEEK3_POWER_WINDOW busy_ns=(\S+) irq_ns=(\S+) dt_ns=(\S+) core_edges=(\d+) nominal_ns=(\S+)')


def convert(name, out, analysis, digest):
    workload = out / name
    log = (workload / 'simulation.log').read_text()
    window = WINDOW.search(log)
    cycles = re.search(r'WEEK3_CYCLES cycles=(\d+)', log)
    if not window or not cycles or 'PNR_OPT_JTAG_PASS' not in log:
        raise RuntimeError('Missing functional SDF/VCD receipt for ' + name)
    start, stop = (int(Decimal(window[i]) * 1000) for i in (1, 2))
    duration, edges = float(window[3]), int(window[4])
    if stop <= start or edges < int(cycles[1]) or duration <= 0:
        raise RuntimeError('Invalid inference window for ' + name)
    vcd = workload / 'activity.vcd'
    saif = analysis / (name + '.saif')
    with (analysis / (name + '_convert.log')).open('w') as receipt:
        subprocess.run(['vcd2saif', '-64', '-input', vcd, '-output', saif,
                        '-time', str(start), str(stop), '-instance', 'tb_fullchip_power/dut'],
                       stdout=receipt, stderr=subprocess.STDOUT, check=True)
    with saif.open() as source:
        header = ''.join(next(source) for _ in range(11))
    if '(TIMESCALE 1 ps)' not in header or f'(DURATION {stop - start})' not in header:
        raise RuntimeError('SAIF duration disagrees with the recorded gate simulation window')
    return dict(name=name, busy_ns=float(window[1]), irq_ns=float(window[2]), dt_ns=duration,
                core_edges=edges, npu_cycles=int(cycles[1]), vcd_sha256=digest(vcd),
                saif_sha256=digest(saif), activity_format='SAIF from TT25 SDF VCD')


def main():
    root = Path(sys.argv[1]).resolve()
    pnr = (root / 'pnr').resolve()
    out = root / 'power'
    analysis = out / 'innovus_saif'
    analysis.mkdir(exist_ok=False)
    sys.path.insert(0, str(root / 'source/hardware/asic/week3'))
    from measure_power import power, sha256_file, tcl

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(convert, name, out, analysis, sha256_file) for name in MODELS]
        rows = [future.result() for future in pending]
    script = [f'restoreDesign {tcl(pnr / "final.enc.dat")} my_soc_top', 'setMultiCpuUsage -localCpu 2',
              'set_analysis_view -setup {view_tt25} -hold {view_tt25}', 'extractRC',
              'set_power_analysis_mode -reset',
              'set_power_analysis_mode -method static -analysis_view view_tt25 -corner max -create_binary_db false -write_static_currents false -ignore_control_signals true',
              'report_power -view view_tt25 -outfile power_vectorless.rpt']
    for row in rows:
        name = row['name']
        script += ['read_activity_file -reset', f'puts SAIF_WORKLOAD_{name}',
                   f'read_activity_file -format SAIF -hier_separator / -scope tb_fullchip_power/dut {tcl(analysis / (name + ".saif"))}',
                   f'report_power -view view_tt25 -outfile power_{name}.rpt']
    script += ['puts SAIF_POWER_COMPLETE', 'exit']
    (analysis / 'power.tcl').write_text('\n'.join(script) + '\n')
    with (analysis / 'console.log').open('w') as log:
        subprocess.run(['innovus', '-no_gui', '-files', 'power.tcl'], cwd=analysis,
                       stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, check=True)
    console = (analysis / 'console.log').read_text()
    if not re.search(r'(?m)^SAIF_POWER_COMPLETE$', console):
        raise RuntimeError('Innovus SAIF power evaluation did not complete')
    blocks = re.split(r'(?m)^SAIF_WORKLOAD_(\w+)\s*$', console)
    mapped = dict(zip(blocks[1::2], blocks[2::2]))
    for row in rows:
        name = row['name']
        count = re.search(r'Total Nets\s*:\s*(\d+)\s*/\s*(\d+)\s*=\s*([\d.]+)%', mapped[name])
        if not count or not int(count[1]) or count[1] != count[2]:
            raise RuntimeError('Incomplete gate activity annotation for ' + name)
        row.update(power(analysis / f'power_{name}.rpt'))
        row['activity_percent'] = float(count[3])
        row['annotated_nets'] = int(count[1])
        row['energy_uJ'] = row['total_mw'] * row['dt_ns'] * 1e-6
    result = dict(vectorless=power(analysis / 'power_vectorless.rpt'), workloads=rows,
                  cnn_energy_savings_percent=100 * (1 - rows[0]['energy_uJ'] / rows[1]['energy_uJ']),
                  analysis_view='view_tt25', activity_format='SAIF converted from TT25 SDF VCD')
    (out / 'power_saif_summary.json').write_text(json.dumps(result, indent=2) + '\n')
    with (out / 'power_saif_workloads.csv').open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


if __name__ == '__main__':
    main()
