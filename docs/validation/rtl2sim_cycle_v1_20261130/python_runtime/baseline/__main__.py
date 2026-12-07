import argparse
import json
from pathlib import Path

from npu_program import Package
from . import simulate,simulate_baseline

parser = argparse.ArgumentParser(description='RTL2Sim: normalized-start cycle model or Iteration 0 baseline')
parser.add_argument('package', type=Path)
parser.add_argument('--memory', choices=('fpga_mem', 'ra1shd', 'behavioral'), default='fpga_mem')
parser.add_argument('--engine', choices=('cycle','baseline'), default='cycle')
args = parser.parse_args()
run=simulate if args.engine=='cycle' else simulate_baseline
print(json.dumps(run(Package.load(args.package), memory=args.memory), indent=2))
