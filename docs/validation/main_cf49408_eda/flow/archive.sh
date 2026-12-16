#!/usr/bin/env bash
# Run in wide/ (or wide/fixed/) with a fresh, private persistent destination.
set -euo pipefail
umask 077
profile=$1
dest=$2
case "$profile" in default|decode) ;; *) exit 2;; esac
test -d "$profile/pnr/final.enc.dat"
test -s "$profile/analysis/calibre.json"
test -s "$profile/lab5/delivery/final_inputs.sha256"
mkdir -p "$dest"
dest=$(realpath "$dest")
cd "$profile"
if [[ ! -e "$dest/delivery" ]]; then
    cp -R lab5/delivery "$dest/"
fi
cmp lab5/delivery/final_inputs.sha256 "$dest/delivery/final_inputs.sha256"
(cd "$dest/delivery" && sha256sum -c final_inputs.sha256)
pack() {
    local name=$1; shift
    test ! -e "$dest/$name.tar.gz"
    tar -cf - "$@" | gzip -1 > "$name.tar.gz"
    gzip -t "$name.tar.gz"
    cp "$name.tar.gz" "$dest/"
    cmp "$name.tar.gz" "$dest/$name.tar.gz"
    (cd "$dest" && sha256sum "$name.tar.gz" > "$name.tar.gz.sha256")
}
if [[ ${3:-all} != reports ]]; then
    pack final pnr/final.enc.dat pnr/outputs pnr/lab4_exports/*_{ss125_max,ffm40_min}.sdf.gz pnr/lab4_exports/my_soc_top_flat_lvs.v pnr/lab4_exports/my_soc_top_path_adjust.tcl
fi
if [[ ${3:-all} != design ]]; then
    shopt -s nullglob
    pack evidence build_profile.json *.status stages analysis images/*.png \
      lab5/summary lab5_diagnostics.json lab5/work/{ant,drc,wb}/DRC.rep lab5/work/lvs/pr_*/*.{rep,sum,log} \
      pnr/{config.tcl,mmmc*.tcl,*.rpt,*.csv,*.tsv,*.json,console.log,postcts_hold,timing_setup,timing_hold,signoff} \
      pnr/sdf_*/*.{json,log} sequencer_gate/tt25/*.{json,log} sdf/*/*.{json,log} new_mapped/*.json \
      rtl/simulation.log mapped/simulation.log new_mapped/simulation.log
fi
du -sh "$dest"
