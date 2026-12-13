# EGo1 片上命令定序器验证 · 2026-12-13

**50 MHz 时序和实板功能回归通过。** 七个发布模型的 112 帧均能由定序器完成输入、启动、等待和确认，再切回原接口重放相同输入，两次输出都匹配 golden。在本次 1 MHz TCK 的单帧测试中，定序器方式的主机耗时中位数为原接口的 1.95–3.64 倍。已有演示仍使用原接口。

合并提交 `e9e3381` 的父提交为 `a78c3e4` 和 `8210be2`。主机修正和板测脚本提交为 `82e9175`。试合并期间完成构建与板测，提交后复跑定序器、ABI、发布模型与演示套件。20 项构建输入的 SHA-256 与最终工作树逐项一致。[构建记录](evidence/build.json) · [实测位流](evidence/fpga_top.bit)

## 定序器实测

板载 FT2232 通道 A 经 OpenOCD 以 3 MHz 下载到 SRAM。配置 TAP 为 `0x0362d093`，STAT 为 `0x40107dfc`，DONE 和 RELEASE_DONE 均为 1，CRC_ERROR 为 0。[下载记录](evidence/program.log) · [配置回执](evidence/program.json)

外接 FT232H 以 MPSSE Fast-Stream 访问 NPU，TCK 为 1 MHz。定序器签名寄存器 `0x3f000` 返回 `0x53455101`。ABI 读回 `0x00050000`，扩展功能位为 `0x3`。[板测脚本](../../board/sequencer_board_check.py) · [逐帧数据与故障状态](evidence/sequencer.json)

- **四程序驻留链**使用与 JTAG 前仿相同的[向量](evidence/vector.json)。原始镜像 514 字、Rice 镜像 494 字，分别用单字和突发方式填充 FIFO。四次均完成四个任务，已消耗字数、启动和完成计数正确，均读回五个 INT32 输出 `[-28, 17, 25, -14, 1]`。
- **故障处理**覆盖无对应 START 的 WAIT、缺少后续地址、无模型时 START、START 后执行超时。实测错误码依次为 8、10、5、10。最后一个用例核对了 START 已被接收、WAIT 传播下游故障以及复位恢复。
- **接口切换**使用原接口每个模型装载一次，随后每帧先提交包含输入数据的脚本，检查终态及任务计数，再通过原接口重放同一帧。期间不重新装载模型。两条路径各 112/112 逐字节匹配。

| 模型 | 每帧脚本字数 | 定序器中位数 ms | 切回原接口中位数 ms |
| --- | ---: | ---: | ---: |
| ECG | 32 | 7.805 | 3.993 |
| HAR | 160 | 26.677 | 8.236 |
| MNIST-L | 114 | 21.038 | 7.207 |
| Fashion CNN | 114 | 21.139 | 7.310 |
| KWS-M | 78 | 16.738 | 7.008 |
| KWS-L | 78 | 17.157 | 6.974 |
| GTSRB-L | 528 | 86.123 | 23.631 |

每个模型 16 帧。定序器计时包括提交、等待、清理与读出，排除额外的验证读数和脚本构造。原接口计时为 `Npu.infer`。两者均排除装载模型，均含主机及 USB 时间。顺序固定，切回原接口时可能需要重读缓存的输入输出信息。定序器 FIFO 只有 8 字，输入随脚本上传时需要反复读取空位、分批补充。该对照只覆盖这种调用方式，不能推断所有多程序链的性能。

## FPGA 实现

Vivado 2025.2 从合并后的生产 filelist 全量构建，目标为 `xc7a35tcsg324-1`，8×8 阵列。首次布线估算 WNS 为 −1.399 ns，生产脚本执行 AggressiveExplore 物理优化及 Explore 重布线后通过，未放宽时钟与 CDC 约束。

| 检查 | 结果 |
| --- | --- |
| [布线后时序](evidence/route_timing_summary.rpt) | 周期 20 ns，WNS +0.099 ns，WHS +0.041 ns，TNS 和 THS 均为 0 |
| [分层资源](evidence/route_utilization_hierarchical.rpt) | 整机 LUT 18,441/20,800，FF 8,470/41,600，BRAM 4/50，DSP 85/90。定序器占 279 LUT、186 FF，未用 BRAM 和 DSP |
| [DRC](evidence/route_drc.rpt) | 0 错误，159 条 DSP 流水线相关警告。[BRAM 专项](evidence/route_bram_guard.rpt)通过 |
| [CDC](evidence/route_cdc.rpt) | 无 Critical，109 条 CDC-15 警告。[专用 TAP 检查](evidence/route_npu_jtag_cdc.tsv)覆盖请求 72 条和响应 37 条，最小余量 +17.908 和 +18.349 ns。[引脚时序](evidence/jtag_io.tsv)通过 |

## 兼容性与复测

- [ABI 专项](evidence/abi61_final.json)覆盖 Rice、驻留、混合 W2 和早退。[七模型常规套件](evidence/models.json)每模型 1 次冷推理加 16 次热推理，119/119 通过。[六个演示场景](evidence/scenes.json)预存输入 80/80 通过。上述样本有重叠，结果表示与 golden 一致，未测数据集准确率或实时外设。
- 初次补跑旧版分块测试时，主机在合并上传模型的 USB 写操作中超时。复位外接适配器后，主机改用含寄存器扫描、轮询和提交的完整编码长度限制合并上传，超过 1,024 B 时先收配置回复再分批传输。新用例检查边界和输出。该限制是针对本机的保守设置，超时根因未完全确定。
- 修正后连续三轮无适配器复位。[分块第一轮](evidence/s2r1.json)、[第二轮](evidence/s2r2.json)、[第三轮](evidence/s2r3.json)共 36/36 通过。[装载第一轮](evidence/ricer1.json)、[第二轮](evidence/ricer2.json)、[第三轮](evidence/ricer3.json)共 672/672 通过。分块用例仅覆盖定向残差块。
- [主机回归](evidence/host.log)通过 65 项。[XSim 日志摘录](evidence/xsim.log)覆盖定序器单元、JTAG 引脚六阶段和三组硬件 Add 向量。引脚仿真执行 413 条命令，传输 1,119 个连续数据字。物理复位场景仅在仿真中验证。

## 复现

在仓库根目录用以下命令构建，再按[上板流程](../2026-12-07-abi61/report.md)配置本次位流。下载前检查本次构建的摘要、时序及哈希。板测需已连接外部 FT232H，按实际设备指定 URL。实测 Windows 环境将 PyFtdi 的枚举范围限制到 `0403:6014`，以避开板载同厂设备。

```powershell
python hardware/fpga/scripts/build_nocpu.py --vivado-root D:/Project/Vivado/2025.2/Vivado --output build/seq_repeat --jobs 8 --cols 8 --mhz 50 --implement
python verification/fpga/board/sequencer_board_check.py --ftdi-url ftdi://ftdi:232h:210512180081/1 --output build/seq_repeat/board.json
```
