#!/usr/bin/env python3
"""Run one exact-export TT25 physical JTAG regression and emit a public receipt."""

import argparse
import collections
import fcntl
import gzip
from pathlib import Path
import re
import subprocess
import sys


def trace_counts(text):
    rows = text.splitlines()
    if not rows or any(not re.fullmatch(r'[0-9a-fA-F]+(?:\s+[0-9a-fA-F]+){5}', row.strip()) for row in rows):
        raise ValueError('Expected six hexadecimal fields on every trace row')
    counts = collections.Counter(int(row.split()[0], 16) for row in rows)
    return dict(commands=sum(count for op, count in counts.items() if op not in (0x80, 0x81, 0xf0, 0xf1, 0xf2)),
                burst_write_scans=counts[0x80], burst_read_scans=counts[0x81], irq_waits=counts[0xf0])


def diagnostic_counts(diagnostic):
    return dict(fatal_diagnostics=len(diagnostic['fatal']),
                unexpected_iopath_diagnostics=len(diagnostic['unexpected_sdfnep']),
                unexpected_timing_arc_diagnostics=len(diagnostic['unexpected_sdfnet']),
                accepted_model_ifnone_path_warnings=diagnostic['accepted_ifnone_paths']['total'],
                accepted_sram_negedge_period_warnings=diagnostic['accepted_sram_negedge_period'])


def annotation_statistics(log):
    stats = {}
    for field, label in (('path_delays', 'Pathdelays'), ('timing_checks', 'Tchecks')):
        match = re.search(r'No\. of ' + label + r'\s*=\s*(\d+)\s+No\. of Disabled ' + label +
                          r'\s*=\s*(\d+)\s+Annotated\s*=\s*([\d.]+)%\s*\((\d+)/(\d+)\)', log)
        if match:
            total, disabled, percent, annotated, eligible = match.groups()
            stats[field] = dict(total=int(total), disabled=int(disabled), annotated=int(annotated),
                                eligible=int(eligible), percent=float(percent))
    return stats


def run(args):
    source = args.source.resolve()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    optimize = source / 'hardware/asic/optimize'
    sys.path[:0] = [str(optimize), str(source / 'software/host')]
    import flow
    import postlayout
    from npu_program import ABI

    netlist = args.candidate.resolve() / 'outputs/simulation.v'
    sdf_gz = args.candidate.resolve() / 'outputs/routed.sdf.gz'
    bench = optimize / 'tb_fullchip.sv'
    original_inputs = {name: flow.digest(path) for name, path in
                       (('simulation_netlist', netlist), ('exported_sdf_gzip', sdf_gz), ('testbench', bench))}
    libraries = flow.libraries()
    models = [Path(libraries[key]) for key in ('std_verilog', 'io_verilog', 'macro_verilog')]
    macro_text = models[-1].read_text(errors='replace')
    with gzip.open(sdf_gz, 'rt') as handle:
        raw_sdf = handle.read()
    header = raw_sdf[:2000].split('(CELL', 1)[0]
    temperature = re.search(r'\(TEMPERATURE\s+([^\)]+)\)', header)
    voltage = re.search(r'\(VOLTAGE\s+([^\)]+)\)', header)
    if not temperature or not voltage or 'DESIGN "my_soc_top"' not in header:
        raise ValueError('Missing top or MMMC metadata in canonical SDF')
    temperatures = [float(value) for value in temperature[1].split(':')]
    voltages = [float(value) for value in voltage[1].split(':')]
    if len(temperatures) != 3 or temperatures[1] != 25.0 or len(voltages) != 3 or voltages[1] != 1.8:
        raise ValueError('Canonical SDF has no TT25 1.8 V typical triplet')
    prepared_sdf, rewritten_paths = postlayout.sram_clk_q_noedge(raw_sdf, macro_text)
    sdf = output / 'tt25_typ.sdf'
    sdf.write_text(prepared_sdf)
    del raw_sdf, prepared_sdf

    base = output / 'canonical_trace.txt'
    subprocess.run([sys.executable, str(optimize / 'make_trace.py'), str(base), '8'], check=True, cwd=source)
    baseline = base.read_text()
    extra = args.extra_trace.resolve().read_text()
    baseline_counts, extra_counts = trace_counts(baseline), trace_counts(extra)
    if baseline_counts['commands'] != 193 or sum(baseline_counts[key] for key in ('burst_write_scans', 'burst_read_scans')) != 365:
        raise ValueError('Canonical trace does not match the 193-command / 365-burst baseline')
    trace = output / 'commands.txt'
    trace.write_text(baseline.rstrip('\n') + '\nf2 0 4 0 0 0\n' + extra.rstrip('\n') + '\n')
    counts = trace_counts(trace.read_text())
    cdc = postlayout.cdc_capture_paths(netlist.read_text())
    (output / 'cdc.tfile').write_text(''.join(f'PATH tb_fullchip.dut.{name}  -tcheck\n' for name in cdc))
    (output / 'sdf.cmd').write_text('SDF_FILE = "tt25_typ.sdf",\nSCOPE = tb_fullchip.dut,\n'
                                  'LOG_FILE = "sdf_annotation.log",\nMTM_CONTROL = "TYPICAL";\n')
    command = ['xrun', '-64bit', '-sv', '-timescale', '1ns/1ps', '-access', '+rwc', '-top', 'tb_fullchip',
               '-sdf_cmd_file', 'sdf.cmd', '-tfile', 'cdc.tfile', '+define+NTC', '+define+RECREM', '+neg_tchk',
               '-ignr_warnmax', 'SDFNEP', '-ignr_warnmax', 'SDFNET', '-ignr_warnmax', 'SDFNDP',
               '-sdfstats', 'sdf_stats.log', *models, netlist, bench,
               '+SDF=tt25_typ.sdf', '+TRACE=commands.txt', f'+ABI={ABI:08x}', '-l', 'simulation.log']
    with args.lock.open('a') as lock:
        print('Waiting for shared SDF slot', flush=True)
        fcntl.flock(lock, fcntl.LOCK_EX)
        print('Acquired shared SDF slot', flush=True)
        status = flow.launch(command, output, 'PNR_OPT_JTAG_PASS', timeout=14400)
    status, accepted_pad_conflicts = postlayout.accept_time0_pad_conflicts(status)

    def read_log(name):
        path = output / name
        return path.read_text(errors='replace') if path.is_file() else ''

    simulation = read_log('simulation.log')
    annotation = read_log('sdf_annotation.log')
    console = read_log('console.log')
    ifnone = postlayout.ifnone_arcs('\n'.join(path.read_text(errors='replace') for path in models))
    sram_ok = postlayout.sram_period_ok(macro_text)
    classifications = [postlayout.classify(log, ifnone, sram_ok) for log in (annotation, simulation, console)]
    final = re.search(r'^PNR_OPT_JTAG_PASS commands=(\d+) bursts=(\d+)\s*$', simulation, re.M)
    observed = tuple(map(int, final.groups())) if final else (None, None)
    checkpoints = [dict(stage=int(stage), commands=int(commands), bursts=int(bursts)) for stage, commands, bursts in
                   re.findall(r'^PNR_OPT_CHECKPOINT stage=(\d+) commands=(\d+) bursts=(\d+)\s*$', simulation, re.M)]
    annotation_done = re.search(r'Annotation completed with (\d+) Errors and (\d+) Warnings', simulation)
    statistics = annotation_statistics(simulation)
    checks = dict(
        simulator_completed=status['status'] == 'complete',
        expected_commands_and_burst_scans=observed == (counts['commands'], counts['burst_write_scans'] + counts['burst_read_scans']),
        canonical_trace_completed=checkpoints == [dict(stage=1, commands=39, bursts=340), dict(stage=2, commands=139, bursts=340),
                                                dict(stage=3, commands=191, bursts=365), dict(stage=4, commands=193, bursts=365)],
        checked_values_and_protocol_fields_known=status['status'] == 'complete' and final is not None,
        physical_reset_wire_abi_and_irq=status['status'] == 'complete' and final is not None,
        exact_export_inputs_unchanged=all(flow.digest(path) == original_inputs[key] for key, path in
                                          (('simulation_netlist', netlist), ('exported_sdf_gzip', sdf_gz), ('testbench', bench))),
        exact_sdf_scope_and_typical=bool(re.search(r'Backannotation scope:\s*tb_fullchip\.dut\s*$', annotation, re.M)
                                         and re.search(r'MTM control:\s*TYPICAL\s*$', annotation, re.M)),
        xcelium_annotation_zero_errors=bool(annotation_done and int(annotation_done[1]) == 0),
        positive_delay_and_timing_check_annotation=set(statistics) == {'path_delays', 'timing_checks'} and
                                                  all(item['annotated'] > 0 for item in statistics.values()),
        timing_diagnostics_clean=all(clean for clean, _ in classifications),
    )
    receipt = dict(passed=all(checks.values()), candidate=args.candidate.name, timing_view='view_tt25',
                   mtm_control='TYPICAL', temperature_c=temperatures[1], voltage_v=voltages[1], wire_abi=f'0x{ABI:08x}',
                   checks=checks, simulator_exit_code=status.get('exit_code'), canonical_trace=baseline_counts,
                   resident_activations_trace=extra_counts, commands=observed[0], burst_scans=observed[1],
                   checkpoints=checkpoints, annotation_statistics=statistics,
                   annotation_errors=int(annotation_done[1]) if annotation_done else None,
                   annotation_warnings=int(annotation_done[2]) if annotation_done else None,
                   sram_clock_q_arc_normalizations=rewritten_paths, cdc_timing_check_exemptions=len(cdc),
                   accepted_time0_input_pad_conflicts=accepted_pad_conflicts,
                   negative_iopaths_clamped=len(re.findall(r'^.*\*W,SDFNDP:', annotation, re.M)),
                   annotation_diagnostics=diagnostic_counts(classifications[0][1]),
                   simulation_diagnostics=diagnostic_counts(classifications[1][1]),
                   input_sha256=dict(original_inputs, annotated_sdf=flow.digest(sdf), canonical_trace=flow.digest(base),
                                     resident_trace=flow.digest(args.extra_trace), combined_trace=flow.digest(trace)),
                   unknown_state_scope='Four-state comparisons at checked JTAG fields and masked readbacks, plus IRQ and reset checks.')
    flow.save(output / 'tt25_public_receipt.json', receipt)
    if not receipt['passed']:
        raise SystemExit(1)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('source', 'candidate', 'output', 'extra-trace', 'lock'):
        parser.add_argument('--' + name, type=Path, required=True)
    run(parser.parse_args())
