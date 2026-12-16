# EGo1 双 SRAM ASIC 配置实板验证 · 2026-12-17

**ASIC 默认功能配置通过 40 MHz EGo1 实板验证。** 1 MHz 和 7.5 MHz NPU JTAG 两档均通过新功能专项、119 次发布模型推理和 80 次演示推理。50 MHz DSP 方案首次布线估算 WNS 为 −1.743 ns，本次实板验收采用 40 MHz。[50 MHz 构建记录](evidence/50mhz_attempts.log)

## FPGA 与 ASIC 的配置对照

从远端 `main` 的 `cf49408e833609691372d5b9f81697e11c8a0284` 开始。对照的是 ASIC 优化流程的 `hardware/asic/optimize/synth.tcl`。两条流程使用同一份 `chipdesign_nocpu.f` 的 13 个 RTL 文件，核心顶层为 `my_soc_top`，阵列为 8×8。ASIC 的 6 项默认宏为 `SYNTHESIS`、`NPU_USE_RA1SHD_MODEL`、`NPU_USE_RA1SHD_ACTIVATION`、`NPU_ENABLE_WAVE_TRACE=0`、`NPU_ENABLE_OP_TRACE=0` 和 `NPU_ARRAY_COLS=8`。Vivado 的实际编译输入已逐项核对。[编译配置](evidence/rtl_profile.tsv) · [构建输入及哈希](evidence/provenance.json) · [验证身份](evidence/identity.json)

| 项目 | 原 FPGA 配置 | 本次上板的 ASIC 默认功能配置 |
| --- | --- | --- |
| `CHIPDESIGN_FPGA_MEM` | 开启 | 关闭 |
| 模型与激活 | 支持额外 32 KiB 模型库，带 FPGA 共享存储寄存级 | 双 8 KiB SRAM 共享模型与激活，选用 ASIC 原有仲裁与读响应路径 |
| 定序器 | FIFO 定序和常驻脚本 | FIFO 定序 |
| 激活外部传输 | 输入解码与输出打包 | 默认关闭编解码，稀疏增量与环形输入仍可用 |
| SRAM 实现 | FPGA 存储推断 | 两个 RA1SHD 实例使用现有同步、按字节写入功能模型，每个映射两个 RAMB36 |
| 板级实现 | EGo1 时钟、复位与引脚约束 | 同一 EGo1 外壳，MAC 通过 `NPU_MAP_MAC_TO_DSP` 选择 Vivado DSP |

首轮不加 DSP 映射属性的 50 MHz 构建，优化后占用 21,642 个 LUT，EGo1 容量为 20,800 个。对应修改只影响 `npu_mac_array.sv` 中的 `use_dsp` 综合属性。预处理对照确认 ASIC 默认 MAC 和原 FPGA MAC 的逻辑均与上游版本一致，ASIC 上板配置与 ASIC 默认 MAC 仅有属性值差异。ASIC 流程不启用该属性宏。[映射对照](evidence/mapping_audit.log)

## 实现与功能证据

Vivado 2025.2 全量实现，目标器件为 `xc7a35tcsg324-1`。系统时钟为 40 MHz，NPU JTAG 约束周期为 132 ns。布线后 WNS 为 +0.185 ns，WHS 为 +0.010 ns，TNS 和 THS 均为 0。用量为 19,321/20,800 LUT、8,478/41,600 寄存器、4/50 BRAM 和 77/90 DSP。DRC 无错误，保留 111 条 DSP 流水线警告，BRAM 与配置专项通过。72 条请求和 37 条响应跨域载荷均符合板测 25 ns 约束。OpenOCD 下载至 FPGA 配置 SRAM，STAT 为 `0x40107dfc`，DONE 和 RELEASE_DONE 为 1，CRC_ERROR 为 0。[实现摘要](evidence/build_summary.md) · [布线后时序](evidence/route_timing_summary.rpt) · [层级资源](evidence/route_utilization_hierarchical.rpt) · [JTAG CDC](evidence/route_npu_jtag_cdc.tsv) · [配置回执](evidence/program.json)

- **新增路径。** 在 1 MHz 和 7.5 MHz TCK 各验证 6 帧两段式早退，覆盖阈值相等、连续补传及浅层镜像逐字节读回。每档各验证 4 帧稀疏增量推理、11 帧环形推理和 5 项异常拒绝，输出与软件整数参考一致。实板读取模型库、常驻脚本和激活编解码签名均收到未知地址返回码，确认这些 FPGA 扩展未编入该位流。[1 MHz 专项](evidence/directed-1000.json) · [7.5 MHz 专项](evidence/directed-7500.json)
- **兼容回归。** 每档各通过 119 次发布模型推理和 80 次演示推理，全部逐字节匹配 golden。ABI 6.1 Rice、激活驻留、W2 早退与续跑，以及 FIFO 定序器和原接口切换回归通过。[1 MHz 模型](evidence/models-1000.json) · [7.5 MHz 模型](evidence/models-7500.json) · [1 MHz 演示](evidence/scenes-1000.json) · [7.5 MHz 演示](evidence/scenes-7500.json) · [ABI](evidence/abi61.json) · [定序器](evidence/sequencer.json)
- **仿真对照。** 双 RA1SHD 功能模型下，XSim 的原生接口、约 7.5 MHz JTAG 引脚和可选 ASIC 输入解码配置分别通过两段式、稀疏、环形和异常轨迹。可选配置另通过 `ENABLE_PACK=0` 的解码器单元测试。Windows Icarus 在历史嵌套循环处编译受阻，相关 RTL 轨迹用 XSim 回放。主机定向测试为 37 通过、1 跳过，另有两段式主机契约 3 项通过。[XSim](evidence/xsim.log) · [主机测试](evidence/host.log)

本轮验证结论针对 ASIC 默认功能配置和实测 FPGA 的频点。FPGA 采用 RA1SHD 的功能接口模型。可选 `--rtl-profile asic-act-decode` 本轮覆盖到仿真。两段式实板使用定向输入，公开语音数据集的全量板测未覆盖。ASIC 的工艺库时序、物理实现和流片签核未在本轮运行。

## 复现

使用下列命令在 EGo1 构建。根据实际硬件调整 FT232H URL。Windows PyFtdi 入口限定枚举 `0403:6014`，配置位流使用独立的板载 JTAG。下载前核对构建摘要、宏、源文件哈希和位流 SHA-256。[配置命令](../2026-12-07-abi61/report.md) · [实测位流](evidence/fpga_top.bit)

```powershell
python hardware/fpga/scripts/build_nocpu.py --vivado-root D:/Project/Vivado/2025.2/Vivado --output build/asic_profile_repeat --jobs 8 --cols 8 --mhz 40 --tck-khz 7500 --rtl-profile asic --implement
$entry = 'verification/fpga/results/2026-12-16-resident-chain/reproduce/board_entry.py'
python $entry verification/fpga/board/asic_profile_board_check.py --ftdi-url ftdi://ftdi:232h:210512180081/1 --tck-khz 7500 --sys-clk-mhz 40 --output build/asic_profile_repeat/board.json
```
