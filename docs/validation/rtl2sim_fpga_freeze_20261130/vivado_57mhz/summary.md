# EGo1 build summary

Result: FAILED
Stage: acceptance; last completed stage: write_bitstream
Part: xc7a35tcsg324-1; top: fpga_top; CPU-less JTAG controller and programmable five-operator NPU
Clocking Wizard: 100 MHz input, 57.143 MHz output, locked enabled, reset disabled
Log: vivado.log

Failure: Timing failed: WNS=-2.014 ns, WHS=0.023 ns

## Resources (latest available stage)

| Resource | Used | Available | Utilization (%) |
|---|---:|---:|---:|
| Slice LUTs | 18380 | 20800 | 88.37 |
| Slice Registers | 8332 | 41600 | 20.03 |
| Block RAM Tile | 4 | 50 | 8.00 |
| DSPs | 85 | 90 | 94.44 |
| MMCME2_ADV | 1 | 5 | 20.00 |

## Timing (latest available stage)

WNS: -2.014 ns; TNS: -169.614 ns; WHS: 0.023 ns

## Main SRAM mapping

N/A: CPU-less system uses NPU-local storage; no main SRAM

## Configuration/BRAM DRC

PASS at route: CFGBVS-1, REQP-1839, RBOR-1

## JTAG clock routing

Not applied
