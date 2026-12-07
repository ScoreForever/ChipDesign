#!/usr/bin/env bash
set -eu
root=$(cd "$1" && pwd)
status=$root/stages/power.status
printf 'started=%s\n' "$(date -Is)" > "$status"
while [ ! -s "$root/pnr/dual_sdf_summary.json" ]; do
  if grep -Eq '^exit=[1-9][0-9]*$' "$root/stages/dual_sdf.status"; then
    printf 'finished=%s\nexit=1\n' "$(date -Is)" >> "$status"
    exit 1
  fi
  sleep 20
done
rc=0
python3 "$root/source/hardware/asic/week3/measure_power.py" --candidate "$root/pnr" \
    --out-dir "$root/power" --view view_tt25 > "$root/stages/power.log" 2>&1 || rc=$?
printf 'finished=%s\nexit=%s\n' "$(date -Is)" "$rc" >> "$status"
exit "$rc"
