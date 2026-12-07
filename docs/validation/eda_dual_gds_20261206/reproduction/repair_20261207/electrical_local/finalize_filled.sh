#!/usr/bin/env bash
# Reuse the course fill, verification, and delivery tools on one selected checkpoint.
set -euo pipefail
if [[ $# != 3 && $# != 5 ]]; then
    printf 'Usage: bash finalize_filled.sh EDA_ROOT NEW_CANDIDATE INPUT_DIRECTORY [PREFILL_CHECKPOINT INSERT_FILLERS]\n' >&2
    exit 2
fi
root=$(cd "$1" && pwd)
candidate_name=$2
input=$(cd "$3" && pwd)
[[ $candidate_name =~ ^1980_[a-zA-Z0-9_]+$ ]]
test -s "$input/config.tcl"
test -s "$input/prects_cells.json"
if [[ $# == 3 ]]; then
    test -d "$input/fill_candidate.enc.dat"
else
    [[ $4 =~ ^[a-zA-Z0-9_]+$ && $5 =~ ^[01]$ ]]
    test -d "$input/$4.enc.dat"
    python3 - "$input/$4.enc.dat/my_soc_top.symtbl.gz" "$5" <<'PY'
import gzip
from pathlib import Path
import re
import sys

with gzip.open(Path(sys.argv[1]), 'rb') as stream:
    fillers = len(re.findall(rb'(?m)^\d+ FILLER_T_\S+ \d+$', stream.read()))
print(f'Existing course core filler instances: {fillers}')
if sys.argv[2] == '1' and fillers:
    raise SystemExit('The selected input already has course core fillers')
if sys.argv[2] == '0' and not fillers:
    raise SystemExit('The selected input has no course core fillers; pass 1 to insert them')
PY
fi

design=$root/e0d09ec
source_dir=$design/source
repair=$root/repair_20261207
continue_dir=$repair/continue_20261207
week=$source_dir/hardware/asic/week3
opt=$source_dir/hardware/asic/optimize
candidate=$design/candidates/$candidate_name
mkdir "$candidate"
mkdir "$candidate/stages"
cp "$input/config.tcl" "$input/prects_cells.json" "$candidate/"
cd "$candidate"

available_mib() {
    local available maximum current cache
    available=$(awk '$1=="MemAvailable:" {print int($2/1024)}' /proc/meminfo)
    if [[ -r /sys/fs/cgroup/memory.max && -r /sys/fs/cgroup/memory.current ]]; then
        read -r maximum < /sys/fs/cgroup/memory.max
        read -r current < /sys/fs/cgroup/memory.current
        cache=$(awk '$1=="inactive_file" {print $2}' /sys/fs/cgroup/memory.stat)
        if [[ $maximum != max ]]; then
            maximum=$(( (maximum - current + cache) / 1048576 ))
            if (( maximum < available )); then available=$maximum; fi
        fi
    fi
    printf '%s\n' "$available"
}

wait_for_memory() {
    local required=$1 deadline=$((SECONDS + 7200))
    while (( $(available_mib) < required )); do
        if (( SECONDS >= deadline )); then
            printf 'Insufficient memory headroom after waiting for %s MiB\n' "$required" >&2
            return 1
        fi
        sleep 20
    done
}

run_stage() {
    local stage=$1 rc=0
    shift
    printf 'started=%s\n' "$(date -Is)" > "stages/$stage.status"
    "$@" > "stages/$stage.log" 2>&1 || rc=$?
    printf 'finished=%s\nexit=%s\n' "$(date -Is)" "$rc" >> "stages/$stage.status"
    return "$rc"
}

run_in() (
    cd "$1"
    shift
    "$@"
)

reuse_filled_stress() {
    local deadline=$((SECONDS + 7200))
    while ! grep -qx COMBINED_12_FILLED_STRESS_COMPLETE "$filled/filled_12.console.log"; do
        if (( SECONDS >= deadline )); then
            printf 'No completed six-view timing receipt for the supplied filled checkpoint\n' >&2
            return 1
        fi
        sleep 15
    done
    test -s "$filled/all_setup/my_soc_top_postRoute.summary.gz" &&
        test -s "$filled/all_hold/my_soc_top_postRoute_hold.summary.gz" &&
        test -s "$filled/all_constraints.rpt" &&
        ln -s "$filled/all_setup" "$filled/all_hold" "$filled/all_constraints.rpt" stress_views/ ||
        return 1
    printf 'Source: existing six-view timing run on the same filled checkpoint\nSTRESS_VIEWS_COMPLETE\n'
}

if [[ $# == 3 ]]; then
    filled=$input
else
    filled=$candidate/fill
    mkdir "$filled"
    cp config.tcl prects_cells.json "$filled/"
    wait_for_memory 6500
    run_stage fill run_in "$filled" env ECO_INPUT="$input/$4.enc.dat" ECO_INSERT_FILLERS="$5" \
        ECO_FIX_HOLD=0 ECO_DIAGNOSTIC_ONLY=1 ECO_REPAIR_PREFILL=0 ECO_PRESERVE_FILL=0 \
        innovus -no_gui -files "$repair/qualify_eco_20261207.tcl" -log fill.log
    grep -qx DIAGNOSTIC_EXPORT_COMPLETE stages/fill.log
fi
test -d "$filled/fill_candidate.enc.dat"
filled_drc=$filled/drc.rpt
filled_antenna=$filled/antenna.rpt
filled_connections=$filled/connectivity.rpt
if [[ ! -f $filled_drc ]]; then filled_drc=$filled/fill.drc.rpt; fi
if [[ ! -f $filled_antenna ]]; then filled_antenna=$filled/fill.antenna.rpt; fi
if [[ ! -f $filled_connections ]]; then filled_connections=$filled/fill.connectivity.rpt; fi
grep -q 'No DRC violations were found' "$filled_drc"
grep -q 'No Violations Found' "$filled_antenna"
run_stage filler_inventory python3 - "$filled/fill_candidate.enc.dat/my_soc_top.symtbl.gz" <<'PY'
import gzip
import json
from pathlib import Path
import re
import sys

with gzip.open(Path(sys.argv[1]), 'rb') as stream:
    symbols = stream.read()
core_fillers = len(re.findall(rb'(?m)^\d+ FILLER_T_\S+ \d+$', symbols))
decaps = len(re.findall(rb'(?m)^\d+ DCAP(?:_T_\S+|_\d+) \d+$', symbols))
Path('filler_inventory.json').write_text(json.dumps(dict(core_filler_instances=core_fillers, decap_instances=decaps), indent=2) + '\n')
PY

mkdir stress_views
cp config.tcl stress_views/
export ECO_INPUT="$filled/fill_candidate.enc.dat"
sha256sum "$ECO_INPUT"/my_soc_top.{fp.gz,place.gz,route.gz,symtbl.gz} > checked_checkpoint.sha256
if [[ ${EDA_REUSE_FILLED_STRESS:-0} == 1 ]]; then
    test -s "$filled/native.ok"
    run_stage stress_views reuse_filled_stress &
    stress_pid=$!
elif (( $(available_mib) >= 10500 )); then
    run_stage stress_views run_in "$candidate/stress_views" innovus -no_gui \
        -files "$continue_dir/check_stress_views.tcl" -log audit.log &
    stress_pid=$!
else
    wait_for_memory 6000
    run_stage stress_views run_in "$candidate/stress_views" innovus -no_gui \
        -files "$continue_dir/check_stress_views.tcl" -log audit.log
    stress_pid=
    grep -qx STRESS_VIEWS_COMPLETE stages/stress_views.log
fi

wait_for_memory 5500
run_stage export innovus -no_gui -files "$continue_dir/export_verified_filled.tcl" -log export.log
grep -qx STAGE_TAPEOUT_1980_COMPLETE stages/export.log
run_stage check_checkpoint sha256sum -c checked_checkpoint.sha256
if [[ -n $stress_pid ]]; then
    wait "$stress_pid"
    grep -qx STRESS_VIEWS_COMPLETE stages/stress_views.log
fi
run_stage stress_summary python3 - "$continue_dir/stress_pin/extended_views.json" <<'PY'
import gzip
import json
from pathlib import Path
import re
import sys

directory = Path('stress_views')
common = {'view_ss125', 'view_tt25', 'view_ff0', 'view_ffm40'}
expected = {'setup': common | {'view_ss125_rcp15', 'view_ss125_rcp20'},
            'hold': common | {'view_ffm40_rcm15', 'view_ffm40_rcm20'}}
result = {}
for mode in ('setup', 'hold'):
    report, = (directory / f'all_{mode}').glob('*.summary.gz')
    with gzip.open(report, 'rt') as stream:
        lines = stream.read().splitlines()
    views = {}
    for index, line in enumerate(lines):
        if line.startswith('|view_'):
            entries = line.split('|')
            views[entries[1].strip()] = dict(wns_ns=float(entries[2]), tns_ns=float(lines[index+1].split('|')[2]),
                                             violating_endpoints=int(lines[index+2].split('|')[2]))
        if mode == 'setup':
            match = re.match(r'^\|\s*(max_cap|max_tran|max_fanout)\s*\|\s*(\d+)\s*\((\d+)\)\s*\|\s*(\S+)\s*\|', line)
            if match:
                result[match[1]] = dict(violating_nets=int(match[2]), violating_pins=int(match[3]), worst_margin=float(match[4]))
    if set(views) != expected[mode]:
        raise SystemExit(f'Incomplete or different {mode} views: {sorted(views)}')
    result[mode] = views
if not {'max_cap', 'max_tran', 'max_fanout'} <= set(result):
    raise SystemExit('Incomplete DRV summaries')
result['setup_hold_closed'] = all(row['wns_ns'] >= 0 and row['tns_ns'] == 0 and row['violating_endpoints'] == 0
                                  for mode in ('setup', 'hold') for row in result[mode].values())
result['electrical_drv_closed'] = all(result[key]['violating_nets'] == 0 for key in ('max_cap', 'max_tran', 'max_fanout'))
baseline = json.loads(Path(sys.argv[1]).read_text())
count_pairs = [(result[key][field], baseline[key][field]) for key in ('max_cap','max_tran')
               for field in ('violating_nets','violating_pins')]
margin_pairs = [(result[key]['worst_margin'], baseline[key]['worst_margin']) for key in ('max_cap', 'max_tran')]
result['electrical_drv_improved'] = (result['max_fanout']['violating_nets'] == 0
    and all(current <= prior for current, prior in count_pairs)
    and all(current >= prior - .001 for current, prior in margin_pairs)
    and (any(current < prior for current, prior in count_pairs) or any(current > prior + .001 for current, prior in margin_pairs)))
(directory / 'qualification.json').write_text(json.dumps(result, indent=2) + '\n')
PY
run_stage native_summary python3 - "$filled_drc" "$filled_antenna" "$filled_connections" <<'PY'
import json
from pathlib import Path
import re
import sys

def connected(path):
    report = path.read_text()
    entries = re.findall(r'(?m)^Net (\S+): (.+)$', report)
    if re.search(r'(?i)dangling|open|unconnected', report):
        return False
    if 'Found no problems or warnings' in report:
        return not entries
    return (sorted(entries) == [('VDDPST', 'no routing'), ('VSSPST', 'no routing')]
            and '2 total info(s)' in report and '2 Problem(s) (IMPVFC-98)' in report)

filled_drc, filled_antenna, filled_connections = map(Path, sys.argv[1:])
placement = Path('placement.rpt').read_text()
unplaced = re.search(r'Number of Unplaced Instances\s*=\s*(\d+)', placement)
violating_classes = re.findall(r'set (pchk\w+) \[list', placement)
checks = {
    'regular_connectivity': connected(filled_connections),
    'pg_connectivity': connected(Path('pg_connectivity.rpt')),
    'placement': bool(unplaced and int(unplaced[1]) == 0 and all(kind == 'pchkIoOverlapList' for kind in violating_classes)),
    'signal_drc': 'No DRC violations were found' in filled_drc.read_text(),
    'pg_drc': 'No DRC violations were found' in Path('pg_drc.rpt').read_text(),
    'antenna': 'No Violations Found' in filled_antenna.read_text(),
}
Path('native_checks.json').write_text(json.dumps(checks, indent=2) + '\n')
PY
if [[ -s "$filled/early_calibre/outputs/chip.gds.gz" ]]; then
    compare=$continue_dir/regional/compare_gds_objects.py
    run_stage compare_gds python3 "$compare" "$filled/early_calibre/outputs/chip.gds.gz" outputs/chip.gds.gz
    run_stage compare_netlist python3 "$repair/compare_flat_netlists_20261207.py" \
        "$filled/early_calibre/outputs/physical.v" outputs/physical.v
fi

for artifact_name in my_soc_top_ss125_max my_soc_top_ffm40_min my_soc_top; do
    test -s "lab4_exports/$artifact_name.sdf.gz"
    gzip -t "lab4_exports/$artifact_name.sdf.gz"
done
gzip -t outputs/routed.sdf.gz
for artifact_name in physical.v simulation.v mapped.sdc routed.spef.gz routed.sdf.gz routed.def chip.lef chip.gds.gz; do
    test -s "outputs/$artifact_name"
done

# The login environment has previously dropped an env-command PYTHONPATH import.
run_stage hash_inputs python3 -c 'from pathlib import Path; import sys; sys.path.insert(0, sys.argv[1]); from run_mmmc_tapeout_1980 import write_artifact_hashes; write_artifact_hashes(Path.cwd())' "$week"

# An explicitly staged decision file permits a comparison after fill/STA/export.
selection_file=$repair/electrical_local/audit/$candidate_name.selection
if [[ -f $selection_file ]]; then
    printf 'started=%s\n' "$(date -Is)" > stages/candidate_selection.status
    while :; do
        decision=$(cat "$selection_file")
        case "$decision" in
            wait|'') sleep 10 ;;
            run|skip) break ;;
            *) printf 'Invalid candidate decision: %s\n' "$decision" >&2; exit 2 ;;
        esac
    done
    printf 'decision=%s\nfinished=%s\nexit=0\n' "$decision" "$(date -Is)" >> stages/candidate_selection.status
    if [[ $decision == skip ]]; then exit 0; fi
fi

# Reuse the regression input bytes, not any old results. Verify the input SHA before running.
run_stage extract_tt25_extra python3 - "$continue_dir/tt25_gate_combined" "$candidate" <<'PY'
import hashlib
import json
from pathlib import Path
import sys

previous, candidate = map(Path, sys.argv[1:])
receipt = json.loads((previous / 'tt25_public_receipt.json').read_text())
marker = b'\nf2 0 4 0 0 0\n'
combined = (previous / 'commands.txt').read_bytes()
if combined.count(marker) != 1:
    raise SystemExit('Missing or ambiguous TT25 extension checkpoint')
extra = combined.split(marker, 1)[1]
if hashlib.sha256(extra).hexdigest() != receipt['input_sha256']['resident_trace']:
    raise SystemExit('TT25 regression-extension hash differs')
(candidate / 'resident_trace.txt').write_bytes(extra)
PY

wait_for_memory 5000
failed=0
run_stage sta_lec python3 "$opt/signoff.py" --candidate "$candidate" --checks sta lec || failed=1

run_calibre() {
    wait_for_memory 6500 || return
    run_stage lab5 python3 "$week/run_lab5_signoff.py" --candidate "$candidate" --out-dir "$candidate/lab5" \
        --threads 4 --fixed-sealed-die-um 1980
}

run_sdf_chain() {
    local rc=0
    wait_for_memory 5500 || return
    run_stage dual_sdf python3 "$week/run_mmmc_tapeout_1980.py" --out-dir "$candidate" \
        --netlist "$design/synthesis/mapped.v" --sdc "$design/synthesis/mapped.sdc" --only-dual-sdf || rc=1
    wait_for_memory 5500 || return
    run_stage tt25_sdf python3 "$continue_dir/tt25_gate_tools/run_combined_tt25.py" --source "$source_dir" \
        --candidate "$candidate" --output "$candidate/sdf_tt25_typ" --extra-trace "$candidate/resident_trace.txt" \
        --lock "$root/sdf-stage.lock" || rc=1
    return "$rc"
}

if (( $(available_mib) >= 11500 )); then
    run_calibre &
    lab5_pid=$!
    run_sdf_chain || failed=1
    wait "$lab5_pid" || failed=1
else
    run_calibre || failed=1
    run_sdf_chain || failed=1
fi
(( failed == 0 ))

# Several engines can complete with exit 0 while the result's pass field is false.
run_stage verify_results python3 - <<'PY'
import json
from pathlib import Path
import re

def result(filename):
    data = json.loads(Path(filename).read_text())
    if data['passed'] is not True:
        raise SystemExit('Qualification check failed: ' + filename)
    return data

result('signoff/summary.json')
dual = result('dual_sdf_summary.json')
tt25 = result('sdf_tt25_typ/tt25_public_receipt.json')
if (tt25['commands'], tt25['burst_scans']) != (292, 709):
    raise SystemExit('Unexpected TT25 regression size')
for corner in ('ss125_max', 'ffm40_min'):
    log = Path(f'sdf_{corner}/simulation.log').read_text(errors='replace')
    if dual['corners'][corner]['jtag_commands'] != 193 or not re.search(r'(?m)^PNR_OPT_JTAG_PASS commands=193 bursts=365\s*$', log):
        raise SystemExit(f'Unexpected {corner} regression result')
lab5 = json.loads(Path('lab5/summary/lab5_summary.json').read_text())
checks = lab5['checks']
if lab5['actual_postdummy_size_um'] != [1980.0, 1980.0]:
    raise SystemExit('Sealed geometry is not 1980 × 1980 µm')
x0, y0, x1, y1 = lab5['raw_die_bbox_um']
if not (0 < x1 - x0 <= 1950 and 0 < y1 - y0 <= 1950):
    raise SystemExit('Active die exceeds the course 1950 µm bound')
if not (checks['drc']['passed'] and checks['antenna']['passed'] and checks['wirebond']['passed']):
    raise SystemExit('Calibre reported a blocking DRC, antenna, or wirebond result')
if checks['lvs']['pr_3_48pct']['status'] != 'CORRECT' or checks['lvs']['sram_blackboxed'] is not False:
    raise SystemExit('Lab 5 LVS not qualified')
native = json.loads(Path('native_checks.json').read_text())
if not all(native.values()):
    raise SystemExit('Native check failure: ' + ', '.join(key for key, passed in native.items() if not passed))
stress = json.loads(Path('stress_views/qualification.json').read_text())
if not stress['setup_hold_closed']:
    raise SystemExit('At least one of the six-view setup or hold checks failed')
if not (stress['electrical_drv_closed'] or stress['electrical_drv_improved']):
    raise SystemExit('Electrical DRV did not improve relative to the selected baseline')
PY
run_stage package python3 "$root/package_lab5_delivery_compat.py" --pnr-dir "$candidate" \
    --lab5-dir "$candidate/lab5" --delivery-dir "$candidate/delivery"
(cd "$candidate/delivery" && sha256sum -c SHA256SUMS && sha256sum -c final_inputs.sha256)
