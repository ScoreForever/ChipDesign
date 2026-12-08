# 两版 ASIC EDA 与 GDSII 交付

[交付记录、签核范围与最终视图](HANDOFF.md)

[ABI 6.1 局部电气修复、最终 GDSII 与后仿报告](ABI61_ELECTRICAL_ECO.md)

[ABI 6.1 继续收敛与正式签核差距](signoff_20261208/SIGNOFF_PROGRESS.md)

[ABI 6.1 上一次时序、天线与引脚接入修复](ABI61_TIMING_ANTENNA_ECO.md)

[ABI 6.1 局部 DRC 与 LVS 修复记录](DRC_LVS_ECO_20261207.md)

两版采用同一 TSMC 180 nm 工艺和 `my_soc_top` 顶层，各含两块 SRAM。约束为核心 50 MHz、JTAG 1 MHz、裸 die 每边不超过 1,950 µm，含封环版图目标为 1,980 µm。

- **ABI 6.1 最新版** · 课程原始分析视图的最大电容和最大转换时间均无违规。扩展视图的电容违规为 0，仍剩 20 条转换时间违规网，最差 setup/hold 为 +0.034/+0.012 ns。[同版后仿、最终 GDSII 清单与正式签核缺口](signoff_20261208/SIGNOFF_PROGRESS.md)
- **ABI 6.0 保守版** · 已选定 CTS 重布线候选。[`23e8438`](https://github.com/ScoreForever/ChipDesign/commit/23e84387a813108edb1eff91e7fb1f01b0bb21f2)

## 路由候选比较

| 检查 | ABI 6.1 最新版<br>首轮交付候选 | ABI 6.1 最新版<br>CTS 重布线候选 | ABI 6.0 保守版<br>首轮交付候选 | ABI 6.0 保守版<br>CTS 重布线候选 |
|---|---|---|---|---|
| 交付状态 | 有未通过项 | 有未通过项 | 有未通过项 | 课程交付检查通过 |
| 物理候选目录 | 1980_region1 | 1980_cts_reflow | 1980_region1 | 1980_cts_reflow |
| trace_smoke | 完成 | 完成 | 完成 | 完成 |
| synthesis | 完成 | 完成 | 完成 | 完成 |
| pnr | 完成 | 失败 | 完成 | 完成 |
| physical_review | 完成 | 无记录 | 完成 | 无记录 |
| lab5 | 失败 | 无记录 | 失败 | 完成 |
| tt_sdf | 完成 | 无记录 | 完成 | 完成 |
| dual_sdf | 完成 | 无记录 | 完成 | 完成 |
| sta_lec | 完成 | 无记录 | 完成 | 完成 |
| power | 完成 | 无记录 | 完成 | 完成 |
| package | 无记录 | 无记录 | 无记录 | 完成 |
| lab5_images | 无记录 | 无记录 | 无记录 | 完成 |
| 综合 setup WNS / ns | 5.206 | 5.206 | 7.042 | 7.042 |
| 综合总面积 / µm² | 2059432.834574 | 2059432.834574 | 2025244.789984 | 2025244.789984 |
| 放置标准单元面积 / µm² | 1392134.3744 | 待核验 | 1362284.0448 | 1347130.5792 |
| 放置标准单元数 | 66648 | 待核验 | 65114 | 63593 |
| SRAM 面积 / µm² | 802887.1815 | 待核验 | 802887.1815 | 802887.1815 |
| 核心面积 / mm² | 2.715243 | 待核验 | 2.715243 | 2.715243 |
| 布局利用率 / %（标准单元与 SRAM） | 80.840708 | 待核验 | 79.741346 | 79.183257 |
| 裸 die 尺寸 / µm | 1949.36 × 1949.92 | 待核验 | 1949.36 × 1949.92 | 1949.36 × 1949.92 |
| 含封环尺寸 / µm | 1980 × 1980 | 待核验 | 1980 × 1980 | 1980 × 1980 |
| 独立物理审计 | 未通过 | 待核验 | 未通过 | 通过 |
| Innovus 信号 DRC 违规数 | 10 | 待核验 | 5 | 0 |
| Innovus 电源 DRC 违规数 | 0 | 待核验 | 0 | 0 |
| Innovus 天线违规数 | 0 | 待核验 | 0 | 0 |
| Innovus placement | 通过 | 待核验 | 通过 | 通过 |
| Innovus drc | 未通过 | 待核验 | 未通过 | 通过 |
| Innovus pg_drc | 通过 | 待核验 | 通过 | 通过 |
| Innovus connectivity | 通过 | 待核验 | 通过 | 通过 |
| Innovus pg_connectivity | 通过 | 待核验 | 通过 | 通过 |
| Innovus antenna | 通过 | 待核验 | 通过 | 通过 |
| Innovus drv | 未通过 | 待核验 | 未通过 | 通过 |
| Innovus ports | 通过 | 待核验 | 通过 | 通过 |
| Innovus pad_geometry | 通过 | 待核验 | 通过 | 通过 |
| Innovus cdc | 通过 | 待核验 | 通过 | 通过 |
| Innovus macro_pins | 通过 | 待核验 | 通过 | 通过 |
| 四角 MMMC | 未通过 | 待核验 | 通过 | 通过 |
| ±20% RC 敏感度 | 未通过 | 待核验 | 通过 | 通过 |
| ss125 setup WNS / ns | 0.31 | 待核验 | 0.313 | 0.232 |
| ss125 setup 违规端点 | 0 | 待核验 | 0 | 0 |
| ss125 hold WNS / ns | 0.214 | 待核验 | 0.511 | 0.415 |
| ss125 hold 违规端点 | 0 | 待核验 | 0 | 0 |
| tt25 setup WNS / ns | 7.193 | 待核验 | 7.537 | 7.403 |
| tt25 setup 违规端点 | 0 | 待核验 | 0 | 0 |
| tt25 hold WNS / ns | 0.052 | 待核验 | 0.223 | 0.175 |
| tt25 hold 违规端点 | 0 | 待核验 | 0 | 0 |
| ff0 setup WNS / ns | 11.039 | 待核验 | 11.292 | 11.282 |
| ff0 setup 违规端点 | 0 | 待核验 | 0 | 0 |
| ff0 hold WNS / ns | -0.025 | 待核验 | 0.097 | 0.057 |
| ff0 hold 违规端点 | 2 | 待核验 | 0 | 0 |
| ffm40 setup WNS / ns | 11.451 | 待核验 | 11.696 | 11.667 |
| ffm40 setup 违规端点 | 0 | 待核验 | 0 | 0 |
| ffm40 hold WNS / ns | -0.034 | 待核验 | 0.082 | 0.065 |
| ffm40 hold 违规端点 | 3 | 待核验 | 0 | 0 |
| PrimeTime 独立 STA | 通过 | 待核验 | 通过 | 通过 |
| Formality 等价检查 | 通过 | 待核验 | 通过 | 通过 |
| TT 后仿 | 通过 | 待核验 | 通过 | 通过 |
| ss125_max 后仿 | 通过 | 待核验 | 通过 | 通过 |
| ffm40_min 后仿 | 通过 | 待核验 | 通过 | 通过 |
| Calibre DRC 阻塞规则 | 1 | 待核验 | 0 | 0 |
| Calibre 天线违规 | 0 | 待核验 | 0 | 0 |
| Calibre WireBond 违规 | 0 | 待核验 | 0 | 0 |
| Calibre nmLVS（3.48% 电阻容差） | 未通过 | 待核验 | 未通过 | 通过 |
| Calibre ERC 层次标记 | 7 | 待核验 | 7 | 7 |
| GDSII | 已生成，交付验证未完成 | 未生成 | 已生成，交付验证未完成 | 已生成，通过 Lab 5 交付检查 |

ABI 6.1 最新版的首轮交付候选在 3.48% 电阻容差下仍报告 LVS 连通性错误。

ABI 6.0 保守版的首轮交付候选在 3.48% 电阻容差下仍报告 LVS 连通性错误。

## RTL 与软件回归

| 用例组 | ABI 6.1 最新版 | ABI 6.0 保守版 |
|---|---|---|
| behavioral | 通过 | 通过 |
| macro | 通过 | 通过 |
| early_exit | 通过 | 通过 |
| w2_module | 通过 | 通过 |
| unit_flow | 通过 | 通过 |
| unit_software | 失败 | 失败 |
| unit_host | 通过 | 通过 |
| unit_tooling | 通过 | 通过 |
| unit_golden | 通过 | 通过 |
| resident | 通过 | 无记录 |
| resident_macro | 通过 | 无记录 |
| rice | 通过 | 无记录 |
| rice_programs | 通过 | 无记录 |
| fast_pin | 通过 | 无记录 |

## 交付文件与复核

- **ABI 6.1 最新版 · 首轮交付候选** · 候选 GDSII `postDummy.gds` · 145,963,008 字节 · SHA-256 `9059213183279f79c9ae8fa3cf580206ebb91408c731e5f24b12bad156b7e851`。
- **ABI 6.0 保守版 · 首轮交付候选** · 候选 GDSII `postDummy.gds` · 141,551,616 字节 · SHA-256 `c075f709303028a2e2e5a1bcb8f8374d3d49d9afae872fb09520f7a672927e76`。
- **ABI 6.0 保守版 · CTS 重布线候选** · 交付 GDSII `postDummy.gds` · 140,470,272 字节 · SHA-256 `1f9af0610ba2feb906c768559543d3aa5026bf6b91626e60ae08188e4c4c3887`。

[机器可读结果](results.json) 按路由候选记录各阶段时间戳、TNS、违例数、SRAM 和 CDC 时序、功耗、后仿注释统计及交付文件校验和。缺失证据以 `null` 或空集合表示。

GitHub 归档仅包含可发布的验证摘要。完整 GDSII 与带工艺数据的交付包保存在课程 EDA 环境。正式签核状态及 ERC 等未结事项以每版结果为准。
