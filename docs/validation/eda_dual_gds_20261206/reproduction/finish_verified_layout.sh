#!/usr/bin/env bash
# Run validated downstream work while the shared SDF/power slot is busy.
set -eu
root=$(cd "$1" && pwd)
pnr=$(readlink -f "$root/pnr")
src=$root/source/hardware/asic
lab5=$root/lab5
grep -qx 'exit=0' "$root/stages/lab5.status"

run_stage() {
    local name=$1 rc=0
    shift
    local status=$root/stages/$name.status
    if [ -f "$status" ]; then return 0; fi
    printf 'started=%s\n' "$(date -Is)" > "$status"
    "$@" > "$root/stages/$name.log" 2>&1 || rc=$?
    printf 'finished=%s\nexit=%s\n' "$(date -Is)" "$rc" >> "$status"
    return "$rc"
}

run_stage sta_lec python3 "$src/optimize/signoff.py" --candidate "$pnr" --checks sta lec &
signoff=$!
run_stage package python3 "$src/week3/package_lab5_delivery.py" --pnr-dir "$pnr" --lab5-dir "$lab5" --delivery-dir "$root/delivery" || true
run_stage lab5_images python3 "$src/week3/render_lab5_views.py" --cand-dir "$pnr" --lab5-dir "$lab5" --out-dir "$root/images" || true
wait "$signoff"
