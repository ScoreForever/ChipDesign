#!/usr/bin/env bash
set -eu
root=$(cd "$1" && pwd)
status=$root/stages/dual_sdf.status
printf 'started=%s\n' "$(date -Is)" > "$status"
rc=0
python3 "$root/source/hardware/asic/week3/run_mmmc_tapeout_1980.py" \
  --out-dir "$root/pnr" --netlist "$root/synthesis/mapped.v" \
  --sdc "$root/synthesis/mapped.sdc" --only-dual-sdf > "$root/stages/dual_sdf.log" 2>&1 || rc=$?
printf 'finished=%s\nexit=%s\n' "$(date -Is)" "$rc" >> "$status"
exit "$rc"
