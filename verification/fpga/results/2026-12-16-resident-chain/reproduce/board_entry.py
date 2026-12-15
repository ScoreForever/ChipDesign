import runpy
import sys
from pathlib import Path

from pyftdi.ftdi import Ftdi

ROOT = Path.cwd()
Ftdi.PRODUCT_IDS = {0x0403: {"232h": 0x6014}}
sys.path[:0] = [str(ROOT / "software/host"), str(ROOT)]
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
