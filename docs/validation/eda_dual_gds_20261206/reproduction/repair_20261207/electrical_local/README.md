# ABI 6.1 局部电气修复复跑

输入为课程服务器上已修复引脚接入的布局数据库 `repair_20261207/continue_20261207/timing_pin_local/pin_access.enc.dat`。它对应 RTL 提交 `e0d09ec`。以下工作目录相对 `repair_20261207/electrical_local/`。复跑可在独立课程实验树中保留这些相对目录，沿用该版的 `config.tcl`、`prects_cells.json` 和上一级的 [填充程序](../qualify_eco_20261207.tcl)。所有路径型环境变量均使用绝对路径。

| 工作目录 | Innovus 输入及运行参数 | 输出 |
|---|---|---|
| `slew/variant_data` | `sram_slew_eco.tcl`，`SLEW_INPUT` 指向起点，`SLEW_TARGETS` 指向 `data_targets.tcllist` | `slew_native.enc.dat` |
| `root/combined_9` | 复制 `inverters.txt` 为本目录的 `targets`，用 `ECO_INPUT` 指向上步输出，设置 `ROUTE=yes`、`INVERTER_NATIVE_ONLY=1`，运行 `inverter_eco.tcl` | `matched.enc.dat` |
| `root/combined_10` | `ECO_INPUT` 指向上步输出，运行 `merge_cap_buffer.tcl` | `cap_buf_size.enc.dat` |
| `cap/combined_12` | 运行 `combined_12.tcl`，脚本按相对路径读取上步数据库，验证原来的 17 个负载 | `cap_fa_pair_flip.enc.dat` 与 `native.ok` |
| `cap/filled_12` | 复制本版配置与面积统计，用 `ECO_INPUT` 指向上步输出，设 `ECO_INSERT_FILLERS=1`，`ECO_FIX_HOLD`、`ECO_REPAIR_PREFILL` 和 `ECO_PRESERVE_FILL` 均为 `0`。运行 `filled_12.tcl` | `fill_candidate.enc.dat`、原生物理报告及 `all_setup/`、`all_hold/` 的 6+6 视图 |

用 `python3 read_electrical.py <分析目录>` 可复核各视图 WNS、TNS、违规端点和电气检查。脚本会核对逐网、逐引脚的结果与 Innovus 汇总计数。用 `python3 compare_placement.py <原版DEF> <新版DEF>` 可检查被替换、添加和删除的实例及其位置。两份 DEF 均需使用正式导出的完整文件。

后段从同一填充数据库导出 Lab 4 网表、寄生参数、分角 SDF 和 GDS，运行 Lab 5、Formality、PrimeTime 和 Xcelium。签核入口保留了两份候选比对所用的选择文件及内存调度。门级检查的逐项计数可用 `signoff_receipt.py <候选目录> <run_combined_tt25.py>` 从仿真及 LVS 原始记录提取。[后段签核入口](finalize_filled.sh) · [电气修复报告](../../../ABI61_ELECTRICAL_ECO.md)
