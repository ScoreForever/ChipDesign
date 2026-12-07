#!/usr/bin/env bash
# Collect physical evidence from each completed database without modifying it.
set -eu
base=$(cd "$(dirname "$0")" && pwd)
rev=$1
root=$base/$rev
src=$root/source
opt=$src/hardware/asic/optimize
week=$src/hardware/asic/week3
pnr=$(readlink -f "$root/pnr")
export PYTHONPATH=$opt

mkdir -p "$root/analysis"
python3 - "$root" <<'PY'
import sys
from pathlib import Path

root = Path(sys.argv[1])
sys.path.insert(0, str(root / 'source/hardware/asic/optimize'))
import flow
from area_breakdown import main

libs = flow.libraries()
sys.argv = [sys.argv[0], '--netlist', str(root / 'synthesis/mapped.v'),
            '--lib', str(libs['std_lib']), '--lib', str(libs['macro_lib']),
            '--output', str(root / 'analysis/synthesis_area_breakdown.json')]
main()
PY

mkdir -p "$root/innovus_audit"
(
  cd "$root/innovus_audit"
  export INNOVUS_DB=$pnr/final.enc.dat INNOVUS_TOP=my_soc_top AUDIT_DIR=$PWD
  innovus -no_gui -files "$base/export_innovus_metrics.tcl" > console.log 2>&1
  grep -q '^ASIC_AUDIT_COMPLETE=' console.log
)
python3 "$base/audit_1980.py" "$root" > "$root/analysis/physical_audit.log" 2>&1 || true
python3 "$base/analyze_area.py" "$root/innovus_audit/leaf_instances.csv" --out-dir "$root/analysis/placed_area" --rules "$base/placed_area_rules.json"

mkdir -p "$root/innovus_images"
(
  cd "$root/innovus_images"
  ln -sfn "$pnr/final.enc.dat" final.enc.dat
  export SHOTS_DIR=$PWD
  xvfb-run -a -s '-screen 0 1800x1800x24' innovus -files "$week/screenshots_week3.tcl" > console.log 2>&1
  grep -q 'SHOT_OK 5_all' console.log
)
