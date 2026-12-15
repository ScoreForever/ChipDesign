# EGo1 驻留整链与高速 JTAG 验证 · 2026-12-16

**通过。** 从 `db0ebe8f24aeeaf909c3f4d3ae8c988c5a338d44` 全量实现位流，并在同一块 EGo1 完成 50 MHz 系统、最高 7.5 MHz NPU JTAG 的实板验证。1 MHz 和 7.5 MHz 各运行 119 次发布模型推理和 80 次演示推理，输出全部与 golden 逐字节一致。合并基线为 `335ab61fb108726628b5189793753a1ed4102c6f`。

## FPGA 实现与下载

| 项目 | 结果 |
| --- | --- |
| 构建 | Vivado 2025.2，`xc7a35tcsg324-1`，8×8 阵列，系统周期 20.000 ns，高速档 TCK 约束周期 132.000 ns |
| 布线后时序 | WNS +0.323 ns，WHS +0.024 ns，TNS 和 THS 均为 0，建立和保持失败端点均为 0 |
| 布线后资源 | LUT 19,511/20,800，寄存器 9,066/41,600，BRAM 13/50，DSP 85/90 |
| DRC 与 CDC | 0 项 DRC 错误，159 项 DSP 流水线警告，BRAM 与配置 DRC 专项通过。109 项有界握手载荷 CDC-15 警告，无 Critical CDC |
| JTAG 时序 | 72 条请求和 37 条响应跨域载荷的最小余量分别为 +18.321 ns 和 +18.547 ns。TDI、TMS 和 TDO 最小建立余量分别为 +31.683、+27.985 和 +11.810 ns，保持检查全部通过 |
| 配置 | OpenOCD 以 3 MHz 经板载 FT2232H 下载至 SRAM。FPGA IDCODE `0x0362d093`，STAT `0x40107dfc`，DONE 和 RELEASE_DONE 为 1，CRC_ERROR 为 0 |

[实现摘要](evidence/build_summary.md) · [布线后时序](evidence/route_timing_summary.rpt) · [资源](evidence/route_utilization_hierarchical.rpt) · [DRC](evidence/route_drc.rpt) · [BRAM 检查](evidence/route_bram_guard.rpt) · [CDC](evidence/route_npu_jtag_cdc.tsv) · [JTAG 引脚检查](evidence/jtag_io.tsv)

[实测位流](evidence/fpga_top.bit) SHA-256 为 `0f031854495a0ff5eb764aaf73f5a8c6526cbe0ab8c7d86a1d0771890d8d1f9c`。下载前逐项复核了 23 项 Vivado 输入，以及临时目录中的待下载位流。 归档文本以 LF 换行计算哈希，位流和实测源码按原始字节校验。[构建来源](evidence/provenance.json) · [配置回执](evidence/program.json) · [下载日志](evidence/program.log) · [实测文件与源码哈希](evidence/identity.json)

## 实板功能

- **兼容性**。外接 FT232H 的 NPU TAP 分别运行在 1 MHz 和 7.5 MHz。每档七个发布模型各运行一次冷推理和 16 次热推理，共 119/119；六个演示场景共 80/80。样例有重叠。另在 1 MHz 完成 ABI 6.1 的 Rice、激活驻留、INT2/ternary 早退与继续运行，以及定序器的四组链、故障传播和七个模型各 16 帧的原接口切换回归。[1 MHz 模型](evidence/models.json) · [7.5 MHz 模型](evidence/models_7500.json) · [1 MHz 演示](evidence/scenes.json) · [7.5 MHz 演示](evidence/scenes_7500.json) · [ABI](evidence/abi61.json) · [定序器](evidence/sequencer.json)
- **扫频**。1、2、3、5、6、7.5 MHz 各校验 3 种 512 B SRAM 数据模式，回读完全一致，任务计数保持不变。2 MHz 及以上各档运行 3 帧 16×16 四程序链，关闭和开启激活压缩的两种配置均通过，共 30 次链执行。[1 MHz SRAM](evidence/sram-1000.json) · [7.5 MHz SRAM](evidence/sram-7500.json) · [7.5 MHz 链](evidence/chain-7500.json)
- **新功能**。1 MHz 默认分块和 7.5 MHz 大分块各通过 9 项激活编解码和模型库专项，覆盖 32 KiB 容量、16 个槽、无损回退、非法数据、单次 GO、故障停止与恢复。8×8、16×16 两条四程序链分别在两档各验证 4 帧、8 个调用模式，共 128 次链执行。逐次校验完成计数及输出。[1 MHz 专项](evidence/special-1000.log) · [7.5 MHz 专项](evidence/special-7500.log) · [8×8 对照](evidence/compare-8x8-7500.json) · [16×16 对照](evidence/compare-16x16-7500.json)
- **定向 S2**。使用固定种子的合成权重验证五程序驻留子图，中间激活留在片上。每档四组 8,192 B SRAM 原始输入均完成写入、提交和完整回读。三种推理调用路径各跑四帧，每帧 4,096 B 输出均匹配参考。压缩模式在每档实际压缩 2 帧输入与 4 帧输出，其余输入走原始路径。[1 MHz 回读](evidence/s2-io-1000.json) · [7.5 MHz 回读](evidence/s2-io-7500.json) · [1 MHz 整链](evidence/s2-chain-1000.json) · [7.5 MHz 整链](evidence/s2-chain-7500.json)

定向 S2 的 8,192 B SRAM 测试按有效载荷计带宽，中位写入和读回速率在 1 MHz 为 0.118/0.111 MB/s，在 7.5 MHz 大分块为 0.850/0.687 MB/s。下表是同四帧的主机耗时中位数，包含传输、执行、读回及清理，排除首次建库、装脚本及额外校验读取。原接口每帧重新装载程序镜像。该样例在 7.5 MHz 下开启压缩的主机中位耗时高于原始激活路径。

| 定向 S2 | 原接口 ms | 驻留整链 ms | 驻留整链加激活压缩 ms |
| --- | ---: | ---: | ---: |
| 1 MHz 默认分块 | 213.044 | 109.284 | 100.630 |
| 7.5 MHz 大分块 | 40.283 | 18.922 | 23.168 |

## 核查范围

Rice 解码器通过 322 组 Icarus 对照。XSim 通过激活编解码、定序器单元以及约 7.5 MHz 的定序器 JTAG 引脚专项，共回放 413 条命令和 1,119 个流数据字。Windows 主机回归 173 项通过、4 项跳过。另有 3 项因 Icarus 对 `npu_program_core.sv:1143` 报 `name is not a valid net` 无法执行，已在合并前的 `main` 复现相同报错。两个 RTL2Sim 模块依赖 Windows 缺少的 `fcntl`。七个发布模型的 112 个离线参考输出另经 `software/zoo/check_golden.py` 核对通过。[Rice 日志](evidence/rice_banks.log) · [XSim](evidence/xsim.log) · [主机回归](evidence/host_windows.log) · [基线 Icarus 复现](evidence/host_baseline.log)

实测覆盖当前 EGo1、FT232H 接线和上述输入。S2 采用定向五程序向量，分支文档中的公开权重十一程序向量未在本轮上板。实时外设、温压角和断电恢复不在本次测试范围内。

## 复现

在仓库根目录运行。下载前检查本次实现的时序、DRC 和位流哈希。板载 FT2232H 配置路径参见[配置命令](../2026-12-07-abi61/report.md)，NPU 测试使用单独的 FT232H。Windows 下确保 Python 可导入 PyFtdi、PyUSB，且 `libusb-1.0.dll` 在 `PATH` 中。测试入口限定枚举 `0403:6014`，根据实物调整 FT232H 序列号。

```powershell
python hardware/fpga/scripts/build_nocpu.py --vivado-root D:/Project/Vivado/2025.2/Vivado --output build/resident_repeat --jobs 8 --cols 8 --mhz 50 --tck-khz 7500 --implement
$repro = 'verification/fpga/results/2026-12-16-resident-chain/reproduce'
python "$repro/board_special.py" special --tck-khz 7500 --batch-stream --output build/resident_repeat/special.json
python "$repro/board_s2.py" --tck-khz 7500 --batch-stream --output build/resident_repeat/s2-chain.json
python "$repro/board_entry.py" software/host/run_fpga_final_bench.py --backend mpsse --ftdi-url ftdi://ftdi:232h:210512180081/1 --fast-jtag --sys-clk-mhz 50 --tck-mhz-list 1,7.5 --suite models --out-dir build/resident_repeat/models
```
