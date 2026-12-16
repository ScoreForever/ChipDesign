#!/usr/bin/env bash
# Run in wide/ after native ECO checks. Never overwrite the fully tested baseline.
set -euo pipefail
root=$(cd "$(dirname "$0")" && pwd)
cd "$root"
prof=$1
case $prof in
 default) sub=refine; tck=1000;;
 decode) sub=hold; tck=132;;
 *) exit 2;;
esac
pre="$root/$prof"
fix="$pre/$sub"
grep -qx SRAM_SLEW_NATIVE_SAVED "$fix/console.log"
test -d "$fix/slew_native.enc.dat"
mkdir -p fixed
exec 8>fixed/export.lock
flock 8
for key in source replay tests flow vectors; do
  if [[ ! -L fixed/$key ]]; then ln -s "../$key" "fixed/$key"; fi
done
if [[ ! -e fixed/post.sh ]]; then cp post.sh fixed/; fi
mkdir "fixed/$prof"
cd "fixed/$prof"
for dir in synthesis rtl mapped new_mapped; do ln -s "../../$prof/$dir" "$dir";done
ln -s ../source source
mkdir stages analysis candidates candidates/base
ln -s candidates/base pnr
cp "$pre"/{*.status,build_profile.json,models.list} .
cp "$pre"/stages/mapped_new.* stages/
cp -a "$fix/slew_native.enc.dat" pnr/routed.enc.dat
cp -a "$pre"/pnr/{prects_cells.json,prects_cells.tsv,wirebond_keepouts.tsv,macro_pins.tsv,physical_clocks.rpt,postcts_hold,my_soc_top_postTie_pg.rpt,my_soc_top_postPhysCells_pg_drc.rpt,initial_route_*rpt,first_opt_*rpt} pnr/
for tag in drc antenna; do cp "$fix/$tag.rpt" "pnr/routed_$tag.rpt"; done
while (( $(awk '/^anon / {print $2}' /sys/fs/cgroup/memory.stat) > 7200000000 )); do sleep 25; done
echo "started=$(date -Is)" >stages/pnr.status
rc=0
TAPEOUT_RESUME_ROUTED=1 python3 ../source/hardware/asic/week3/run_mmmc_tapeout_1980.py --out-dir "$PWD/candidates/base" --netlist "$PWD/synthesis/mapped.v" --sdc "$PWD/synthesis/mapped.sdc" --threads 4 --target-sealed-um 1980 --jtag-period-ns "$tck" >stages/pnr.log 2>&1 || rc=$?
echo "finished=$(date -Is)" >>stages/pnr.status
echo "exit=$rc" >>stages/pnr.status
if [[ $rc -ne 0 ]]; then exit "$rc"; fi
python3 ../source/hardware/asic/week3/audit_dual.py "$PWD/candidates/base" --out "$PWD/analysis/screen.json" || test -s analysis/screen.json
python3 - <<'PY'
import json
from pathlib import Path
d=json.loads(Path("analysis/screen.json").read_bytes())
print(d["checks"])
print(d["expanded"]["setup"]["electrical"])
if any(not flag for key,flag in d["checks"].items() if key!="drv"):
    raise SystemExit("ECO did not clear the geometry and timing screen")
PY
flock -u 8
POST_PARALLEL=1 bash ../post.sh "$prof" base
