#!/usr/bin/env bash
# Run under the original synthesis root. Extract the second archive in head/source first.
set -euo pipefail
root=$(cd "$(dirname "$0")" && pwd)
cd "$root"
test -s head/source/hardware/npu/rtl/npu_mac_array.sv
compare() {
  local m=$1 rev src
  for rev in old new;do
    src="$root/source"
    if [[ $rev == new ]];then src="$root/head/source";fi
    (
      mkdir -p "$root/head/$m/$rev"
      cd "$root/head/$m/$rev"
      sed "s|^set source_root .*|set source_root {$src}|" "$root/$m/synthesis/config.tcl" > config.tcl
      sed '/^syn_generic/,$d' "$src/hardware/asic/optimize/synth.tcl" >elaborate.tcl
      cat >>elaborate.tcl <<'TCL'
write_hdl -generic > elaborated.v
write_sdc > elaborated.sdc
puts "ELABORATION_COMPARE_COMPLETE"
exit
TCL
      genus -no_gui -batch -files elaborate.tcl >console.log 2>&1
      grep -qx ELABORATION_COMPARE_COMPLETE console.log
      test -s elaborated.v
      test -s elaborated.sdc
    )
  done
}
replay() {
  local m=$1 tck=$2 trace=$3
  mkdir -p "head/$m"
  python3 replay/run.py "replay/$trace.trace" "$root/head/$m/rtl" --source "$root/head/source" --tck-ns "$tck" >"head/$m/rtl.log" 2>&1
  bash head/first.sh "$m"
}
sed '/^stage synth /,$d;s|mkdir -p rtl; cd rtl|mkdir -p fifo; cd fifo|' first.sh >head/first.sh
ln -s ../vectors head/vectors
compare default & a=$!
compare decode & b=$!
replay default 1000 full & c=$!
replay decode 132 decode & d=$!
rc=0
for pid in "$a" "$b" "$c" "$d";do wait "$pid" || rc=1;done
exit "$rc"