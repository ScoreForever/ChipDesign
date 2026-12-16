# FPGA 验证与签核

最新的 ASIC 配置实板记录见 [双 SRAM 与两段式早退验证](results/2026-12-17-asic-profile/report.md)。构建时使用 `build_nocpu.py --rtl-profile asic`，复用 ASIC 默认功能宏和源文件清单，由 FPGA BRAM 实现两颗 RA1SHD 的功能接口。构建产物 `rtl_profile.tsv` 记录核心 RTL、功能宏及仅用于 Vivado DSP 属性的 `NPU_MAP_MAC_TO_DSP`。

`--rtl-profile asic-act-decode` 对应 ASIC 的可选输入解码配置。它启用 `NPU_ENABLE_ACT_DECODE`，输出打包仍关闭。默认 `--rtl-profile fpga` 启用 `CHIPDESIGN_FPGA_MEM`，适用于 FPGA 专用模型库、常驻脚本和输出压缩路径。[2026-12-16 FPGA 扩展实板记录](results/2026-12-16-resident-chain/report.md) · [2026-12-13 定序器验证](results/2026-12-13-sequencer/report.md)

ABI 6.1 的 50 MHz EGo1 实现与实板功能回归均通过。发布模型 119 次、演示场景 80 次推理全部匹配 golden，另完成 Rice、激活驻留和 W2 早退定向板测。[2026-12-07 验证记录](results/2026-12-07-abi61/report.md)

以下历史签核基线为 **ABI 5.0（0x00050000）、8×8 PE、128 条描述符、两颗 8 KiB SRAM**。
[ABI 5.0 扩展报告](../../docs/SOC_EXPANSION_20261106.md)记录了 RTL 仿真和软件参考结果。
ABI 5.0 的首个 Vivado 实现和实板证据见 [2026-11-09 时序恢复验收](../../output/npu-timing/20261109/README.md)：50 MHz、8×8、trace-off，
routed WNS +0.533 ns、WHS +0.028 ns；七个模型各取第一个 golden 帧冷/热运行 14 次正确，五项板上 CDC/恢复检查通过。
该轮未覆盖物理复位按键、电气波形和完整数据集板测。

2026-11-10 整合后的生产 RTL 已改变模型存储读路径、权重流水和 MAC 寄存器使能。见 [功能整合记录](../../docs/validation/branch_integration_20261110/README.md)；上面的 +0.533 ns 和板测结果适用于 `81876b3`，不能复用于当前 RTL 的物理签核。

## 从哪里开始

JTAG TCK 对端到端时间的实板扫描见 [2026-11-11 频率实验](results/2026-11-11-jtag-frequency/README.md)：
包含六档粗扫、16 档细扫、4116 次正确输出及原始证据。细扫未发现提升默认 1 MHz 的稳定收益；超过 1 MHz 的点仅属实验，未重新签核。

1. 复制 [人工签核表](SIGNOFF_CHECKLIST.md) 到本轮证据目录，填写源码、构建、镜像、板卡和两路时钟的身份。
2. 按 [上板操作手册](NOCPU_BOARD_CHECK.md) 完成构建、下载、冒烟与自动板测。自动脚本产生的报告按原样保留。
3. 由 RTL 和 EDA 复核人分别检查动态 CDC 和布线后的 CDC 约束。由 FPGA 操作人执行停 TCK、复位、断电恢复和实际接线检查。
4. 用签核表逐项关联原始证据。复核人签字后再填写总判定。

| 目录 | 内容 |
|---|---|
| [board/](board/) | 冒烟、完整功能套件、实板停 TCK 与协议复位、物理复位哨兵、重配后恢复 |
| [cdc/](cdc/) | 实际 TAP 与突发握手 testbench、已布线 CDC 报告复核脚本、门禁单元检查 |
| [evidence/](evidence/) | 读取板测文件重算哈希及逐字节比对；另含历史完整数据集的离线审计 |
| [fixtures/](fixtures/) | CDC 门禁的固定反例输入 |
| [history/](history/) | 历史工具与架构归档；不属于当前签核流程 |
| [results/](results/) | 按日期保存的原始证据与历史报告 |

### 历史证据索引

| 范围 | 归档 |
|---|---|
| ABI 3.0 FPGA 实现及实板自动回归 | [11 月 1 日基线](results/2026-11-01-no-cpu-int4/report.md) |
| 11 月 1 日镜像的追加验证 | [CDC 仿真与结构复核](results/2026-11-02-cdc-review/report.md)、[停 TCK 与复位](results/2026-11-02-cdc-board/report.md)、[忙时按键与断电重配](results/2026-11-02-physical-followup/report.md) |
| ABI 4.0 FPGA | [实现与实板自动回归](results/2026-11-04-int4-v2/report.md)、[七模型 112 帧实板结果](results/2026-11-04-int4-v2/zoo_supplement/report.md) |
| ABI 5.0 FPGA（2026-11-09） | [实现、CDC 与七模型上板](../../output/npu-timing/20261109/README.md) |
| ABI 4.0 完整测试集软件评分 | [67,245 次软件整数评分](results/2026-11-04-int4-v2/full_dataset_accuracy/report.md) |
