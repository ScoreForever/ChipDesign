#!/usr/bin/env bash
# Run the parallel reflow candidate's qualification using its own exports.
set -eu
base=$(cd "$(dirname "$0")" && pwd)
rev=$1
root=$base/$rev
candidate=$root/candidates/${2:-1980_cts_reflow}
result=$root/reflow_result
while [ ! -s "$candidate/artifact_sha256.json" ]; do
  if grep -Eq 'Signal DRC remains|Process antenna violations remain|Clock antenna remains|Missing STAGE_TAPEOUT|Error message:.*(invalid|No legal|not placed|not applicable|while executing)' "$candidate/console.log" "$candidate/controller.log"; then
    printf 'Reflow stopped before export.\n'
    exit 1
  fi
  sleep 20
done
grep -q '^STAGE_TAPEOUT_1980_COMPLETE$' "$candidate/console.log"
mkdir -p "$result/stages"
ln -sfn "$root/source" "$result/source"
ln -sfn "$root/synthesis" "$result/synthesis"
ln -sfn "$candidate" "$result/pnr"
cp -p "$root/stages/synthesis.status" "$result/stages/synthesis.status"
printf 'finished=%s\nreceipt=STAGE_TAPEOUT_1980_COMPLETE and artifact_sha256.json\nexit=0\n' "$(date -Is)" > "$result/stages/pnr.status"
(bash "$base/export_review.sh" "$rev/reflow_result" > "$result/stages/physical_review.log" 2>&1) &
bash "$base/run_design.sh" "$rev/reflow_result"
wait
