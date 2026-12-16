#!/usr/bin/env bash
# Start at the identical verified mapped handoff, with a revised PG mesh.
set -euo pipefail
root=$(cd "$(dirname "$0")" && pwd)
cd "$root"
prof="$1"
if [[ "$prof" != default && "$prof" != decode ]]; then exit 2; fi
if [[ ! -d wide ]]; then
 mkdir wide
 cp -a source wide/source
 cp -a flow post.sh vectors replay tests wide/
 python3 - <<'PY'
from pathlib import Path
p=Path('wide/source/hardware/asic/optimize/power_place.tcl')
t=p.read_bytes()
for a,b in ((b'-set_to_set_distance 20 -start_from left',b'-set_to_set_distance 40 -start_from left'),(b'-set_to_set_distance 30 -start_from top -start_offset 1 ',b'-set_to_set_distance 60 -start_from top -start_offset 1 ')):
 assert t.count(a)==1
 t=t.replace(a,b)
p.write_bytes(t)
PY
 sed '/^  stage mapped_new /,+1d;/^  wait "\$testpid"/d' implement.sh >wide/implement.sh
fi
grep -qx exit=0 "$prof/stages/mapped_new.status"
mkdir "wide/$prof"
cd "wide/$prof"
for d in synthesis rtl mapped new_mapped; do ln -s "../../$prof/$d" "$d";done
ln -s ../source source
mkdir stages analysis
cp ../../"$prof"/{*.status,build_profile.json,models.list} .
cp ../../"$prof"/stages/mapped_new.* stages/
cp ../../"$prof"/analysis/mapped_groups.json analysis/
cd ..
bash implement.sh "$prof" wait
