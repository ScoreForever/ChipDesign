"""Verify a published display GDSII without any EDA dependencies."""
from pathlib import Path
from collections import Counter
from hashlib import sha256
from struct import Struct, unpack_from
import gzip
import json
import sys


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def audit(folder):
    meta = json.loads((folder/"display.json").read_bytes())
    for name in ("default", "decode"):
        item = meta[name]
        file = name+"-display.gds.gz"
        check(item["file"] == file, "unexpected file")
        compressed = (folder/file).read_bytes()
        check(sha256(compressed).hexdigest() == item["sha256"], "gzip hash")
        raw = gzip.decompress(compressed)
        check(sha256(raw).hexdigest() == item["uncompressed_sha256"], "GDSII hash")
        pos = 0
        for kind in [2, 258, 518, 773, 1282, 1542]:
            size, tag = unpack_from(">HH", raw, pos)
            check(tag == kind, "unexpected record")
            payload = raw[pos+4:pos+size]
            if kind == 518:
                check(payload.rstrip(b"\0") == b"PUBLIC_OVERVIEW", "library")
            if kind == 1542:
                check(payload.rstrip(b"\0") == ("DISPLAY_ONLY_"+name.upper()).encode(), "cell name")
            pos += size
        check(raw[-8:] == bytes.fromhex("0004070000040400"), "structure ending")
        body = memoryview(raw)[pos:-8]
        # Only accept anonymous, axis-aligned boundaries on display layers.
        record = Struct(">IIHHII10iI")
        check(record.size == 64 and len(body) == 64*item["rectangle_count"], "record count")
        counts = Counter()
        for start,lt,layer,dt,dtype,xy,x,y,x1,v,u,v1,u1,y1,x2,y2,end in record.iter_unpack(body):
            check((start, lt, dt, dtype, xy, end) ==
                  (0x00040800, 0x00060d02, 6, 0x0e020000, 0x002c1003, 0x00041100), "non-boundary element")
            check(x == x1 == x2 and y == y1 == y2 and v == v1 and u == u1 and
                  -15320 <= x < u <= 1964680 and -15040 <= y < v <= 1964960, "shape or bounds")
            counts[layer] += 1
        check(counts == {**{int(k):v for k,v in item["route_display_rectangles"].items()},
                         120:4,121:4,130:140,140:4,141:4}, "display totals")
        check(set(counts) == {101,102,103,104,105,106,110,120,121,130,140,141}, "layer whitelist")
        print(file, "OK", sum(counts.values()), "rectangles", len(counts), "display layers")


if __name__ == "__main__":
    audit(Path(sys.argv[1]))
