#!/usr/bin/env python3
"""Prepare a fixed-die routing trial from an existing verified CTS checkpoint."""
import shutil
import sys
from pathlib import Path


def main():
    root = Path(sys.argv[1]).resolve()
    source = root / 'source_cts_reflow'
    original = root / 'candidates/1980'
    candidate = root / 'candidates/1980_cts_reflow'
    shutil.copytree(root / 'source', source)
    candidate.mkdir()
    for name in ('cts.enc', 'cts.enc.dat', 'mmmc.tcl', 'prects_cells.json',
                 'prects_cells.tsv', 'macro_pins.tsv', 'postcts_setup', 'postcts_hold'):
        path = original / name
        if path.is_dir():
            shutil.copytree(path, candidate / name)
        elif path.is_file():
            shutil.copy2(path, candidate / name)
    week = source / 'hardware/asic/week3'
    tcl = week / 'tapeout_1980_pnr.tcl'
    body = tcl.read_text()
    head, rest = body.split('} else {\nset init_top_cell my_soc_top', 1)
    route, finish = rest.split('source $here/wirebond_keepout.tcl\n', 1)[1].split('saveDesign routed.enc\n}\n', 1)
    head = head.replace('TAPEOUT_RESUME_ROUTED', 'TAPEOUT_RESUME_CTS').replace('routed.enc.dat', 'cts.enc.dat')
    route = 'source $here/wirebond_keepout.tcl\n' + route
    route = route.replace('optDesign -postRoute -setup -incremental -outDir postroute_setup_inc\n', '')
    route = route.replace('optDesign -postRoute -hold -outDir postroute_hold_inc\n', '')
    tcl.write_text(head + route + 'saveDesign routed.enc\n} else {error "CTS recovery checkpoint is required"}\n' + finish)
    shutil.copy2(root / 'repair_drc_original.tcl', source / 'hardware/asic/optimize/repair_drc.tcl')


if __name__ == '__main__':
    main()
