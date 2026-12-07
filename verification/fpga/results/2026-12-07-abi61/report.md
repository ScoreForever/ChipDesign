# ABI 6.1 EGo1 验证记录

**50 MHz 实现与实板功能回归通过。** 七个发布模型 119 次、六个演示场景 80 次推理全部匹配 golden；Rice、跨程序激活驻留和混合 W2 早退通过定向实测。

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

## 实板下载

首次用 Vivado Hardware Manager 下载时，日志在启动 `hw_server` 后中断。续测将板载 `0403:6010` 的接口 A 切换为 WinUSB，经 OpenOCD 以 3 MHz 配置 TCK 下载同一份 50 MHz 位流到 SRAM。TAP 读到 `0x0362D093`，下载后 Artix-7 `STAT=0x40107DFC`，`DONE=1`、`RELEASE_DONE=1`、`CRC_ERROR=0`。[中断日志](evidence/programming/program-interrupted.log) · [OpenOCD 下载日志](evidence/programming/openocd-program.log) · [配置回执](evidence/programming/openocd-program.json)

Windows 记录了 `0x00000139`，参数 1 为 `0xA`，对应内核间接调用保护检查失败。WER 的故障桶为 `0x139_a_GUARD_ICALL_CHECK_FAILURE_ftdibus!FT_Create`。配置线通道 A（`0403:6010`）当时使用 `ftdibus.sys` 2.12.36.20。崩溃时还并行运行了两项 Vivado 实现诊断，增加了资源负载。WER 给出了崩溃栈线索，具体触发机制仍待用转储或驱动复测确认。[Windows 停止码说明](https://learn.microsoft.com/en-us/windows-hardware/drivers/debugger/bug-check-0x139--kernel-security-check-failure)

异常重启损坏了最初拷贝的部分实现证据。报告从 Vivado 暂存目录恢复文件，重新核对 19 个实际构建输入、位流和布线检查点。位流与检查点的哈希均与重启前的记录一致。

## 实板功能回归

外接 FT232H 的 NPU 专用 TAP IDCODE 为 `0x00000001`，TCK 设为 1 MHz。硬件 ABI 寄存器读回 `0x00050000`，扩展能力寄存器 `0x80` 读回 `0x3`，两个位分别表示激活驻留和 Rice 模型装载。以下四程序链逐字节核对中间及最终输出，输出参考取自同一未切分计算图。

| 实板用例 | 模型传输载荷（B） | 激活写入（B） | NPU 周期 |
| --- | ---: | ---: | ---: |
| 8×8，原始镜像，主机重传激活 | 1,332 | 1,152 | 3,533 |
| 8×8，原始镜像，激活驻留 | 1,332 | 128 | 3,533 |
| 8×8，Rice 镜像，主机重传激活 | 1,252 | 1,152 | 3,533 |
| 8×8，Rice 镜像，激活驻留 | 1,252 | 128 | 3,533 |
| 16×16，Rice 镜像，激活驻留 | 1,228 | 512 | 11,807 |

混合 W2 用例使用 ternary 和 signed INT2。提前退出与继续执行均读回正确输出及状态，耗时分别为 168 和 256 个 NPU 周期。[专项板测回执](evidence/board/abi61.json)

`15h/16h` Fast-Stream 实测覆盖 ECG、HAR、MNIST-L、Fashion CNN、KWS-M、KWS-L、GTSRB-L。每个模型运行 1 次冷推理和 16 次 golden 帧推理，共 119 次全部匹配。桌面演示的 MNIST、KWS、ECG、HAR 各 16 帧，人脸和表情各 8 帧，共 80 帧全部匹配。[发布模型结果](evidence/board/models-fast.json) · [演示场景结果](evidence/board/scenes-fast.json)

原主机在一次性上传大模型时可复现 FT232H USB 写超时。重启外接 `0403:6014` 数据适配器后，主机对大镜像先收完配置应答，再分批发送 `15h` 写流并检查完成，最后提交模型。默认每批最多 512 个 32 位字。此修正仅改动主机软件，复测沿用同一位流。测试输入范围为已发布 golden、定向用例及约定接线；物理按键复位、断电恢复、额外 TCK 扫频和完整数据集精度留在各自的验收范围。[实际板测主机源码哈希](evidence/board/tested_host_sources.json)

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

旧版 Windows Icarus 11.0 在当前 RTL 的 `npu_program_core.sv:1143` 编译失败，因此用 XSim 对冻结 RTL 运行上述专项。主机端从传输、INT4、编译器和 FPGA benchmark 五个测试模块选取 66 项，65 项通过，1 项按平台跳过。依赖该 Icarus 的 `test_hardware_add_rtl_bit_exact` 单独记录为工具阻塞。新增的大包分段测试复用 MPSSE TAP 模型，校验有界 USB 写、Rice 镜像和 golden 输出。[XSim 日志](evidence/xsim/)

## 同源 EDA 证据

远程 `eda/dual-gds-20261206` 的 `a2691f0ab28ac17d373ecd1dfc0c4ae4d6169677` 以 `e0d09ec` 为祖先，相对该提交仅新增 EDA 文档、结果与复现脚本。报告记录了同一 ABI 6.1 版图的三角 SDF 后仿、LVS、等价性及扩展 RC 时序。扩展视图最差 setup / hold 为 +0.033 / +0.011 ns，电容、转换时间和 ERC 仍有待处理项。该轮 SDF 使用 `13h/14h` 突发指令，`15h/16h` Fast-Stream 需要 FPGA 实测。[EDA 汇总](https://github.com/ScoreForever/ChipDesign/blob/a2691f0ab28ac17d373ecd1dfc0c4ae4d6169677/docs/validation/eda_dual_gds_20261206/ABI61_TIMING_ANTENNA_ECO.md)

## 复现入口

在仓库根目录运行 `python hardware/fpga/scripts/build_nocpu.py --vivado-root D:/Project/Vivado/2025.2/Vivado --output build/abi61_ego1_50 --jobs 8 --cols 8 --mhz 50 --implement`。在 Windows 上给 `0403:6010` 接口 A 绑定 WinUSB，将已校验的 `fpga_top.bit` 放在 ASCII 路径，再从该路径运行以下 OpenOCD 命令。先确认扫描为 `0x0362D093`，再下载并读取配置状态。

```powershell
$adapter = @('-c','adapter driver ftdi','-c','transport select jtag',
    '-c','ftdi vid_pid 0x0403 0x6010','-c','adapter serial 1234-tul',
    '-c','ftdi channel 0','-c','ftdi layout_init 0x0008 0x000b',
    '-c','adapter speed 3000','-c','reset_config none','-f','cpld/xilinx-xc7.cfg')
openocd @adapter -c init -c 'echo [capture {scan_chain}]' -c shutdown
openocd @adapter -c init -c 'echo [capture {pld load xc7.pld fpga_top.bit}]' `
    -c 'echo [capture {virtex2 read_stat xc7.pld}]' -c shutdown
```

[ABI 6.1 实板入口](../../board/abi61_board_check.py) 执行 Rice 与激活驻留组合及 W2 早退验证。[模型与演示 benchmark](../../../../software/host/run_fpga_final_bench.py) 使用 `--backend mpsse --fast-jtag --tck-mhz-list 1`，分别运行 `--suite models` 和 `--suite scenes`。两入口的 `--sys-clk-mhz` 与最终实现的实际核心时钟一致，`--ftdi-url` 指定 `ftdi://ftdi:232h:210512180081/1`。

PyFtdi 0.57.2 会读取同厂其它产品的 USB 描述符，部分原厂驱动绑定的接口会报 `The device has no langid`。板测启动脚本在当前 Python 进程将 `Ftdi.PRODUCT_IDS` 限为 `{0x0403: {'232h': 0x6014}}`，再进入上述两个入口。
