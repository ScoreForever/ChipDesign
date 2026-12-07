# ABI 6.1 时序、天线与引脚接入修复

本轮使用 ABI 6.1 的 `e0d09ec`，从此前已通过 LVS 的优先布线版继续。核心时钟为 50 MHz，TCK 为 1 MHz。裸 die 为 1,949.36 × 1,949.92 µm，课程封环后的尺寸为 1,980 × 1,980 µm。[上一轮版图与 LVS 记录](DRC_LVS_ECO_20261207.md)

**交付候选**保存在课程实验目录 `repair_20261207/continue_20261207/pin_candidate_delivery/`。该目录中 `postDummy.gds` 的 SHA-256 为 `1abf7a3b8686c52c787d2b4134e4fc84a10e9815989135db5d4b17d205904976`。同目录包含配套 CDL、Lab 4 导出物与报告压缩包，已检验文件校验和及归档完整性。官方 Lab 5 流程使用完整导出物复跑，退出码为 0。公开仓库保存指标、视图与校验清单，含授权工艺视图的 GDSII 留在课程服务器。[交付清单](evidence/abi61-pin-access/delivery-manifest.json) · [正式 Lab 5 结果](evidence/abi61-pin-access/lab5-final.json)

本页服务器相对路径均从 `~/chip-fullstack-2026/eda_dual_20261206/` 起算。

## 同一份版图上的改善

| 填充后的检查 | 上一轮通过 LVS 的版图 | 增量时序优化并重接引脚 |
|---|---:|---:|
| SS125 标称 RC，setup WNS | −0.772 ns | +0.101 ns |
| SS125、RC +15%，setup WNS | −2.282 ns | +0.183 ns |
| SS125、RC +15%，setup 违规端点 | 835 | 0 |
| 所有活动 hold 视图的最差 WNS | +0.038 ns | +0.015 ns |
| Innovus 信号 DRC | 0 | 0 |
| Innovus 过程天线违例 | 4 | 0 |
| 封环后 Calibre 天线标记 | 5 | 0 |
| 封环后 Calibre 阻塞性 DRC / WireBond 违规 | 0 / 0 | 0 / 0 |
| Calibre LVS，3.48% IO 电阻容差 | CORRECT | CORRECT |
| Innovus 最大电容违规网数 | 41 | 2 |
| Innovus 最大转换时间违规网数 | 235 | 46 |

对上一轮版图也补做了独立核对，它通过了 TT25 PrimeTime、Formality 和双角门级功能测试，仍有 5 处 Calibre 天线标记，且 SS125、RC +15% 的 setup WNS 为 −2.282 ns。[修复前的同源对照](evidence/abi61-pin-access/prior-priority-checks.json)

新候选的最差 hold 在 FFM40 标称 RC。该角 RC −20% 时为 +0.021 ns。三个活动 setup 视图和五个活动 hold 视图的 TNS 均为零。最大转换时间检查仍涉及 219 个引脚，最差余量为 −1.607 ns。最大电容最差余量为 −0.007 pF。

封环后在同一份 GDSII 上执行了 523 条 DRC、62 条天线和 64 条 WireBond 规则。LVS 归约后，版图和源网表均有 253,294 条网，12 个端口匹配，两块 SRAM 纳入比对。将 IO 电阻容差改为 0% 的对照仍报告 45 个属性差异，最大偏差为 3.47%。ERC 保留 7 个层次标记，展开后共 977 项，仍需人工判断。先行复验版与正式交付文件均为 138,563,584 字节。先行版校验和见回执，领取正式文件请使用本页顶部的交付清单。[先行复验回执](evidence/abi61-pin-access/timing-pin.json)

![填充后 Innovus 芯片全图，显示全部金属层、焊盘和片上存储区域](images/abi61-pin-access/5_all.png)

从正式交付的 `postDummy.gds` 还可查看西南角封环和片内填充。先行版与正式文件的二进制校验和不同，经解析逐一比对，两个封环文件均有 608 个结构，2,707,156 个对象的记录完全匹配，比对排除了时间戳和记录顺序。[西南角封环](images/abi61-pin-access/8_lab5_sealring_corner.png) · [金属与 OD/PO 填充](images/abi61-pin-access/9_lab5_dummy_fill_zoom.png) · [封环 GDSII 对象比对](evidence/abi61-pin-access/sealed-gds-equivalence.json)

## 扩展时序检查和等价性

在同一份填充后数据库上，同时启用四个工艺角及 RC 压力条件，得到 6 个 setup 视图与 6 个 hold 视图。所有视图的 TNS、违规端点数均为零。最差 setup 为 **+0.033 ns**（SS125、RC +20%），最差 hold 为 **+0.011 ns**（FFM40 标称 RC）。扩展分析集合也检出了更多电气违规，最大电容为 **6 条网**，最大转换时间为 **88 条网、448 个引脚**。上表的 2 条和 46 条对应原优化视图。[全部时序视图与电气指标](evidence/abi61-pin-access/extended-views.json)

独立 PrimeTime 在 TT25 对标准单元和 IO 测得 setup **+8.647206 ns**、hold **+0.119934 ns**。SRAM 在该工具中为黑盒，其接口由 Innovus 的 SRAM 时序模型分析。Formality 已验证综合网表与修复后的布线网表等价。独立检查导出的 GDSII 与送入 Calibre 的原始版图，经结构和元素比对，593 个结构、2,208,413 个对象全部匹配。两份物理网表也匹配全部 136,712 条有效语句。[独立 STA 与等价检查](evidence/abi61-pin-access/sta-lec.json) · [GDSII 比对](evidence/abi61-pin-access/gds-equivalence.json) · [网表比对](evidence/abi61-pin-access/netlist-equivalence.json)

试跑了一轮针对电容和转换时间的优化。重布前的估计一度清零，实际重布后仍有 11 条最大电容和 78 条最大转换时间违规，setup WNS 降至 −0.015 ns，并新出现 43 处信号 DRC 和 9 处天线违规。本报告保留重接引脚的版本。[试验前后读数](evidence/abi61-pin-access/drv-attempt.json)

## 门级后仿

SS125 MAX 和 FFM40 MIN 分别通过 193 条 JTAG 命令及 365 次突发扫描，三个检查点均完成。三角的延迟注释率均为 98.33%，启用的时序检查注释率均为 100%，反标错误均为 0。仿真器把部分负 IOPATH 延迟按零处理，按沿用的诊断计数方式，慢角有 6 条记录，快角有 143,553 条。前文的 hold 余量取自含提取寄生参数的静态时序分析。[双角后仿回执](evidence/abi61-pin-access/dual-sdf.json) · [Xcelium 实际完成与注释计数](evidence/abi61-pin-access/sdf-counts.json)

TT25 典型延迟门级回归也通过。先单独核对基础测试的 193 条 JTAG 命令和 365 次突发扫描，再追加驻留激活测试，全程共 292 条命令、709 次突发扫描，覆盖读回值、IRQ 和物理复位恢复。[TT25 后仿回执与模型警告分类](evidence/abi61-pin-access/tt25-sdf.json)

双角门级测试覆盖 U4 运算链、混合精度 W2、早退的退出及继续两条分支、Rice 权重装载和跨程序激活驻留。测试通过 JTAG 的 13h/14h 突发指令进行传输，本轮门级覆盖范围未包含 15h/16h Fast-Stream，也未重新测量功耗。

## 时序修复如何影响布线

布局布线后的增量优化改善了驱动能力，同时移动了驱动 `n_4750` 的单元。受保护的走线还保留着旧终端过孔，新引脚已经移开。连通性报告因此同时记录了一个未接端口和一处悬空线头。原过孔的 M1 包围金属还触发了面积、短路和间距三项规则。[增量优化脚本](reproduction/repair_20261207/continue_20261207/continue_setup.tcl)

在填充前的副本中，删除坐标 (429.80, 1330.28) µm 的旧 VIA12，以及连接它的短 M2 线段。只选中 `n_4750`，让路由器重新接到驱动端 `g446037/ZN`。重新检查后，普通信号网无开路，三项几何违规消失。随后重新加入核心填充单元、M5/M6 金属填充，并用课程流程完成封环及 dummy 插入。单独增补去耦电容单元（DCAP）的命令因参数不兼容被跳过。电源完整性、独立寄生参数提取和电迁移均未在这一版做签核。[引脚修复脚本](reproduction/repair_20261207/continue_20261207/timing_pin_access_v2.tcl)

## 单独复核天线来源

原有 5 处 Calibre 标记分属 3 条网，其中 M4 的 3 处属于同一条线。作为独立对照，我们在上一轮版图上改变两条 `psum` 结果线的局部走法，使 Calibre 标记降到 1 处。随后把 `wd[30]` 上 2.8 µm 的 M3 线段换到 M4，通过两端的 VIA34 接回，把 Calibre 标记降到 0。两步在 3.48% IO 电阻容差下均保持 LVS 正确。最后一条仅由 Innovus 检出的天线位于激活 SRAM 的 `D[28]`，在宏单元放置禁区外加保护二极管后，Innovus 天线计数也归零。这组对照保留了原来的负 setup 余量。上表的时序改善来自独立的增量优化候选。[两条结果线修复](evidence/abi61-pin-access/two-psum.json) · [M3 跨层修复](evidence/abi61-pin-access/wd30-bridge.json) · [SRAM 二极管版复验](evidence/abi61-pin-access/sram-diode.json)
