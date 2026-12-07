"""Compare placed DEF instances, counting ordinary filler changes separately."""
import argparse
import json
import re
from pathlib import Path


def placements(path):
    cells = {}
    fillers = 0
    units = None
    active = False
    for line in path.open():
        if line.startswith("UNITS DISTANCE MICRONS "):
            units = int(line.split()[-2])
        if line.startswith("COMPONENTS "):
            active = True
            declared = int(line.split()[1])
        if line.startswith("END COMPONENTS"):
            break
        if active and line.startswith("- "):
            part = line.split()
            name, master = part[1:3]
            if re.fullmatch(r"FILL\d+BWP7T", master):
                fillers += 1
                continue
            point = re.search(r"\+ (?:PLACED|FIXED|COVER) \( (-?\d+) (-?\d+) \) (\w+)", line)
            if not point:
                raise ValueError("Missing position in " + name)
            cells[name] = {"master": master, "xy_um": [int(point[1]) / units, int(point[2]) / units],
                           "orientation": point[3]}
    if not units or len(cells) + fillers != declared:
        raise ValueError("Incomplete DEF component section")
    return cells, fillers


def compare(before, after):
    old, old_fillers = placements(before)
    new, new_fillers = placements(after)
    changed = {k: {"before": old[k], "after": new[k]} for k in sorted(old.keys() & new.keys())
               if old[k] != new[k]}
    return {"ordinary_fillers_before": old_fillers, "ordinary_fillers_after": new_fillers,
            "other_instances_before": len(old), "other_instances_after": len(new),
            "changed_existing_instances": changed,
            "added_instances": {k: new[k] for k in sorted(new.keys() - old.keys())},
            "removed_instances": {k: old[k] for k in sorted(old.keys() - new.keys())}}


def changed_area(comparison, std_lef):
    sizes = {m[1]: float(m[2]) * float(m[3]) for m in
             re.finditer(r"^MACRO (\S+).*?^\s*SIZE ([\d.]+) BY ([\d.]+)",
                         std_lef.read_text(), re.S | re.M)}
    delta = sum(sizes[row["after"]["master"]] - sizes[row["before"]["master"]]
                for row in comparison["changed_existing_instances"].values())
    delta += sum(sizes[row["master"]] for row in comparison["added_instances"].values())
    delta -= sum(sizes[row["master"]] for row in comparison["removed_instances"].values())
    return round(delta, 6)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("before", type=Path)
    cli.add_argument("after", type=Path)
    cli.add_argument("--std-lef", type=Path, help="Measure the area change of non-filler cells")
    args = cli.parse_args()
    result = compare(args.before, args.after)
    if args.std_lef:
        result["changed_nonfiller_footprint_area_delta_um2"] = changed_area(result, args.std_lef)
    print(json.dumps(result, indent=2))
