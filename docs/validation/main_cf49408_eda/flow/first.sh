#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")" && pwd)
cd "$root/$1"
prof=$1
src=$root/source
opt=$src/hardware/asic/optimize
tck=1000; opts=(); defs=()
if [[ "$prof" == decode ]]; then tck=132; opts=(--act-decode); defs=(+define+NPU_ENABLE_ACT_DECODE); fi
function stage {
 local label=$1 rc=0; shift
 date -Is; echo "start $label"
 echo "started=$(date -Is)" > "$label.status"
 "$@" > "$label.log" 2>&1 || rc=$?
 echo "finished=$(date -Is)" >> "$label.status"
 echo "exit=$rc" >> "$label.status"
 echo "$label exit=$rc"
 return "$rc"
}
python3 - "$opt" > models.list <<'PY'
import sys
sys.path.insert(0,sys.argv[1])
import flow
libs=flow.libraries()
for k in ('macro_verilog','std_verilog','io_verilog'):
    print(libs[k])
PY
mapfile -t models < models.list
tb=$src/hardware/soc/sim/tb/tb_npu_sequencer_jtag.sv
sim=( -64bit -sv -notimingchecks -top tb_npu_sequencer_jtag "+TCK_NS=$tck" "+TRACE=$root/vectors/sequencer.trace" -l simulation.log )
function rtl {
  (set -e; mkdir -p rtl; cd rtl
  xrun "${sim[@]}" +define+NPU_USE_RA1SHD_MODEL +define+NPU_USE_RA1SHD_ACTIVATION +define+NPU_ENABLE_WAVE_TRACE=0 +define+NPU_ENABLE_OP_TRACE=0 +define+NPU_ARRAY_COLS=8 "${defs[@]}" $(sed "s|^|$src/|" "$src/hardware/soc/sim/filelists/chipdesign_nocpu.f") "${models[0]}" "$tb" && grep -q '^PASS sequencer JTAG' simulation.log)
}
function mapped {
  (mkdir -p mapped; cd mapped
  xrun "${sim[@]}" +define+NTC +define+RECREM "${models[0]}" "${models[1]}" "$root/$prof/synthesis/mapped.v" "$tb" && grep -q '^PASS sequencer JTAG' simulation.log)
}
stage rtl rtl
stage synth python3 "$opt/flow.py" synth --cols 8 --clock-gating --jtag-period-ns "$tck" "${opts[@]}" --output "$PWD"
stage mapped mapped
