#!/usr/bin/env bash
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
mkdir -p stages analysis candidates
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
pnr="$run/candidates/base"
args=(--out-dir "$pnr" --netlist "$run/synthesis/mapped.v" --sdc "$run/synthesis/mapped.sdc" --jtag-period-ns "$tck" --threads 4 --target-sealed-um 1980)
if [[ ${2:-} == wait ]]; then
  until grep -qs ^exit= mapped.status; do
    if grep -qs '^exit=[1-9]' synth.status; then exit 1; fi
    sleep 20
  done
  for stage_name in rtl synth mapped; do grep -qx exit=0 "$stage_name.status"; done
  grep -q "No unresolved references" synthesis/check_design.rpt
  grep -q "No empty modules" synthesis/check_design.rpt
  grep -q 'PASS sequencer JTAG commands=413 fast_words=1119' mapped/simulation.log
  python3 - "$root" "$trace" "$tck" <<'PY'
import json, hashlib, sys
from pathlib import Path
root,trace,tck=Path(sys.argv[1]),sys.argv[2],int(sys.argv[3])
def read(path):return json.loads(Path(path).read_text())
rtl=read(root/'tests'/trace/'rtl/receipt.json')
assert rtl['passed']
area=read('synthesis/area.json')
assert area['macro_count']==2
for name,h in read('synthesis/rtl_sources.json')['sources_sha256'].items():
 assert hashlib.sha256((root/'source'/name).read_bytes()).hexdigest()==h
for name,h in read('synthesis/handoff.json').items():
 assert hashlib.sha256((Path('synthesis')/name).read_bytes()).hexdigest()==h
print(area)
PY
  test ! -e "$pnr/console.log"
  ln -s candidates/base pnr
  stage mapped_new python3 "$root/replay/run.py" "$root/replay/$trace.trace" "$run/new_mapped" --source "$src" --tck-ns "$tck" --mapped "$run/synthesis/mapped.v" &
  testpid=$!
  stage pnr python3 "$week/run_mmmc_tapeout_1980.py" "${args[@]}"
  wait "$testpid" || echo Check-mapped-replay
fi
if test -f "$root/post.sh" && test -f "$pnr/artifact_sha256.json"; then
  bash "$root/post.sh" "$prof" base
fi
