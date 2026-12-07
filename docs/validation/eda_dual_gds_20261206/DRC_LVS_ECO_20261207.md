# ABI 6.1 局部 DRC 与 LVS 修复

后续版图在保持 LVS 通过的同时清除了天线违规，并修复了 setup。[后续时序与天线复验](ABI61_TIMING_ANTENNA_ECO.md)

2026 年 12 月 7 日对 `e0d09ec` 封环候选跟进。在独立检查点修复金属短路，沿用原 RTL、源网表和尺寸约束。Calibre 使用相同的课程规则与 3.48% IO 电阻容差。

## 已复验的物理修改

LVS 报出的四组网络合并均能定位到 Innovus 的实际金属短路。对其中一组，`ret2_reduced[135]` 在 M4 已有连续通路。将其 VIA45 从 (1524.60, 570.92) µm 移到 (1524.60, 569.80) µm，便可删掉和邻网相交的冗余 M5 竖线。过孔 ECO 与后续联合 ECO 均重新导出、封环、填充并跑了 Calibre。[过孔脚本](reproduction/repair_20261207/manual_move_via_probe.tcl)

在该检查点上，还修复了靠近 (1485.40, 610.42) µm 的一处 M5 间距错误。调整相邻短线与过孔的位置后，仅重接两根受影响的网。确认无新增 DRC、开路和过程天线违规后保存联合检查点。[间距脚本](reproduction/repair_20261207/spacing_route_join/manual_spacing_move.tcl)

| 检查 | 上轮 ABI 6.1 封环候选 | 过孔 ECO | 过孔与间距联合 ECO |
| --- | ---: | ---: | ---: |
| Innovus 信号 DRC | 10 | 9 | 8 |
| Innovus 金属短路 | 5 | 4 | 4 |
| Innovus 常规连通性 | 通过 | 通过 | 通过 |
| Innovus 过程天线违规 | 0 | 0 | 0 |
| Calibre 阻塞性 M5 间距违规 | 5 | 5 | 4 |
| Calibre LVS 归约网数（版图 / 源网表） | 254,876 / 254,880 | 254,877 / 254,880 | 254,877 / 254,880 |
| Calibre LVS（3.48% IO 电阻容差） | INCORRECT | INCORRECT | INCORRECT |
| Innovus 最差 setup / hold WNS | +0.310 / −0.034 ns | +0.310 / −0.034 ns | +0.310 / −0.034 ns |

修过的短路对已从 LVS 错网合并项移除。两份 ECO 均与原候选的 142,840 条有效物理网表语句一致，验证范围包括端口名称、实例与引脚连接。联合候选仍有其他短路、间距违规和 hold 违规，保留为诊断版图。[过孔 ECO Lab 5](evidence/abi61-lvs3-eco/lab5_diagnostics.json) · [联合 ECO Lab 5](evidence/abi61-spacing1-eco/lab5_diagnostics.json) · [联合 ECO 网表核对](evidence/abi61-spacing1-eco/netlist_equivalence.json)

纯自动试跑涵盖成组重布和逐条重布，均未选出合格改进。另一次局部间距调整把已改善的 8 处违规回退为 10 处，因此保留前一个联合检查点。

## 重新布局候选

从电源网络和物理单元已就绪的检查点出发，在原短路集中区域限制标准单元放置密度，然后重做放置、时钟树和布线。裸 die 尺寸及核心 50 MHz、TCK 1 MHz 约束沿用本轮基线。填充前出现 6 处信号短路，经一次 DRC 驱动重布降到 2 处。第二次重布及单网修复均复现剩余两处短路。

| 封环后的复验 | 实测结果 |
| --- | --- |
| Innovus 信号 DRC | 2 处，均为短路 |
| Innovus 常规连通性、过程天线 | 通过，0 处天线违规 |
| Calibre DRC | 523 项规则已执行，0 处阻塞违规 |
| Calibre LVS | `INCORRECT`，归约后版图 253,941 条网，对应源网表 253,943 条网 |
| Innovus 最差 setup / hold WNS | +0.309 / −0.017 ns |

两处短路在 M4、M5 上涉及同一根 `n_4750` 网络。邻近 M4 与 M6 的可绕行轨道已被占用，单独移动过孔缺少同网 M4 落点。课程版图保留该诊断候选，完整交付仍需关闭 LVS 和 hold。该候选尚未进行独立等价检查及 SDF 后仿。[Lab 5 诊断](evidence/abi61-regional-eco/lab5_diagnostics.json) · [指标与版本记录](evidence/abi61-regional-eco/metrics.json)

## 版图复核

实际裸 die 为 1,949.36 × 1,949.92 µm，封环后为 1,980 × 1,980 µm。完整 GDSII 和授权工艺视图保存在课程 EDA 服务器。[原交付及归档规则](HANDOFF.md)

| 课程 EDA 实验根目录下的文件 | SHA-256 |
| --- | --- |
| `repair_20261207/lvs3_validation/lab5/work/postDummy.gds` | `fe37958f294f870bcf728977a6ff69895c83bee9f14200ab214748d2aedb0d38` |
| `repair_20261207/lvs3_spacing1_validation/lab5/work/postDummy.gds` | `58746d95c1860f8139420e04eb0cbec231160cf1d2a836ba72424b541fadc596` |
| `repair_20261207/regional_validation/lab5/work/postDummy.gds` | `afe004c1abf7409331be850b181d1b0a252e1128e655cacb90fb49a973faf558` |

## `n_4750` 后续修复

进一步的过孔修改将 `n_4750` 的 VIA45 从 (429.24, 1335.32) µm 移至 (429.24, 1335.88) µm，沿原 M4 轨道延到新落点，删去和 `n_15428` 相交的 M5 竖段。全芯片只剩与 `results[1][168]` 的 M4 短路。封环后的 LVS 版图网数由 253,941 增至 253,942，对应源网表 253,943 条网。[过孔改动后的 Calibre 报告](evidence/abi61-n4750-partial/lab5_diagnostics.json)

从同一布局的 CTS 检查点重新布线，先为 `n_4750` 选路，在其余网络布线时保留该路线。全芯片布完后只报告一处新的 M2 短路，定点重布后归零。恢复常规布线属性后再生成填充、导出和封环。裸 die 尺寸为 1,949.36 × 1,949.92 µm，核心与 TCK 约束仍为 50 MHz 与 1 MHz。[优先布线版 Calibre 报告](evidence/abi61-priority-lvs/lab5_diagnostics.json)

| 检查 | 重新布局版 | 过孔后续修改 | 优先布线版 |
| --- | ---: | ---: | ---: |
| Innovus 信号 DRC | 2 | 1 | **0** |
| Calibre 阻塞性 DRC | 0 | 0 | **0** |
| Calibre LVS 网数差 | 2 | 1 | **0** |
| Calibre LVS（3.48% IO 电阻容差） | `INCORRECT` | `INCORRECT` | **`CORRECT`** |
| Innovus / Calibre 天线标记 | 0 / 0 | 0 / 0 | 4 / 5 |

优先布线版 Calibre 归约后，版图与源网表均有 253,174 条网，12 个端口均匹配，SRAM 纳入比对。0% 容差档仍有已知 IO 电阻参数差异。Calibre DRC 的 523 项规则已执行，WireBond 违例为 0。Lab 5 的总体状态仍因天线违例失败。[Calibre 复验摘要](evidence/abi61-priority-lvs/lab5_diagnostics.json)

原时钟约束下，优先布线版的 setup WNS 在 ss125 标称 RC 为 −0.772 ns，在 RC +15% 为 −2.282 ns。该压力条件下有 835 个 setup 违规端点。最差 hold WNS 为 +0.038 ns。二极管试验消除了两处 Innovus 天线违规，但新增一处布局合法性标记。优先布线版仍是诊断候选，独立等价与 SDF 门级后仿尚未执行。[布线与时序指标](evidence/abi61-priority-lvs/metrics.json)

| 课程 EDA 实验根目录下的文件 | SHA-256 |
| --- | --- |
| `repair_20261207/close_n4750_20261207/partial_validation/lab5/work/postDummy.gds` | `9d09169296a71377c169319225bfdeed102aba3674bbf3df96d625b5cc19b957` |
| `repair_20261207/close_n4750_20261207/priority_validation/lab5/work/postDummy.gds` | `4d6f37fe2a6be140caee14e6ccfdc104a20459434ddec56194f99e7d41ba7dc2` |
