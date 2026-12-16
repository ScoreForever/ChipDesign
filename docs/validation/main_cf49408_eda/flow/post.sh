#!/usr/bin/env bash
# Invoke from the run root after a complete export. Leave all failed receipts intact.
set -euo pipefail
root=$(cd "$(dirname "$0")" && pwd)
cd "$root/$1"
prof=$1
tck=1000; trace=full
if [[ $prof == decode ]]; then tck=132; trace=decode; fi
src=$root/source
opt=$src/hardware/asic/optimize
week=$src/hardware/asic/week3
run=$PWD
pnr="$run/candidates/$2"
test "$(realpath pnr)" = "$pnr"
exec 9>"$root/$prof/post.lock"
flock 9
mkdir -p stages analysis
stage() {
 local name=$1 rc=0; shift
 echo "$(date -Is) starting $name"
 echo "started=$(date -Is)" > "stages/$name.status"
 "$@" > "stages/$name.log" 2>&1 || rc=$?
 echo "finished=$(date -Is)" >> "stages/$name.status"
 echo "exit=$rc" >> "stages/$name.status"
 echo "$(date -Is) $name exit=$rc"
 return "$rc"
}
images() (
  mkdir images && cp -a "$pnr/final.enc.dat" images/final.enc.dat && cd images &&
  SHOTS_DIR=$PWD xvfb-run -a -s "-screen 0 1800x1800x24" innovus -files "$week/screenshots_week3.tcl" > console.log 2>&1 &&
  grep -qx SHOTS_DONE console.log && test -s 5_all.png && test -s 1_placement.png
)
lab() (
  exec 7>"$root/calibre.lock"
  flock 7
  rc=0
  python3 "$week/run_lab5_signoff.py" --candidate "$pnr" --out-dir "$run/lab5" --threads 4 --fixed-sealed-die-um 1980 || rc=$?
  if test -s lab5/work/postDummy.gds; then
    python3 "$root/flow/collect_lab5_diagnostics.py" "$run" || exit 2
    sha256sum lab5/work/postDummy.gds > postDummy.sha256
  fi
  exit "$rc"
)
(
  stage sta_lec python3 "$opt/signoff.py" --candidate "$pnr" --checks sta lec || echo Review-formal
  stage lab5 lab || echo Review-lab5
  stage images images || echo Image-review
) &
stage audit python3 "$week/audit_dual.py" "$pnr" --out "$run/analysis/postroute.json" &
(
 stage areas python3 "$root/flow/areas.py" mapped prects final || echo Area-review
 ) &
(
 stage legacy python3 "$week/run_mmmc_tapeout_1980.py" --only-dual-sdf --out-dir "$pnr" --netlist "$run/synthesis/mapped.v" --sdc "$run/synthesis/mapped.sdc" --jtag-period-ns "$tck" || echo Legacy-review
 stage fifo python3 "$root/flow/sequencer_sdf.py" "$run" "$pnr" --corner tt25 --tck "$tck"
) &
(
 for corner in tt25 ss125 ffm40; do
   run_corner() {
   stage "$corner" python3 "$root/replay/run.py" "$root/replay/$trace.trace" "$run/sdf/$corner" --source "$src" --tck-ns "$tck" --candidate "$pnr" --corner "$corner" || echo Review-$corner
   }
   if [[ ${POST_PARALLEL:-0} == 1 ]]; then
     run_corner &
     sleep 60
   else
     run_corner
   fi
 done
 wait
) &
wait
date -Is
grep -H '^exit=' stages/*.status
