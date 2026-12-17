"""Make two flat GDSII *display maps* from aggregate project routing.

Run from wide/ on the course node, with a fresh folder as the only argument.
No device geometry, GDS cell, foundry layer, via, text or reference is copied.
Only the public die size, macro/IO bounding boxes and a one-micron bitmap
of anonymous route occupancy are used to create the illustration.
"""
from pathlib import Path
from datetime import datetime
import hashlib
import gzip
import json
import re
import sys
import io

import gdspy
import numpy as np

PITCH = 1.0
TIME = datetime(2026, 12, 17)
PALETTE = {
    101: ("Route occupancy 1", "#637B9D"),
    102: ("Route occupancy 2", "#326491"),
    103: ("Route occupancy 3", "#00ACB8"),
    104: ("Route occupancy 4", "#CF6641"),
    105: ("Route occupancy 5", "#EFAC53"),
    106: ("Route occupancy 6", "#FFE5AB"),
    110: ("Power grid overview", "#8B75BC"),
    120: ("Bank 0 outline", "#F2E8BE"),
    121: ("Bank 1 outline", "#FCBF74"),
    130: ("IO positions", "#A4D2E8"),
    140: ("Die boundary", "#A7B8D2"),
    141: ("Seal outer boundary", "#EDF6FF")
}


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(2**20), b""):
            h.update(block)
    return h.hexdigest()


def rect(cell, layer, x0, y0, x1, y1):
    if not x0 < x1 or not y0 < y1:
        raise ValueError("Bad rectangle")
    cell.add(gdspy.Rectangle((x0, y0), (x1, y1), layer=layer))


def outline(cell, layer, box, w):
    x, y, u, v = box
    rect(cell, layer, x, y, u, y+w)
    rect(cell, layer, x, v-w, u, v)
    rect(cell, layer, x, y+w, x+w, v-w)
    rect(cell, layer, u-w, y+w, u, v-w)


def routes(path, die):
    # No net identity, per-net geometry or cell hierarchy passes this boundary.
    route = re.compile(r"^\s*(?:\+\s+ROUTED|NEW)\s+METAL([1-6])\b")
    points = re.compile(r"\(\s*(\d+|\*)\s+(\d+|\*)(?:\s+\d+)?\s*\)")
    mode = None
    nx, ny = [int(np.ceil(v/PITCH)) for v in die[2:]]
    occ = np.zeros((7, ny, nx), dtype=np.uint8)
    with path.open() as f:
        for line in f:
            if line.startswith("UNITS DISTANCE MICRONS "):
                units = int(line.split()[3])
            elif line.startswith(("NETS ", "SPECIALNETS ")):
                mode = line.split()[0]
            elif line.startswith(("END NETS", "END SPECIALNETS")):
                mode = None
            if not mode:
                continue
            match = route.match(line)
            if not match:
                continue
            if mode == "SPECIALNETS" and not any(t in line for t in ("SHAPE STRIPE", "SHAPE RING")):
                continue
            layer = int(match[1])-1 if mode == "NETS" else 6
            prev = None
            for a, b in points.findall(line.partition(" RECT ")[0]):
                if prev is None and "*" in (a, b):
                    break
                x = prev[0] if a == "*" else int(a)/(units*PITCH)
                y = prev[1] if b == "*" else int(b)/(units*PITCH)
                if prev is not None and (x == prev[0] or y == prev[1]):
                    x0, x1 = sorted((int(x), int(prev[0])))
                    y0, y1 = sorted((int(y), int(prev[1])))
                    occ[layer, y0:y1+1, x0:x1+1] = 1
                prev = (x, y)
    return occ


def draw_bitmap(cell, layer, image):
    # Merge contiguous occupied squares into runs. The separation between
    # runs is deliberately artificial so one can see the lower display layers.
    transposed = layer in (102, 104, 106)
    if transposed:
        image = image.T
    n = 0
    for y, row in enumerate(image):
        changes = np.flatnonzero(np.diff(row, prepend=0, append=0)).reshape(-1, 2)
        for left, right in changes:
            box = (left+0.05, y+0.25, right-0.05, y+0.75)
            if transposed:
                box = (box[1], box[0], box[3], box[2])
            rect(cell, layer, *(v*PITCH for v in box))
            n += 1
    return n


def export(profile, out):
    root = Path("fixed") / profile
    p = root / "pnr"
    d = json.loads((root/"analysis/calibre.json").read_bytes())
    final = root/"lab5/delivery/postDummy.gds"
    if digest(final) != d["files"]["postDummy.gds"]["sha256"]:
        raise ValueError("Wrong final source")
    if digest(p/"outputs/routed.def") != d["export_sha256"]["outputs/routed.def"]:
        raise ValueError("Wrong route source")
    lib = gdspy.GdsLibrary(name="PUBLIC_OVERVIEW", unit=1e-6, precision=1e-9)
    cell = lib.new_cell("DISPLAY_ONLY_"+profile.upper())
    die = d["raw_die_bbox_um"]
    outer = d["actual_postdummy_bbox_um"]
    outline(cell, 140, die, 2)
    outline(cell, 141, outer, 4)
    banks = set()
    for line in (p/"final_cells.tsv").read_text().splitlines():
        fields = line.split("\t")
        if fields[2] == "macro":
            bank = int(re.search(r"g_bank\[(\d+)\]", fields[0])[1])
            outline(cell, 120+bank, list(map(float, fields[3:7])), 5)
            banks.add(bank)
    io_count = 0
    for line in (p/"io_geometry.tsv").read_text().splitlines():
        if line.startswith("i_pad_"):
            outline(cell, 130, list(map(float, line.split()[3:7])), 3)
            io_count += 1
    if banks != {0, 1} or io_count != 35:
        raise ValueError("Unexpected floorplan")
    occupancy = routes(p/"outputs/routed.def", die)
    counts = {}
    for layer, bitmap in zip([101,102,103,104,105,106,110], occupancy):
        counts[layer] = draw_bitmap(cell, layer, bitmap)
    buf = io.BytesIO()
    lib.write_gds(buf, timestamp=TIME)
    raw = buf.getvalue()
    name = profile+"-display.gds.gz"
    target = out/name
    with target.open("xb") as stream:
        with gzip.GzipFile(filename="", mode="wb", fileobj=stream, compresslevel=6, mtime=0) as z:
            z.write(raw)
    return dict(file=name, top=cell.name, grid_um=PITCH, io_outlines=io_count, banks=len(banks),
                sha256=digest(target), uncompressed_sha256=hashlib.sha256(raw).hexdigest(),
                source_postdummy_sha256=digest(final), outline_um=outer,
                route_display_rectangles=counts, rectangle_count=len(cell.polygons))


def main():
    out = Path(sys.argv[1])
    out.mkdir()
    props = ['<?xml version="1.0" encoding="utf-8"?>', '<layer-properties>']
    for layer, (name, color) in PALETTE.items():
        props.extend(["  <properties>", f"    <frame-color>{color}</frame-color>",
                      f"    <fill-color>{color}</fill-color>", "    <dither-pattern>I0</dither-pattern>",
                      "    <visible>true</visible>", f"    <name>{name}</name>",
                      f"    <source>{layer}/0@1</source>", "  </properties>"])
    props.append("</layer-properties>")
    (out/"display.lyp").write_text("\n".join(props)+"\n")
    result = {p: export(p, out) for p in ("default", "decode")}
    (out/"display.json").write_text(json.dumps(result, indent=2)+"\n")


if __name__ == "__main__":
    main()
