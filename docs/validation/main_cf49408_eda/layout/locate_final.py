"""Resolve and verify the corresponding final design in the course account."""
from pathlib import Path
from hashlib import sha256
import json
import argparse

HERE = Path(__file__).resolve().parent
ROOT = Path.home()/"chip-fullstack-2026/main_cf49408_20261216/wide/fixed"


def inspect(name):
    summary = json.loads((HERE.parent/"fixed"/name/"calibre.json").read_bytes())
    display = json.loads((HERE/"display.json").read_bytes())[name]
    status = summary["files"]["postDummy.gds"]
    source = ROOT/name/"delivery/postDummy.gds"
    if source.stat().st_size != status["bytes"]:
        raise ValueError("Unexpected GDS size")
    digest = sha256()
    with source.open("rb") as stream:
        for chunk in iter(lambda: stream.read(2**20), b""):
            digest.update(chunk)
    if not digest.hexdigest() == status["sha256"] == display["source_postdummy_sha256"]:
        raise ValueError("Final GDS checksum mismatch")
    print(source)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile",choices=("default","decode"))
    inspect(parser.parse_args().profile)
