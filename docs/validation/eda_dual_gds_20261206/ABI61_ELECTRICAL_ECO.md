# ABI 6.1 局部驱动与电容修复

在上一次通过 LVS 的版图上，保留核心 50 MHz、JTAG TCK 1 MHz 和原来的两块 SRAM，调整局部驱动与走线。填充后对同一组 6 个 setup、6 个 hold 视图复验，最大电容违规从 6 条网降到 4 条，转换时间违规从 88 条网、448 个引脚降到 77 条网、401 个引脚。最差 setup 和 hold 余量分别保持在 +0.033 ns、+0.011 ns。[上一版报告](ABI61_TIMING_ANTENNA_ECO.md)

版图从 `e0d09ec` 的布线数据库继续。复核时，架构分支已更新到 `dc640e9`，增加了主机传输修改和实板验证记录。两个提交的 `hardware/` Git 树均为 `cf9e089984da9e29920a4e9d46bd224345f21152`。[两个提交的变更](https://github.com/ScoreForever/ChipDesign/compare/e0d09ec023737c3d5086fcd2e2f3f324d3ff3c06...dc640e9e045aa38edd363833dd10c53d7209a978)

**交付位置**为课程服务器 `~/chip-fullstack-2026/eda_dual_20261206/e0d09ec/candidates/1980_electrical_local_12/delivery/`。正式 GDSII、配套 CDL 和归档均已核验。归档含 11 项 Lab 4 导出物、12 份报告及正式 GDS、CDL 和校验清单，共 26 个文件。含授权工艺单元的原始版图保存在课程服务器，公开仓库提供检查结果、复跑脚本和最终视图。[交付清单](evidence/abi61-electrical/delivery.json) · [独立归档核验](evidence/abi61-electrical/delivery-verification.json)

| 文件 | 字节 | SHA-256 |
|---|---:|---|
| `postDummy.gds` | 138,565,632 | `7c54d3912ee653dd9be512355a875fa98f5ceedc7a622b4af439258eac602a4c` |
| `my_soc_top.cdl` | 14,483,943 | `c874f6e9f72952d1c6ca19839318bf336282f4f9396b10d6566fa33232ba9c99` |
| `design_and_reports.tar.gz` | 123,167,622 | `7dd82d733795ee12cc46f3d5e073f55e0ecef10376279202e5881a5f6a915d0c` |

## 三份已填充版图的同条件比较

中间版本替换了 10 个已有标准单元。最终候选在此基础上增加两级反相器。表内电气检查同时覆盖四个工艺角和额外的 RC 压力条件。

| 检查 | 上一次交付 | 10 个单元替换 | 10 个替换并增加 2 个反相器 |
|---|---:|---:|---:|
| 最大电容违规，网 | 6 | 5 | **4** |
| 最大电容最差余量，pF | −0.011 | −0.011 | **−0.006** |
| 最大转换时间违规，网 / 引脚 | 88 / 448 | 78 / 419 | **77 / 401** |
| 最大转换时间最差余量，ns | −1.781 | −1.455 | **−1.455** |
| 最差 setup / hold 余量，ns | +0.033 / +0.011 | +0.033 / +0.011 | +0.033 / +0.011 |
| 12 个视图的 TNS，ns / 违规端点 | 0 / 0 | 0 / 0 | 0 / 0 |

最差 setup 出现在 SS125、RC +20%，最差 hold 出现在 FFM40、标称 RC。[上一次交付的逐角结果](evidence/abi61-pin-access/extended-views.json) · [10 个单元替换的逐角结果](evidence/abi61-electrical/qualified_10.json) · [最终候选的逐角结果及违规网明细](evidence/abi61-electrical/qualified_12.json)

按上一版优化时使用的 **3 个 setup、5 个 hold 视图**另作对照，原版与最终候选的最差 setup/hold 同为 +0.101/+0.015 ns。最大电容违规从 2 条网减至 1 条，转换时间违规从 46 条网、219 个引脚降到 36 条网、181 个引脚。此条件下唯一的电容违规为 `n_16521`，负载 0.148 pF，限值 0.146 pF。上表的 4 条电容违规包含扩展 RC 条件。[原优化视图逐项对照](evidence/abi61-electrical/active-views.json)

## 具体改动

为查明每处改动的贡献，还从同一份未填充数据库分别试改。对照组有 93 条转换时间违规网。只改 SRAM 的 D19、D20 后剩 91 条，单独更换 7 个 NPU 反相器后剩 86 条。上表用于交付决策的数字全部来自填充后的版图。[未填充对照组](evidence/abi61-electrical/prefill.json) · [两颗 SRAM 驱动的独立试验](evidence/abi61-electrical/sram_data.json)

1. **激活 SRAM 的 D19 和 D20。** 将两条写数据线上的缓冲器分别从 D1P5 增强为 D3、从 D1 增强为 D2，并重接相关输入和输出。原来 D19 当中的慢沿在驱动端耗时 4.173 ns，驱动端上限为 2.392 ns。在 SRAM 引脚上耗时 5.108 ns，宏引脚上限为 4.000 ns。D19、D20 的驱动端和 SRAM 端均已退出违规清单。[SRAM 驱动端与宏引脚逐项对照](evidence/abi61-electrical/sram-slew-pins.json)
2. **NPU 的部分和与归约结果线。** 7 个反相器从 D0 换为相同宽度的 D1，保留原来的位置与功能。这两档单元的输入引脚金属形状有差异，直接替换后实测 5 个输入开路。局部重接后，7 条目标网全部退出转换时间违规清单。另将 `md_14` 上的一颗缓冲器从 D1 换为 D2，利用同一行的空位。填充后这条网的最大电容检查通过。[只改 7 个反相器的结果](evidence/abi61-electrical/seven.json)
3. **满载的加法器输出。** `n_16520` 原来由一颗全加器直接驱动 17 个负载。把两颗反相器串入后，全加器只驱动第一级，第二级驱动原来的 17 个负载，逻辑极性保持一致。调整两颗新单元的朝向并修复局部 M2 走线后，几何检查通过，该网退出最大电容违规清单。试过只重新走线，实际电容从 0.158 pF 增至 0.200 pF，已剔除这个方案。[只重布线的对照](evidence/abi61-electrical/fa_route.json)

逐一比对正式导出的 DEF，共有 10 个原有实例发生型号或位置变化，新增加 2 个反相器，其余非普通填充实例的位置、朝向和型号均相同。按标准单元 LEF 的外框面积计算，逻辑单元合计增加 26.3424 µm²。普通填充单元从 45,331 个变为 45,323 个。[逐实例版图比较](evidence/abi61-electrical/placement_12.json) · [复跑步骤与工具](reproduction/repair_20261207/electrical_local/README.md)

## 版图和独立时序验证

在这份填充后的数据库上，Innovus 的信号 DRC、电源 DRC 和天线检查均为 0。信号与电源连通性及放置检查通过。普通连通报告仍有两条 IO 电源网 `VDDPST`、`VSSPST` 的原有提示。正式导出的 DEF、SPEF、SDF、GDS 和网表均记录了校验和。[原生物理检查](evidence/abi61-electrical/native.json) · [Lab 4 导出清单](evidence/abi61-electrical/lab4-inputs.json)

Formality 验证了综合网表与改动后的布线网表逻辑等价。独立 PrimeTime 在 TT25 测得 setup WNS 为 +8.647206 ns、hold WNS 为 +0.119934 ns，覆盖标准单元与 IO。两块 SRAM 的接口时序由 Innovus 使用宏时序模型检查。[PrimeTime 与 Formality 结果](evidence/abi61-electrical/sta-lec.json)

![填充后的芯片全图，显示两块 SRAM、IO 和信号走线](images/abi61-electrical/5_all.png)

全图来自用于导出的填充数据库。另从最终封环 GDS 裁取了封环角及片内填充两个窗口，三个视图均以文件校验和关联到源版图。[封环西南角](images/abi61-electrical/8_lab5_sealring_corner.png) · [片内金属与 OD/PO 填充](images/abi61-electrical/9_lab5_dummy_fill_zoom.png) · [图像来源与校验和](evidence/abi61-electrical/views.json)

在课程流程生成的最终 `postDummy.gds` 上，Calibre 执行了 523 条 DRC 规则，阻塞性违规为 0。原始标记为 2,427 个层次标记、16,935 个展开标记，均落在课程接受的 6 类中。62 条天线规则与 64 条 WireBond 规则分别得到 0 个标记。实际裸 die 为 1,949.36 × 1,949.92 µm，满足每边 1,950 µm 的裸片约束。加上课程封环后为 1,980 × 1,980 µm。[Calibre 规则、分类及尺寸](evidence/abi61-electrical/lab5.json)

LVS 在沿用的 **3.48% IO 电阻容差**下为 `CORRECT`，两块 SRAM 均纳入比较。归约后版图和源网表各有 253,294 条网、12 个端口。将容差收紧至 0% 复查时，报告仍有 45 项 IO 电阻属性差异，最大偏差为 3.47%。ERC 仍有 7 个层次标记、展开 977 项，涉及 MOS 与电源和地的连接、井、衬底及阱接触，待人工复核。[LVS 对照](evidence/abi61-electrical/lab5.json) · [ERC 分类](evidence/abi61-electrical/erc.json)

## 带版图延迟的门级测试

Xcelium 在 SS125 MAX 和 FFM40 MIN 两角均完成 193 条 JTAG 命令、365 次突发扫描，三个功能检查点全部通过。每角均对 545,232 项路径延迟中的 536,110 项完成反标（98.33%），对全部启用的 78,268 项时序检查完成反标（100%），反标错误为 0。CDC 约束停用了另外 36 项检查。仿真器将部分负 IOPATH 延迟按零处理，慢角记录 3 条、快角 143,577 条。hold 的定量余量取自提取寄生参数后的静态时序分析。[双角回归](evidence/abi61-electrical/dual-sdf.json) · [仿真日志计数及诊断](evidence/abi61-electrical/gate-counts.json)

TT25 TYP 先执行相同的基础用例，再执行片上激活驻留测试，全程 **292 条命令、709 次突发扫描**，读回值、IRQ 和物理复位恢复检查全部通过。其路径与时序检查注释率同为 98.33% 和 100%，反标错误为 0。三角门级测试使用兼容接口 `wire_abi=0x00050000` 的 JTAG 13h/14h 突发传输。15h/16h 快速传输的实板结果见架构分支，未计入本轮门级覆盖。本轮也未重新测量功耗或进行独立 PEX、IR/EM 签核。[典型角回归与覆盖范围](evidence/abi61-electrical/tt25-sdf.json) · [实板验证记录](https://github.com/ScoreForever/ChipDesign/blob/dc640e9e045aa38edd363833dd10c53d7209a978/verification/fpga/results/2026-12-07-abi61/report.md)

## 剩余电气违规

电容尚超限的网为 `n_5489`、`n_11966`、`n_16521` 和 `n_2573`，其中 `n_16521` 是另一颗全加器的输出。转换时间最差的网变为 `psum[14][123]`，上升转换时间 3.847 ns，允许值为 2.392 ns，差 1.455 ns。激活 SRAM 的地址输入 A4 也仍有违规。试过增大 A4 驱动，在局部重布时出现一处 M2 短路。避开该短路后又出现一处 M2 间距违规，交付候选保留了原 A4 驱动。[逐网测量](evidence/abi61-electrical/qualified_12.json) · [引脚与 M2 几何诊断](evidence/abi61-electrical/local-diagnostics.json)
