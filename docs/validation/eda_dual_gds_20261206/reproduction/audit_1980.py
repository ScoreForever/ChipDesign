#!/usr/bin/env python3
"""Audit one fixed-die implementation against the archived acceptance checks."""
import csv
import json
import math
import re
import sys
from pathlib import Path


def require_finite_nonnegative(row, field):
    value = float(row[field])
    return math.isfinite(value) and value >= 0.0


def timing_pass(rows, count, slack, tns, violations):
    return len(rows) == count and all(
        require_finite_nonnegative(row, slack)
        and float(row[tns]) == 0.0
        and int(row[violations]) == 0
        for row in rows
    )


def rows_from(path, delimiter=','):
    with path.open(newline='') as source:
        return list(csv.DictReader(source, delimiter=delimiter))


def electrical_limits(path):
    report = path.read_text()
    blocks = re.split(r'(?m)^Check type\s*:\s*(\w+)\s*$', report)
    values = {}
    for name, block in zip(blocks[1::2], blocks[2::2]):
        if name not in ('max_transition', 'max_capacitance', 'max_fanout'):
            continue
        slacks = []
        for line in block.splitlines():
            columns = [part.strip() for part in line.strip().strip('|').split('|')]
            if not line.lstrip().startswith('|') or len(columns) < 5 or columns[0] == 'Pin Name':
                continue
            try:
                slacks.append(float(columns[3]))
            except ValueError as error:
                raise RuntimeError('Unrecognized electrical violation table row') from error
        if not slacks and not re.search(r'(?i)no (violations|violating checks|paths)', block):
            raise RuntimeError('Unrecognized electrical check report for ' + name)
        violations = [slack for slack in slacks if slack < 0]
        values[name] = {'violating_report_rows': len(violations), 'worst_slack': min(violations, default=None)}
    if set(values) != {'max_transition', 'max_capacitance', 'max_fanout'}:
        raise RuntimeError('Missing electrical design-rule checks')
    return values


def main():
    root = Path(sys.argv[1]).resolve()
    pnr = (root / 'pnr').resolve()
    sys.path.insert(0, str(root / 'source/hardware/asic/optimize'))
    import flow

    status = (root / 'stages/pnr.status').read_text().splitlines()
    if status[-1] != 'exit=0':
        raise RuntimeError('The PnR controller has not completed successfully')
    if not re.search(r'(?m)^STAGE_TAPEOUT_1980_COMPLETE\s*$', (pnr / 'console.log').read_text()):
        raise RuntimeError('Missing Innovus completion marker')
    metrics = json.loads((pnr / 'metrics.json').read_text())
    expected = json.loads((pnr / 'artifact_sha256.json').read_text())
    required = ['physical.v', 'simulation.v', 'mapped.sdc', 'routed.spef.gz',
                'routed.sdf.gz', 'routed.def', 'chip.lef', 'chip.gds.gz']
    exports = {
        name: bool(expected.get('outputs/' + name))
        and flow.digest(pnr / 'outputs' / name) == expected['outputs/' + name]
        for name in required
    }
    corners = rows_from(pnr / 'mmmc_corners.csv')
    rc = rows_from(pnr / 'rc_sensitivity.tsv', '\t')
    cdc = rows_from(pnr / 'cdc_4corners.tsv', '\t')
    sram = rows_from(pnr / 'sram_interface_timing.csv')
    die_box = next(row for row in rows_from(root / 'innovus_audit/geometry.csv') if row['region'] == 'die')
    width, height = (float(die_box[key]) for key in ('width_um', 'height_um'))
    checks = flow.validate_reports(pnr)
    electrical = electrical_limits(pnr / 'constraints.rpt')
    checks.update(
        drv=all(item['violating_report_rows'] == 0 for item in electrical.values()),
        final_export_hashes=all(exports.values()),
        active_die_limit=(0 < width <= 1950.0 and 0 < height <= 1950.0),
        mmmc=timing_pass(corners, 8, 'wns', 'tns', 'violating_endpoints'),
        rc_sensitivity=timing_pass(rc, 6, 'wns_ns', 'tns_ns', 'violating_endpoints'),
        cdc_4corners=len(cdc) == 452 and all(require_finite_nonnegative(row, 'slack_ns') for row in cdc),
        sram_4corners=len(sram) == 8 and all(
            require_finite_nonnegative(row, field)
            for row in sram for field in ('setup_to', 'hold_to', 'setup_from', 'hold_from')
        ),
    )
    metrics['routed_regular_wire_length_um'] = flow.def_wire_length(pnr / 'outputs/routed.def')
    metrics['active_die_um'] = [width, height]
    metrics['utilization_active_and_macros_over_core_percent'] = (
        (metrics['active_standard_area_um2'] + metrics['macro_area_um2'])
        / (1_000_000 * metrics['core_area_mm2']) * 100
    )
    result = {
        'passed': all(check is True for check in checks.values()),
        'checks': checks,
        'outputs': exports,
        'electrical_limits': electrical,
        'metrics': metrics,
    }
    (root / 'physical_audit.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result, indent=2))
    if not result['passed']:
        sys.exit(1)


if __name__ == '__main__':
    main()
