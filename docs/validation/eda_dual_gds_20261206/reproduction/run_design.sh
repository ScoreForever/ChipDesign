#!/usr/bin/env bash
set -eu
rev=$1
root=$(cd "$(dirname "$0")/$rev" && pwd)
source_dir=$root/source
week=$source_dir/hardware/asic/week3
opt=$source_dir/hardware/asic/optimize
pnr=$root/pnr
lab5=$root/lab5
mkdir -p "$root/stages"
run_stage() {
  local name=$1 rc=0
  shift
  local status=$root/stages/$name.status
  if [ "$(tail -n1 "$status" 2>/dev/null || true)" = 'exit=0' ]; then return 0; fi
  if [ -f "$status" ]; then
    local stamp
    stamp=$(date +%s)
    cp -p "$status" "$status.$stamp"
    cp -p "$root/stages/$name.log" "$root/stages/$name.log.$stamp"
  fi
  printf 'started=%s\n' "$(date -Is)" > "$status"
  printf '%q ' "$@" > "$root/stages/$name.log"
  printf '\n' >> "$root/stages/$name.log"
  /usr/bin/time -v "$@" >> "$root/stages/$name.log" 2>&1 || rc=$?
  printf 'finished=%s\nexit=%s\n' "$(date -Is)" "$rc" >> "$status"
  return "$rc"
}
cd "$source_dir"
run_stage trace_smoke python3 "$opt/make_trace.py" "$root/legacy_trace.txt" 8
run_stage synthesis python3 "$opt/flow.py" synth --output "$root" --clock-gating --cols 8
run_stage pnr python3 "$week/run_mmmc_tapeout_1980.py" --out-dir "$pnr" --netlist "$root/synthesis/mapped.v" --sdc "$root/synthesis/mapped.sdc" --threads 6 --target-sealed-um 1980
run_stage lab5 python3 "$week/run_lab5_signoff.py" --candidate "$pnr" --out-dir "$lab5" --threads 6 --fixed-sealed-die-um 1980 || true
run_stage dual_sdf python3 "$week/run_mmmc_tapeout_1980.py" --out-dir "$pnr" --netlist "$root/synthesis/mapped.v" --sdc "$root/synthesis/mapped.sdc" --only-dual-sdf || true
run_stage sta_lec python3 "$opt/signoff.py" --candidate "$pnr" --checks sta lec || true
run_stage power python3 "$week/measure_power.py" --candidate "$pnr" --out-dir "$root/power" --view view_tt25 || true
if [ -f "$lab5/summary/lab5_summary.json" ]; then
  run_stage package python3 "$week/package_lab5_delivery.py" --pnr-dir "$pnr" --lab5-dir "$lab5" --delivery-dir "$root/delivery" || true
  run_stage lab5_images python3 "$week/render_lab5_views.py" --cand-dir "$pnr" --lab5-dir "$lab5" --out-dir "$root/images" || true
fi
