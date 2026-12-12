# 2026-12-12 EGo1 合并验证

**50 MHz 实板回归通过。** 7 个发布模型全部 119 次推理、6 个演示场景全部 80 帧均与仓库 golden 一致。另用三轮原始与 Rice 装载对照检查模型传输，使用独立的残差块测试覆盖新增的 `s2_b0` 调度。现有模型与演示套件部分重叠，以下计数分别报告。

本地 `main` 从 `2d10caa` 快进到 `origin/main` 的 `d2dc802`，再合入 `origin/feat/abi61-resident-activations` 的 `c8d1074`，得到 `b1432bf`。实板排查后将主机上传修正单独提交为 `91a85ad`，最终回归使用该版本。[版本、哈希与首次错误](evidence/verification.json)

## 实现与配置

两条分支新增熵感知 QAT 训练及验证逻辑、激活分块调度和基准脚本，未改动 FPGA RTL 及约束。逐项核对 [原始构建清单](../2026-12-07-abi61/evidence/vivado/provenance.json) 的 19 项输入及布线检查点 SHA-256 后，用 Vivado 2025.2 打开原始 `route.dcp`，重新检查时序、DRC、CDC 和 I/O，并生成位流。本次复用已布线设计，未重新综合或布局布线。新位流与[归档位流](../2026-12-07-abi61/evidence/vivado/fpga_top.bit)仅日期、时间字段不同，从偏移 120 起的配置数据逐字节相同。

| 检查 | 结果 |
| --- | --- |
| [布线](evidence/route_status.rpt) | xc7a35tcsg324-1，28,492 / 28,492 条网络布线完成，0 个布线错误 |
| [时序](evidence/route_timing_summary.rpt) | 核心 50 MHz，WNS +0.052 ns，WHS +0.015 ns，TNS、THS 均为 0，余量较小 |
| [资源](evidence/route_utilization.rpt) | LUT 18,117 / 20,800，寄存器 8,285 / 41,600，BRAM 4 / 50，DSP 85 / 90 |
| [DRC](evidence/route_drc.rpt) | 0 错误，159 条 DSP 流水线相关警告 |
| [CDC](evidence/route_cdc.rpt) | 109 条 CDC-15 警告。[专用 TAP 约束检查](evidence/route_npu_jtag_cdc.tsv)覆盖 72 条请求和 37 条响应路径，20 ns 限制下最小余量分别为 +17.003、+17.752 ns |

通过 OpenOCD 从板载 FT2232 通道 A 以 3 MHz 配置 SRAM，未写 Flash。[配置日志](evidence/program.log)与[回执](evidence/program.json)记录了配置 TAP `0x0362D093`，STAT `0x40107DFC`，DONE 和 RELEASE_DONE 均为 1，CRC_ERROR 为 0。回执的 source_commit 指原始硬件提交。外接 FT232H 使用 MPSSE、TCK 1 MHz，NPU TAP IDCODE 为 1，ABI 寄存器为 `0x00050000`，扩展功能位为 `0x3`。

## 已有模型与演示场景

[发布模型](evidence/models.json)逐型号做 1 次冷推理和 16 次热推理。表中延迟是热推理的主机墙钟中位数，含通信，不含加载模型。载荷取自独立的[装载对照](evidence/rice_run1.json)，只计模型数据。

| 模型 | 输出一致 | 热推理中位数 ms | 原始 B | Rice 自动 B |
| --- | ---: | ---: | ---: | ---: |
| ECG | 17/17 | 2.888 | 3,908 | 3,512 |
| HAR | 17/17 | 7.450 | 4,216 | 3,928 |
| MNIST-L | 17/17 | 6.352 | 4,688 | 4,480 |
| Fashion CNN | 17/17 | 6.406 | 8,104 | 7,848 |
| KWS-M | 17/17 | 6.073 | 7,632 | 7,156 |
| KWS-L | 17/17 | 6.120 | 7,896 | 7,412 |
| GTSRB-L | 17/17 | 23.206 | 7,736 | 7,432 |

七个模型各加载一次，模型载荷合计从 44,180 B 降到 41,768 B，减少 5.46%。三轮对照均在两种装载方式下各跑 16 帧，合计 672/672 次正确。[第二轮](evidence/rice_run2.json) · [第三轮](evidence/rice_run3.json)

[演示场景](evidence/scenes.json)使用预存输入。MNIST、KWS、ECG、HAR 各 16/16，人脸与表情各 8/8。结果衡量输出一致性，未测摄像头、麦克风或分类准确率。

## 激活驻留与分块

[ABI 专项](evidence/abi61_final.json)中，8×8 四程序链的原始与 Rice 装载、主机重传与驻留四种组合均通过。激活写入从 1,152 B 降到 128 B，四组均为 3,533 个 NPU 周期。16×16 驻留链也通过。混合 W2 提前退出和继续执行分别为 168 和 256 周期。

另用[定向测试](evidence/check_s2.py)构造一个 INT4 残差块，固定种子 61212，使用随机输入、分块边界附近的非零输入和行号图案。32×32×16 输入经步长 2 的投影，输出分为前 6 行和后 10 行。每种输入分别用新旧调度和原始、Rice 自动两种装载方式运行。逐元素对照未切分的整数参考，每次核对 4,096 B 输出。三轮 36/36 全部通过。[第一轮](evidence/s2_run1.json) · [第二轮](evidence/s2_run2.json) · [第三轮](evidence/s2_run3.json)

| 每次执行该块 | 旧调度 | 新调度 |
| --- | ---: | ---: |
| 作业数 | 4 | 5 |
| 主机写激活 B | 12,288 | 8,192 |
| 主机读激活 B | 8,192 | 4,096 |
| Rice 自动模型载荷 B | 9,064 | 9,412 |
| Rice 自动总载荷 B | 29,544 | 21,700 |

按实际调用的读写长度统计，分块省去 8,192 B 激活往返，模型载荷增加 348 B，净减少 7,844 B。数字不包含 JTAG 控制与 USB 开销。缺少原始 ResNet-20 计划、样本和 QAT 权重，本次没有测该整网的精度、耗时或训练得到的各 λ 点。

## 传输问题及复测

首次跑到 HAR 时 USB 超时，复位外接 FT232H 数据管道后重跑成功，定向测试又在合并上传时超时。新增主机回归用例复现 HAR 3,928 B 的镜像连同命令一次写入 4,469 B，超过原测试的 4,096 B 限制。该观察不能单独确定 USB 故障根因。

`91a85ad` 将合并上传阈值从两批改为一批（默认 512 个 32 位字）。超出阈值时先收配置应答，再分批写入、检查并提交。没有自动重试状态不明的命令。默认参数下连续三轮装载及分块对照均通过，期间未复位适配器。之后再次完成 ABI 专项、发布模型及演示回归。上述结果仅覆盖本次运行时长及接线。

[59 项主机测试](evidence/host.log)通过。Windows Icarus 无法编译 `npu_program_core.sv:1143`，另用 [Vivado XSim 适配脚本](evidence/xsim_add.py)执行原硬件 Add 测试，定义 `CHIPDESIGN_FPGA_MEM`，三组均通过，每组核对 80 个写事件。[向量一](evidence/add_1.log) · [向量二](evidence/add_2.log) · [向量三](evidence/add_3.log)

## 复测入口

在仓库根目录运行。先将本次板测脚本复制到新的构建目录，脚本会把复测结果写到同目录。板测使用上文位流和本次 FT232H 序列号，依赖 PyFtdi、PyUSB、libusb 和 NumPy。

```powershell
$out = New-Item -ItemType Directory -Path build/ego1_repeat
Copy-Item verification/fpga/results/2026-12-12-ego1/evidence/*.py -Destination $out.FullName
python build/ego1_repeat/rice_matrix.py
python build/ego1_repeat/check_s2.py --board
python build/ego1_repeat/xsim_add.py
```

常规回归使用 [ABI 专项入口](../../board/abi61_board_check.py) 和 [模型基准入口](../../../../software/host/run_fpga_final_bench.py)。参数为 `--backend mpsse --fast-jtag --sys-clk-mhz 50 --tck-mhz-list 1`，分别选 `--suite models` 和 `--suite scenes`。本机 PyFtdi 枚举限制为外接 `0403:6014`，具体配置见[装载脚本](evidence/rice_matrix.py)。
