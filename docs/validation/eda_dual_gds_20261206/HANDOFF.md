# GDSII 交付与签核记录

ABI 6.1 的继续收敛版通过封环后 Calibre 阻塞性 DRC、LVS、天线、WireBond 以及三角门级后仿。原始分析视图的电容与转换时间违规均为零。扩展视图电容违规为零，剩余 20 条转换时间违规网，最差 setup/hold 为 +0.034/+0.012 ns。[最新报告与 GDSII 交付位置](signoff_20261208/SIGNOFF_PROGRESS.md) · [上一份 ABI 6.1 局部修复交付](ABI61_ELECTRICAL_ECO.md)

2026 年 12 月 6 日启动双版本复跑。从 RTL 回归、综合、布局布线、时序与等价检查、SDF 后仿和功耗评估跑到 Lab 5 的 GDSII 封环、填充及物理核验。两版均冻结 RTL 和编译器源码，采用同一 180 nm 工艺和两块 8 KiB SRAM。课程约束为核心 50 MHz、TCK 1 MHz、裸 die 每边不超过 1,950 µm。两版实际裸 die 均为 1,949.36 × 1,949.92 µm，封环后均为 1,980 × 1,980 µm。

## 交付文件

| 版本 | 课程 EDA 实验根目录下的文件 | 状态 | SHA-256 |
| --- | --- | --- | --- |
| ABI 6.1 继续收敛版 | `e0d09ec/candidates/1980_signoff_20261208_i/delivery/postDummy.gds` | 课程交付检查通过 | `c0a719c3f68c11486f5f5845cda41afe1eee9be363de2b26834ccb371a1096b7` |
| ABI 6.1 局部电气修复版 | `e0d09ec/candidates/1980_electrical_local_12/delivery/postDummy.gds` | 封环 GDSII | `7c54d3912ee653dd9be512355a875fa98f5ceedc7a622b4af439258eac602a4c` |
| ABI 6.0 `23e8438` | `23e8438/reflow_result/delivery/postDummy.gds` | 通过课程交付检查 | `1f9af0610ba2feb906c768559543d3aa5026bf6b91626e60ae08188e4c4c3887` |
| ABI 6.0 `23e8438` | `23e8438/reflow_result/delivery/design_and_reports.tar.gz` | 交付包校验通过 | `8b75621058c1023ec571f9c836ac504fb4f55856e1ed3cf5450386b35f21a618` |
| ABI 6.1 `e0d09ec` | `e0d09ec/lab5/work/postDummy.gds` | 封环候选，仅供诊断 | `9059213183279f79c9ae8fa3cf580206ebb91408c731e5f24b12bad156b7e851` |

实验根目录为课程 EDA 账号下的 `chip-fullstack-2026/eda_dual_20261206`。保守版取自新架构之前已合并的 `main` 提交 `23e8438`，包含 W2、早退和 Fast-stream。最新版取 `feat/abi61-resident-activations` 的 `e0d09ec`，覆盖 Rice 解码和激活驻留。完整工艺合并 GDSII、CDL 及原始 EDA 文件按项目 Zero-PDK 规则留在课程 EDA 环境。[既有交付规则](../eda_final_coopt_1980_20261121/README.md) · [交付包校验回执](evidence/abi60-reflow/delivery_manifest.json)

- 保守版最终版图及其已填充、封环的局部视图。[全芯片](images/abi60-reflow/5_all.png) · [封环](images/abi60-reflow/8_lab5_sealring_corner.png) · [填充](images/abi60-reflow/9_lab5_dummy_fill_zoom.png)
- 最新版首轮候选的布局布线视图。[全芯片](images/abi61-first-export/5_all.png) · [信号布线](images/abi61-first-export/3_signal_routing.png)

## 物理检查

保守版首轮出现 5 个 Innovus 短路标记和 LVS 连通错误。从同一 CTS 检查点以 0.25 ns setup、0.08 ns hold 优化目标重布后，信号及电源 DRC、天线和电气违例均归零。四角最差 setup / hold WNS 为 +0.232 / +0.057 ns，各角 TNS 为 0。±20% RC 敏感度下最差 setup / hold WNS 为 +0.035 / +0.061 ns。独立 PrimeTime TT25 的标准单元与 IO 范围为 +8.626488 / +0.203637 ns，含 SRAM 的四角检查来自 Innovus。Formality 等价检查通过。[物理审计](evidence/abi60-reflow/physical_audit.json) · [四角与 RC 数据](results.json)

保守版封环和填充后的 GDSII 跑过 523 项 Lab 5 DRC 检查，阻塞标记、天线及 WireBond 违例均为 0。nmLVS 在既定 3.48% IO 电阻容差下为 `CORRECT`，12 个端口匹配，SRAM 纳入核验。0% 下仍有 45 个 IO 电阻参数差异，最大 3.47%。ERC 保留 7 项层次标记、展开 977 项，沿用课程的人工审计范围。交付结论限于课程检查，正式工艺签核仍开放，未覆盖独立 xRC、IR 或 EM 签核。[Lab 5 汇总](evidence/abi60-reflow/lab5_summary.json)

最新版首轮封环候选的 setup 最差 +0.310 ns，FFM40 hold 为 −0.034 ns，有 3 个端点违例。Innovus 仍报 5 个短路和 5 个间距违规，并有 36 条最大转换时间及 1 条最大电容违规记录。Calibre 有 5 个阻塞性 `M5.S.1` 标记。nmLVS 在 0% 和 3.48% 容差下均为 `INCORRECT`，涉及连通性、实例数及网络数。天线和 WireBond 违规数为 0。[首轮封环诊断](evidence/abi61-first-export/lab5_diagnostics.json)

| ABI 6.1 布线尝试 | 实测结果 |
| --- | --- |
| `1980_region1` 区域重布 | Innovus 信号 DRC 23 → 10 → 10。导出封环候选，Calibre 阻塞 DRC 和 LVS 仍失败 |
| `1980_cts_reflow` 从 CTS 检查点重布 | 填充前最差 hold 转为 +0.025 ns，过程天线 4 → 1 → 1。剩余违规位于 CTS 时钟网上 |
| `1980_clock_diode_near` 时钟网局部二极管 ECO | 天线清零，信号 DRC 45 → 29 → 29 |
| `1980_local_diodes_rows` 四条网局部二极管 ECO | 天线清零，信号 DRC 74 → 22 → 24。按严格检查停止，未进入封环交付 |

## 后仿与功耗

保守版重布版图与最新版首轮候选的网表均完成 SS125 MAX、FFM40 MIN 和 TT25 TYPICAL SDF 门级后仿。保守版在两个极端角各执行 141 条 JTAG 命令和 340 次突发扫描，最新版各执行 193 条和 365 次。覆盖 I4、W2、早退，ABI 6.1 还覆盖 Rice 与激活驻留。SDF 后仿核验网表的行为，GDSII 布线连通性由 LVS 判定。[SDF 结果](results.json) · [ABI 6.0 TT25 回执](evidence/abi60-reflow/tt_sdf_receipt.json) · [ABI 6.1 TT25 回执](evidence/abi61-first-export/tt_sdf_receipt.json)

两版 RTL 在行为 SRAM 和工艺 SRAM 两种配置下各通过 85 条正例。组合矩阵两种配置均过 14/14，ABI 6.1 的 Rice 自动生成用例通过 74/74。两个冻结提交各有一项软件测试因预期错误文字过时而失败。仅修正测试断言后的独立副本为 ABI 6.0 软件测试 20/20、ABI 6.1 软件测试 31/31。综合和后仿仍来自冻结提交。[预检结果](preflight.json) · [ABI 6.0 测试改动](23e8438--software-diagnostic-test.diff) · [ABI 6.1 测试改动](e0d09ec--software-diagnostic-test.diff)

功耗取自 50 MHz 下的 TT25 SDF 门级 VCD，截取 NPU 执行窗口，用 `vcd2saif` 转换后在 Innovus/Voltus 测量。两份报告的可注释网络覆盖率均为 100%，分别覆盖 67,045 和 70,205 条网。最新版首次功耗采集把组合 `busy` 的短脉冲误判为结束，已用映射后的 job-active 寄存器重新测量，CNN 窗口为 518 周期。

| 用例 | ABI 6.0 mW | ABI 6.1 mW |
| --- | ---: | ---: |
| `cnn_f1` | 27.743 | 28.792 |
| `cnn_f0` | 22.994 | 23.754 |
| `ecg` | 39.018 | 39.993 |
| `har` | 43.386 | 44.524 |
| `mnist_l` | 46.295 | 47.439 |

直接读取 VCD 与 SAIF 的同版图对照限于 `cnn_f1`。保守版首轮候选和最新版首轮候选分别相差 −0.83% 和 −0.89%。最新版完成五个 SAIF 用例后结束重复的直接 VCD 重放，保守版最终交付功耗使用 CTS 重布后的 SAIF 数据。能量、周期、宏单元功耗、仿真窗口和活动文件校验和见统计摘要。[保守版功耗](evidence/abi60-reflow/power_workloads.csv) · [最新版功耗](evidence/abi61-first-export/power_workloads.csv) · [最新版 VCD 对照](evidence/abi61-first-export/direct_vs_saif.json)

## 复核

[汇总](README.md)列出四组主要候选和阶段结果。[机器可读数据](results.json)保留四角时序、面积、验证和交付记录。[复现脚本](reproduction/)应与冻结提交中的课程 ASIC 流及授权 EDA 环境一起使用。保守版 `reflow_result` 的最终交付包绑定该次重布线网表与导出版图。最新版首轮封环文件对应 `1980_region1`，后续试跑的检查点未产出合格交付包。
