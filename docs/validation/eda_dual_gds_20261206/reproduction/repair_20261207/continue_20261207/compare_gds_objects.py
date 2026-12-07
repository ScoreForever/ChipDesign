#!/usr/bin/env python3
"""Compare GDSII objects in matching structures, independent of streamout order and dates."""

import argparse
from collections import Counter
import gzip
import hashlib
import json
from pathlib import Path
from struct import Struct


RECORD = Struct(">HBB")
ELEMENT_BEGIN = frozenset((8, 9, 10, 11, 12, 20, 21, 45))


def gds_records(path):
    with path.open("rb") as probe:
        compressed = probe.read(2) == b"\x1f\x8b"
    opener = gzip.open if compressed else open
    carry = b""
    ended = False
    with opener(path, "rb") as source:
        for block in iter(lambda: source.read(8 * 1024 * 1024), b""):
            data = memoryview(carry + block)
            offset = 0
            while not ended and offset + 4 <= len(data):
                length, kind, typ = RECORD.unpack_from(data, offset)
                if length < 4 or length % 2:
                    raise ValueError("Invalid GDS record length")
                end = offset + length
                if end > len(data):
                    break
                yield kind, typ, data[offset:end]
                offset = end
                ended = kind == 4
            if ended:
                if any(data[offset:]):
                    raise ValueError("Unexpected nonzero data after ENDLIB")
                offset = len(data)
            carry = bytes(data[offset:])
    if carry or not ended:
        raise ValueError("Missing or truncated GDS ENDLIB")


def compare_objects(path):
    library_header = []
    structure_header = None
    structure_name = None
    structures = {}
    elements = None
    counts = None
    buffer = None
    lib_begins = 0
    elements_total = 0
    for i, (kind, typ, data) in enumerate(gds_records(path)):
        if i == 0 and (kind, typ, len(data)) != (0, 2, 6):
            raise ValueError("Missing GDS HEADER")
        if buffer is not None:
            if kind in ELEMENT_BEGIN or kind in (1, 4, 5, 7):
                raise ValueError("Unexpected record inside GDS element")
            buffer.extend(data)
            if kind == 17:
                elements.append(hashlib.sha256(buffer).digest())
                elements_total += 1
                buffer = None
        elif kind == 1:
            if typ != 2 or len(data) != 28:
                raise ValueError("Invalid GDS BGNLIB")
            lib_begins += 1
        elif kind == 5:
            if structure_header is not None or typ != 2 or len(data) != 28:
                raise ValueError("Invalid GDS BGNSTR")
            structure_header = []
            elements = []
            counts = Counter()
        elif kind == 6:
            if structure_header is None or structure_name is not None or typ != 6:
                raise ValueError("Invalid GDS STRNAME")
            structure_name = bytes(data[4:]).rstrip(b"\0")
            structure_header.append(bytes(data))
        elif kind in ELEMENT_BEGIN:
            if structure_name is None:
                raise ValueError("GDS element outside named structure")
            buffer = bytearray(data)
            counts[kind] += 1
        elif kind == 7:
            if not structure_name or structure_name in structures or typ != 0 or len(data) != 4:
                raise ValueError("Missing/duplicate GDS structure name or invalid ENDSTR")
            header_sha = hashlib.sha256(b"".join(structure_header)).hexdigest()
            elements_sha = hashlib.sha256(b"".join(sorted(elements))).hexdigest()
            structures[structure_name] = (header_sha, elements_sha, counts)
            structure_name = structure_header = elements = counts = None
        elif kind == 4:
            if typ != 0 or len(data) != 4 or structure_header is not None:
                raise ValueError("Invalid GDS ENDLIB")
        elif structure_header is not None:
            structure_header.append(bytes(data))
        else:
            library_header.append(bytes(data))
    if lib_begins != 1 or not structures:
        raise ValueError("Expected one nonempty GDS library")
    return hashlib.sha256(b"".join(library_header)).hexdigest(), structures, elements_total


def digest(library, structures):
    rows = [(name.hex(), header, elements, sorted(counts.items())) for name, (header, elements, counts) in sorted(structures.items())]
    canonical = json.dumps([library, rows], separators=(",", ":")).encode()
    return hashlib.sha256(canonical).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", type=Path)
    parser.add_argument("second", type=Path)
    parser.add_argument("--show-structures", action="store_true", help="Include changed structure names in protected diagnostics")
    args = parser.parse_args()
    first_library, first, first_objects = compare_objects(args.first)
    second_library, second, second_objects = compare_objects(args.second)
    changed = sorted(name for name in first.keys() & second.keys() if first[name] != second[name])
    result = {
        "equal_except_dates_object_and_structure_order": first_library == second_library and first == second,
        "library_header_matches": first_library == second_library,
        "first_objects": first_objects,
        "second_objects": second_objects,
        "first_structures": len(first),
        "second_structures": len(second),
        "structures_only_first": len(first.keys() - second.keys()),
        "structures_only_second": len(second.keys() - first.keys()),
        "changed_structures": len(changed),
        "first_sha256": digest(first_library, first),
        "second_sha256": digest(second_library, second),
    }
    if args.show_structures:
        result["changed_structure_names"] = [name.decode("ascii", errors="replace") for name in changed]
    print(json.dumps(result, indent=2))
    return 0 if result["equal_except_dates_object_and_structure_order"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
