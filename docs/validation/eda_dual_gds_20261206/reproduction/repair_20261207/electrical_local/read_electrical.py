"""Summarize matched Innovus timing tables and the named violating nets."""
import argparse
import gzip
import json
import re
from pathlib import Path


def report(directory, pattern):
    path, = directory.glob(pattern)
    with gzip.open(path, "rt") as stream:
        return stream.read()


def parse_views(table):
    rows = {}
    lines = table.splitlines()
    for number, line in enumerate(lines):
        if line.startswith("|view_"):
            name = line.split("|")[1].strip()
            wns, tns, violations = (
                lines[number + offset].split("|")[2].strip() for offset in range(3)
            )
            rows[name] = {"wns_ns": float(wns), "tns_ns": float(tns),
                          "violating_endpoints": int(violations)}
    if len(rows) != 6:
        raise ValueError("Expected six simultaneously active views")
    return rows


def violating_nets(text, kind):
    nets = {}
    for line in text.splitlines():
        if not line.strip() or line.startswith(("#", "*info:")):
            continue
        if not line[0].isspace():
            net = line.strip()
            nets[net] = {}
            continue
        pin, limit, actual, slack, *_ = line.split()
        if kind == "tran":
            values = [float(value.rstrip("rf")) for value in slack.split("/")]
            slack = min(values)
        nets[net][pin] = {"margin": float(slack), "limit": limit, "actual": actual}
    return nets


def collect(directory):
    setup = directory / "all_setup"
    summary = report(setup, "*.summary.gz")
    data = {"setup": parse_views(summary),
            "hold": parse_views(report(directory / "all_hold", "*.summary.gz"))}
    for kind in ("cap", "tran"):
        key = "max_" + kind
        counts = re.search(r"\|\s+" + key + r"\s+\|\s*(\d+)\s+\((\d+)\)\s*\|\s*([-\d.]+)", summary)
        nets = violating_nets(report(setup, "*." + kind + ".gz"), kind)
        if len(nets) != int(counts[1]) or sum(map(len, nets.values())) != int(counts[2]):
            raise ValueError("Detailed violation report disagrees with timing summary for " + key)
        data[key] = {"violating_nets": int(counts[1]), "violating_pins": int(counts[2]),
                     "worst_margin": float(counts[3]),
                     "worst_margin_by_net": {net: min(pin["margin"] for pin in pins.values())
                                             for net, pins in nets.items()}}
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("analysis_directory", type=Path)
    args = parser.parse_args()
    print(json.dumps(collect(args.analysis_directory), indent=2))
