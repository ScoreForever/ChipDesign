# ABI 6.1 时序、天线与引脚接入修复

本轮使用 ABI 6.1 的 `e0d09ec`，从此前已通过 LVS 的优先布线版继续。核心时钟为 50 MHz，TCK 为 1 MHz。裸 die 为 1,949.36 × 1,949.92 µm，课程封环后的尺寸为 1,980 × 1,980 µm。[上一轮版图与 LVS 记录](DRC_LVS_ECO_20261207.md)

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

新候选的最差 hold 在 FFM40 标称 RC。该角 RC −20% 时为 +0.021 ns。三个活动 setup 视图和五个活动 hold 视图的 TNS 均为零。最大转换时间检查仍涉及 219 个引脚，最差余量为 −1.607 ns。最大电容最差余量为 −0.007 pF。

封环后在同一份 GDSII 上执行了 523 条 DRC、62 条天线和 64 条 WireBond 规则。LVS 归约后，版图和源网表均有 253,294 条网，12 个端口匹配，两块 SRAM 纳入比对。0% IO 电阻容差下仍有已知的参数差异。此 GDSII 为 138,563,584 字节，SHA-256 为 `22bdbfeaca8c8f6d0695b60774430198b24ad8c4b630d2712b34e93953b70462`，课程实验目录为 `repair_20261207/continue_20261207/timing_pin_validation/lab5/work/postDummy.gds`。[同版检查回执](evidence/abi61-pin-access/timing-pin.json)

![填充后 Innovus 芯片全图，显示全部金属层、焊盘和片上存储区域](images/abi61-pin-access/5_all.png)

## 时序修复如何影响布线

布局布线后的增量优化改善了驱动能力，同时移动了驱动 `n_4750` 的单元。受保护的走线还保留着旧终端过孔，新引脚已经移开。连通性报告因此同时记录了一个未接端口和一处悬空线头。原过孔的 M1 包围金属还触发了面积、短路和间距三项规则。[增量优化脚本](reproduction/repair_20261207/continue_20261207/continue_setup.tcl)

在填充前的副本中，删除坐标 (429.80, 1330.28) µm 的旧 VIA12，以及连接它的短 M2 线段。只选中 `n_4750`，让路由器重新接到驱动端 `g446037/ZN`。重新检查后，普通信号网无开路，三项几何违规消失。随后重新加入核心填充单元、M5/M6 金属填充，并用课程流程完成封环及 dummy 插入。[引脚修复脚本](reproduction/repair_20261207/continue_20261207/timing_pin_access_v2.tcl)

## 单独复核天线来源

原有 5 处 Calibre 标记分属 3 条网，其中 M4 的 3 处属于同一条线。作为独立对照，我们在上一轮版图上改变两条 `psum` 结果线的局部走法，使 Calibre 标记降到 1 处；随后把 `wd[30]` 上 2.8 µm 的 M3 线段换到 M4，通过两端的 VIA34 接回，把 Calibre 标记降到 0。两步在 3.48% IO 电阻容差下均保持 LVS 正确。最后一条仅由 Innovus 检出的天线位于激活 SRAM 的 `D[28]`，在宏单元放置禁区外加保护二极管后，Innovus 天线计数也归零。这组对照保留了原来的负 setup 余量。上表的时序改善来自独立的增量优化候选。[两条结果线修复](evidence/abi61-pin-access/two-psum.json) · [M3 跨层修复](evidence/abi61-pin-access/wd30-bridge.json)
