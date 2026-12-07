# ABI 6.1 EGo1 验证记录

**50 MHz 实现通过。实板验证在下载阶段因 Windows 蓝屏中断，合入 `main` 的条件尚未满足。**

2026-12-07，验证基线为 `e0d09ec023737c3d5086fcd2e2f3f324d3ff3c06`。目标为 EGo1 `xc7a35tcsg324-1`，8×8 阵列，`CHIPDESIGN_FPGA_MEM`，关闭波形和逐算子 trace。板载输入时钟 100 MHz，核心目标 50 MHz，专用 TAP 的 TCK 约束和适配器设置均为 1 MHz。

## Vivado 实现

Vivado 2025.2（SW Build 6299465）按生产 filelist 重新综合并完成布线。首次布线 WNS 为 −1.656 ns，关键路径进入 Rice 解码器。生产构建流程执行 `phys_opt_design -directive AggressiveExplore` 和 `route_design -directive Explore` 后通过时序，保留原有时钟、I/O 和 CDC 约束。

| 布线后检查 | 结果 |
| --- | --- |
| 核心时钟 | 50 MHz，周期 20.000 ns |
| Setup WNS / TNS | +0.052 / 0.000 ns，0 个失败端点 |
| Hold WHS / THS | +0.015 / 0.000 ns，0 个失败端点 |
| 资源 | LUT 18,117 / 20,800（87.10%），寄存器 8,285 / 41,600，BRAM tile 4 / 50，DSP 85 / 90 |
| DRC | 位流生成前 0 错误，`CFGBVS-1`、`REQP-1839`、`RBOR-1` 均通过 |
| 专用 TAP CDC | 72 条请求和 37 条响应 bundled-data 路径满足 20 ns 上限，最小余量分别 +17.003、+17.752 ns |

时序符合本轮生产脚本的非负余量验收门限。历史时序恢复任务的 +0.344 ns 余量目标在本镜像上未达到。位流 SHA-256 为 `05358201287ba565edde40a27ed322eed34d2f4a14cf92e04fd9ed05752c0096`，其布线检查点 SHA-256 为 `34506c8743b08ebc6544214694bfefcf78d8cf34114040a03c88755952661a31`。下载前逐项复核了构建输入的 SHA-256。[时序报告](evidence/vivado/route_timing_summary.rpt) · [CDC](evidence/vivado/route_npu_jtag_cdc.tsv) · [构建输入](evidence/vivado/provenance.json) · [50 MHz 位流](evidence/vivado/fpga_top.bit)

## 实板下载与中断

Vivado Hardware Manager 在下载前识别到 `xc7a35t_0` 和 `1234-tulA`，当时 `DONE=0`。正式下载前，脚本校验了暂存位流的哈希。下载日志的最后一条进展是启动 `hw_server`，随后 Windows 重启。没有本轮 `DONE=1`、`CRC_ERROR=0` 或实板推理回执。Rice 与驻留、W2 与早退、七模型及六场景 Fast-Stream 的实板结果均待验证。[中断的下载日志](evidence/programming/program-interrupted.log)

Windows 记录了 `0x00000139`，参数 1 为 `0xA`，对应内核间接调用保护检查失败。WER 的故障桶为 `0x139_a_GUARD_ICALL_CHECK_FAILURE_ftdibus!FT_Create`。配置线通道 A（`0403:6010`）当时使用 `ftdibus.sys` 2.12.36.20。崩溃时还并行运行了两项 Vivado 实现诊断，增加了资源负载。WER 给出了崩溃栈线索，具体触发机制仍待用转储或驱动复测确认。[Windows 停止码说明](https://learn.microsoft.com/en-us/windows-hardware/drivers/debugger/bug-check-0x139--kernel-security-check-failure)

异常重启损坏了最初拷贝的部分实现证据。报告从 Vivado 暂存目录恢复文件，重新核对 19 个实际构建输入、位流和布线检查点。位流与检查点的哈希均与重启前的记录一致。

## RTL 与主机回归

用 Vivado XSim 2025.2 编译生产 filelist 和 `tb_npu_program.sv`，定义 `CHIPDESIGN_FPGA_MEM` 和 `JTAG_TEST`。Rice 与驻留四组合、16×16 链、CSR 规则和 W2 早退均运行至 `PASS program`。驻留用例逐字节检查每个程序的输出，对照同一计算图的未切分整数参考。早退用例检查提前退出、继续执行、状态寄存器和输出。

| 用例 | 程序命令 | 突发扫描 | NPU 周期 |
| --- | ---: | ---: | ---: |
| 8×8，原始镜像，主机重传激活 | 113 | 805 | 3,533 |
| 8×8，原始镜像，激活驻留 | 102 | 553 | 3,533 |
| 8×8，Rice 镜像，主机重传激活 | 113 | 785 | 3,533 |
| 8×8，Rice 镜像，激活驻留 | 102 | 533 | 3,533 |
| 16×16，Rice 镜像，激活驻留 | 102 | 1,199 | 11,807 |
| 驻留 CSR 流程与拒绝规则 | 58 | 0 | — |
| Ternary / signed INT2 与 Early-Exit | 98 | 0 | 168 / 256 |

旧版 Windows Icarus 11.0 在当前 RTL 的 `npu_program_core.sv:1143` 编译失败，因此用 XSim 对冻结 RTL 运行上述专项。主机端从传输、INT4、编译器和 FPGA benchmark 五个测试模块选取 65 项，64 项通过，1 项按平台跳过。依赖该 Icarus 的 `test_hardware_add_rtl_bit_exact` 单独记录为工具阻塞。负向权重范围测试的断言已按实际错误信息修正，与 EDA 预检中的测试补丁一致。[XSim 日志](evidence/xsim/)

## 同源 EDA 证据

远程 `eda/dual-gds-20261206` 的 `a2691f0ab28ac17d373ecd1dfc0c4ae4d6169677` 以 `e0d09ec` 为祖先，相对该提交仅新增 EDA 文档、结果与复现脚本。报告记录了同一 ABI 6.1 版图的三角 SDF 后仿、LVS、等价性及扩展 RC 时序。扩展视图最差 setup / hold 为 +0.033 / +0.011 ns，电容、转换时间和 ERC 仍有待处理项。该轮 SDF 使用 `13h/14h` 突发指令，`15h/16h` Fast-Stream 需要 FPGA 实测。[EDA 汇总](https://github.com/ScoreForever/ChipDesign/blob/a2691f0ab28ac17d373ecd1dfc0c4ae4d6169677/docs/validation/eda_dual_gds_20261206/ABI61_TIMING_ANTENNA_ECO.md)

## 复现入口

在仓库根目录运行 `python hardware/fpga/scripts/build_nocpu.py --vivado-root D:/Project/Vivado/2025.2/Vivado --output build/abi61_ego1_50 --jobs 8 --cols 8 --mhz 50 --implement`。使用 [下载脚本](../../../../scripts/lab6/program_board.tcl) 将布局布线通过的位流下载到 `1234-tulA`，核对 `DONE=1` 和 `CRC_ERROR=0`。NPU 专用 FT232H 为 `0403:6014`，本次序列号 `210512180081`，TAP IDCODE 预期为 `0x00000001`。

[ABI 6.1 实板入口](../../board/abi61_board_check.py) 执行 Rice 与激活驻留组合及 W2 早退验证。[模型与演示 benchmark](../../../../software/host/run_fpga_final_bench.py) 使用 `--backend mpsse --fast-jtag --tck-mhz-list 1`，分别运行 `--suite models` 和 `--suite scenes`。两入口的 `--sys-clk-mhz` 与最终实现的实际核心时钟一致，`--ftdi-url` 指定 `ftdi://ftdi:232h:210512180081/1`。

本机 FPGA 配置线使用 FTDI 原厂驱动。PyFtdi 0.57.2 会读取同厂其它产品的 USB 描述符，遇该配置线会报 `The device has no langid`。板测启动脚本在当前 Python 进程将 `Ftdi.PRODUCT_IDS` 限为 `{0x0403: {'232h': 0x6014}}`，再进入上述两个正常入口。配置线驱动保持原样。
