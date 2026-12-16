#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")" && pwd)
cd "$root/$1"
mkdir -p refine
python3 "$root/flow/drivers.py" >refine/targets.txt
test -s refine/targets.txt
export SLEW_INPUT="$PWD/pnr/routed.enc.dat"
export SLEW_TARGETS="$PWD/refine/targets.txt"
test -d "$SLEW_INPUT"
cd refine
test ! -e slew_native.enc.dat
exec 8>"$root/size.lock"
flock 8
while (( $(awk '/^anon / {print $2}' /sys/fs/cgroup/memory.stat) > 10600000000 )); do sleep 20; done
echo "start=$(date -Is)"
innovus -no_gui -files "$root/flow/refine.tcl" >console.log 2>&1
grep -qx SRAM_SLEW_NATIVE_SAVED console.log
echo "finish=$(date -Is)"