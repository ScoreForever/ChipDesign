#!/usr/bin/env python3
"""Verify typical-corner SDF and functional receipts from the five power simulations."""
import json
import re
import sys
from pathlib import Path


def main():
    root = Path(sys.argv[1]).resolve()
    power = root / 'power'
    pnr = root / 'pnr'
    sys.path.insert(0, str(root / 'source/hardware/asic/optimize'))
    from flow import digest, libraries
    from postlayout import classify, ifnone_arcs, sram_period_ok

    inputs = json.loads((power / 'sdf_inputs.json').read_text())
    cmd = (power / 'sdf_power.cmd').read_text()
    checks = dict(
        timing_view=inputs['view'] == 'view_tt25' and inputs['mtm_control'] == 'TYPICAL' and 'MTM_CONTROL = "TYPICAL"' in cmd,
        source_sdf=digest(pnr / 'outputs/routed.sdf.gz') == inputs['source_sdf_sha256'],
        annotated_sdf=digest(power / 'tt25_typ.sdf') == inputs['power_sdf_sha256'],
        annotation_log=bool(re.search(r'(?i)annotat', (power / 'sdf_annotation.log').read_text(errors='replace'))),
    )
    libs = libraries()
    models = {key: libs[key].read_text(errors='replace') for key in ('std_verilog', 'io_verilog', 'macro_verilog')}
    cases = {}
    raw = [(power / 'elaboration.log').read_text(errors='replace')]
    for name in ('cnn_f1', 'cnn_f0', 'ecg', 'har', 'mnist_l'):
        log = (power / name / 'simulation.log').read_text(errors='replace')
        raw.append(log)
        commands = re.search(r'^PNR_OPT_JTAG_PASS commands=(\d+)', log, re.M)
        cycles = re.search(r'^WEEK3_CYCLES cycles=(\d+)', log, re.M)
        cases[name] = dict(commands=int(commands[1]) if commands else None, cycles=int(cycles[1]) if cycles else None,
                           passed=bool(commands and cycles and 'WEEK3_POWER_WINDOW' in log))
    combined = '\n'.join(raw)
    clean, diagnostic = classify(combined, ifnone_arcs('\n'.join(models.values())), sram_period_ok(models['macro_verilog']))
    checks['functional_cases'] = all(case['passed'] for case in cases.values())
    checks['timing_diagnostics'] = clean
    result = dict(passed=all(checks.values()), checks=checks, cases=cases, timing_diagnostics=not clean,
                  jtag_commands=sum(case['commands'] or 0 for case in cases.values()),
                  sram_clk_q_iopaths_unqualified=inputs['sram_clk_q_iopaths_unqualified'],
                  accepted_time0_input_pad_conflicts=len(re.findall(r'^ERROR :\s+0 \+\+BUS CONFLICT\+\+ : tb_fullchip_power\.dut\.i_pad_(?:clk_i|rst_ni|tck_i|tms_i|td_i)$', combined, re.M)),
                  sdfndp_clamped_negative_iopaths=len(re.findall(r'^.*\*W,SDFNDP:', combined, re.M)),
                  diagnostic=diagnostic)
    (power / 'tt_sdf_receipt.json').write_text(json.dumps(result, indent=2) + '\n')
    (root / 'stages/tt_sdf.status').write_text(f'receipt=five TT25 typical-power gate simulations and SDF annotation audit\nexit={int(not result["passed"])}\n')
    if not result['passed']:
        sys.exit(1)


if __name__ == '__main__':
    main()
