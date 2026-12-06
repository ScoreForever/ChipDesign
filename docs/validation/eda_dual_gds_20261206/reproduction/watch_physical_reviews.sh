#!/usr/bin/env bash
set -eu
base=$(cd "$(dirname "$0")" && pwd)
while :; do
  pending=0
  for rev in 23e8438 e0d09ec; do
    root=$base/$rev
    status=$root/stages/physical_review.status
    if [ -e "$status" ]; then continue; fi
    pnr_status=$(tail -n1 "$root/stages/pnr.status" 2>/dev/null || true)
    if [ "$pnr_status" = 'exit=0' ]; then
      printf 'started=%s\n' "$(date -Is)" > "$status"
      rc=0
      bash "$base/export_review.sh" "$rev" > "$root/stages/physical_review.log" 2>&1 || rc=$?
      printf 'finished=%s\nexit=%s\n' "$(date -Is)" "$rc" >> "$status"
    else
      pending=1
    fi
  done
  if [ "$pending" -eq 0 ]; then exit 0; fi
  sleep 20
done
