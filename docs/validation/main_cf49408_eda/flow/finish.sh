#!/usr/bin/env bash
# Work in the base or ECO run root after starting post.sh.
set -euo pipefail
profile=$1
dest=$2
wait_for() {
 local stage=$1
 for ((i=0;i<600;i++));do
  if grep -qs '^exit=' "$profile/stages/$stage.status";then
     cat "$profile/stages/$stage.status"
     return 0
  fi
  sleep 20
 done
 echo "Stage with no exit code: $stage"
 return 1
}
wait_for lab5
test -e "$profile/lab5_diagnostics.json"
if ! test -f "$profile/analysis/8_lab5_sealring_corner.png";then python3 flow/physical.py "$profile";fi
if test -e "$profile/lab5/delivery/final_inputs.sha256" && ! test -e "$dest/final.tar.gz";then
  bash flow/archive.sh "$profile" "$dest" design
fi
for tag in images legacy fifo tt25 ss125 ffm40;do wait_for "$tag";done
python3 - "$profile" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0,str(Path("flow").resolve()))
from collect import collect
from review import review
collect(Path.cwd(),sys.argv[1])
review(sys.argv[1])
PY
cp "$profile/analysis/checkpoints.json" "publish/$profile/"
if test -e "$profile/lab5/delivery/final_inputs.sha256" && ! test -e "$dest/evidence.tar.gz";then
  bash flow/archive.sh "$profile" "$dest" reports
fi
date -Is
echo FINISHED_ARCHIVE
