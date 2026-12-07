#!/usr/bin/env python3
"""Read independently completed Lab 5 receipts even if the overall run stopped."""
import json
import re
import sys
from pathlib import Path


def box(path):
    text = path.read_text()
    match = re.search(r'^GDS_INFO my_soc_top\s+(\S+)\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)', text, re.M)
    if not match:
        raise RuntimeError('Missing actual GDS geometry')
    dbu = float(match[1])
    return [round(int(match[i]) * dbu, 6) for i in range(2, 6)]


def main():
    root = Path(sys.argv[1]).resolve()
    sys.path.insert(0, str(root / 'source/hardware/asic/week3'))
    from run_lab5_signoff import TEACHING_DRC_PREFIXES, inspect_gds, parse_drc_rep, parse_erc_sum, parse_lvs_rep

    work = root / 'lab5/work'
    if not (work / 'dummy/inspect_gds.log').is_file():
        return
    geometry = root / 'lab5/diagnostic_geometry'
    geometry.mkdir(exist_ok=True)
    raw_receipt = geometry / 'inspect_gds.log'
    if not raw_receipt.is_file():
        inspect_gds(work / 'chip_raw.gds', geometry)
    raw, sealed = box(raw_receipt), box(work / 'dummy/inspect_gds.log')
    parsed = {}
    for kind in ('drc', 'ant', 'wb'):
        report = work / kind / 'DRC.rep'
        if report.is_file():
            parsed[kind] = parse_drc_rep(report)
    drc = {'blocking': {}}
    if 'drc' in parsed:
        data = parsed['drc']
        blocking = {name: counts for name, counts in data['nonzero_rules'].items()
                    if not name.startswith(TEACHING_DRC_PREFIXES)}
        drc.update(blocking=blocking, raw_total_hier=data['total_hier'],
                   raw_total_expanded=data['total_expanded'], rules_executed=data['rules_executed'],
                   passed=data['rules_executed'] > 0 and not blocking)
    lvs = {}
    for tag, tolerance in (('pr_0pct', 0.0), ('pr_3_48pct', 3.48)):
        report = work / 'lvs' / tag / 'lvs.rep'
        lvs[tag] = parse_lvs_rep(report) if report.is_file() else {}
        if report.is_file():
            lvs[tag]['r_pr_tolerance_pct'] = tolerance
    if lvs['pr_3_48pct']:
        lvs['sram_blackboxed'] = False
    erc_report = work / 'lvs/pr_3_48pct/calibre_erc.sum'
    erc = parse_erc_sum(erc_report) if erc_report.is_file() else {}
    data = dict(raw_die_bbox_um=raw, actual_postdummy_size_um=[round(sealed[i + 2] - sealed[i], 6) for i in (0, 1)],
                actual_postdummy_bbox_um=sealed, formal_tapeout_signoff=False,
                checks=dict(drc=drc, lvs=lvs, antenna=parsed.get('ant', {}),
                            wirebond=parsed.get('wb', {}), erc=erc), diagnostic_receipt=True)
    (root / 'lab5_diagnostics.json').write_text(json.dumps(data, indent=2) + '\n')


if __name__ == '__main__':
    main()
