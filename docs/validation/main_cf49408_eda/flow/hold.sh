#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")" && pwd)
cd "$root/decode"
mkdir -p hold
export SLEW_INPUT="$PWD/pnr/routed.enc.dat"
test -d "$SLEW_INPUT"
cd hold
test ! -e slew_native.enc.dat
exec 8>"$root/size.lock"
flock 8
while (( $(awk '/^anon / {print $2}' /sys/fs/cgroup/memory.stat) > 10600000000 )); do sleep 20; done
echo "start=$(date -Is)"
innovus -no_gui -files "$root/flow/hold.tcl" >console.log 2>&1
grep -qx SRAM_SLEW_NATIVE_SAVED console.log
echo "finish=$(date -Is)"
