#!/usr/bin/env python3
"""Fork the reported ABI 6.1 clock-antenna candidate for a diode ECO."""
import shutil
import sys
from pathlib import Path


def main():
    base = Path(sys.argv[1]).resolve()
    root = base / 'e0d09ec'
    original = root / 'candidates/1980_cts_reflow'
    source = root / 'source_clock_diode'
    candidate = root / 'candidates/1980_clock_diode'
    shutil.copytree(root / 'source', source)
    candidate.mkdir()
    for name in ('routed.enc', 'routed.enc.dat', 'mmmc.tcl', 'prects_cells.json',
                 'prects_cells.tsv', 'macro_pins.tsv', 'wirebond_keepouts.tsv', 'postcts_setup', 'postcts_hold'):
        path = original / name
        if path.is_dir():
            shutil.copytree(path, candidate / name)
        elif path.is_file():
            shutil.copy2(path, candidate / name)
    week = source / 'hardware/asic/week3'
    tcl = week / 'tapeout_1980_pnr.tcl'
    anchor = 'set prects_stats [list $_pi $_pa $_mc $_ma]\n'
    script = tcl.read_text()
    if script.count(anchor) != 1:
        raise RuntimeError('Missing routed checkpoint setup')
    shutil.copy2(base / 'insert_clock_antenna_diode.tcl', week / 'insert_clock_antenna_diode.tcl')
    tcl.write_text(script.replace(anchor, anchor + 'source $source_root/hardware/asic/week3/insert_clock_antenna_diode.tcl\n'))
    shutil.copy2(root / 'repair_drc_original.tcl', source / 'hardware/asic/optimize/repair_drc.tcl')


if __name__ == '__main__':
    main()
