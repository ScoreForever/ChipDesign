# 逐层数据流：K 组错峰调度（2026-11-18）

分支 `exp/flex-dataflow`。增量修改 `npu_program_core` 的 MAC 发射顺序，由编译器逐层选择；
阵列、存储、后处理、结果槽数量均未改动。本记录是候选测量，不含 Vivado 实现、STA 或上板验证。

## 动机：测得的瓶颈

基线（ABI 5.0，`fpga_mem`，9 个打包模型首帧）周期可完整归因为：
MAC 发射 60%、**等结果槽 13.9%**、kernel 准备 ~10%、等权重 8.5%、等激活 3.8%。
kws_l/kws_m 中等结果槽占 26–27%，ecg 26%，mnist 17%。

原因在循环次序 `tile(16 位置) → K 组 → 位置`：一个 tile 的 16 个位置全部在最后一个 K 组的
16 拍内完成，每个完成位置在发射时就预留 4 个结果槽之一，并占用 15 拍阵列延迟 + 4 拍双 lane 排空，
于是每个 tile 末尾 MAC 停顿约 50 拍，而前面各 K 组期间后处理空闲。带融合 MaxPool 的层四个位置共用一槽，
基本不受影响。

深度可分离层（kws/mnist/gtsrb 中占约一半发射）的 12.5% 阵列利用率不是映射选择能解决的：
行广播激活 + HWC 连续 gather 下，每列只能取一行乘积，每次发射至多 8 个有效 MAC，
提高它需要改布局或新增向量单元，不属于本次增量范围。

## 设计

G 个 K 组时，第 t 轮第 g 个 K 组阶段发射 16 位置滑动窗口 `[16(t-1)+e(g), 16t+e(g))`，
e(g) 严格递增、e(G-1)=16。窗口每阶段前移 a_g=e(g)-e(g-1) 个位置，任一位置恰好停留 G 个连续阶段，
因此恰好遇到每个 K 组一次（顺序循环移位，整数累加与顺序无关，结果逐位不变）。
每阶段约 16/G 个位置完成，结果槽需求从每 tile 一次突发变为均匀分布。

硬件只增加：
- 每阶段在原有 kernel_prepare 收尾沿登记窗口起点/长度、离开数 `sk_adv`、进入下标 `sk_fidx`；
- 发射时 first/last 标志与 psum 标签（绝对位置模 16）改为寄存器计数，发射路径不增加加法器；
- 书签：发射到下一窗口起点时把游标存入原有 `tile_*` 寄存器，阶段结束从书签恢复；
- 权重加载按同一公式决定何时停止。

描述符 word13/14（原保留为 0）承载 e(g) 表与使能位，旧模型包行为与周期不变；
新包在旧硬件上因保留位非 0 被拒绝。编码与校验规则见 [ABI 协议](CPU_LESS_CONTROL.md)。

逐层选择（`compile_model(schedule=...)`，默认 `auto`）：Conv/FC、无融合池化、2≤G≤16，且输出位置数 > 16。
阈值来自 RTL 扫描（G∈{2..16}×N∈{1..125}，逐点与 `off` 对比）：N>16 时从不变慢，最多快 24%；
N≤16 只有一个 tile、没有可重叠的下一 tile，额外的 G-1 个部分阶段最多慢 23%（G=16，N=16）。

## 端到端结果

9 个打包模型，首帧，逐 tensor 写回检查全部一致；`off` 在新 RTL 上与原 RTL 的周期、逐算子 trace、
24 项计数器完全相同。

| 模型 | off | auto（fpga_mem） | 变化 | 等结果槽 off→auto |
|---|---:|---:|---:|---:|
| kws_l | 71904 | 61147 | −15.0% | 18774→6888 |
| kws_m | 73570 | 62776 | −14.7% | 20115→8025 |
| mnist_l | 30716 | 27450 | −10.6% | 5172→2470 |
| gtsrb_l | 79636 | 75280 | −5.5% | 7356→1608 |
| ecg | 13794 | 13286 | −3.7% | 3604→2778 |
| har | 15757 | 15565 | −1.2% | 2708→2388 |
| emotion / face / fashion_cnn | — | — | 0.0% | 层均带融合池化或 G>16 |
| 合计 | 420821 | 390948 | **−7.1%** | |

RA1SHD 宏功能模型（ASIC 路径）：合计 416972→387109，−7.2%，逐模型比例一致。
没有任何层变慢。G=7/9 的层（深度可分离、rowpad 首层）等槽几乎清零，单层快 19–24%；
G=5/6 的逐点层只快 6–7%：剩余停顿来自激活 SRAM 单口，读未命中优先，写队列满后反压后处理
（探针：错峰后约 4.1k 拍/次运行后处理被写 FIFO 阻塞）。这属于存储口问题，是后续独立方向。

## 代价（yosys 通用门级，仅 npu_program_core 含阵列与 requant，不含 SRAM）

| | 原 RTL | 错峰 RTL |
|---|---:|---:|
| 单元数 | 69943 | 71743（+2.6%） |
| 触发器 | 19932 | 20090（+158，+0.8%） |
| 最长拓扑路径（级） | 94 | 91 |

不是工艺库综合或 STA；FPGA 时序余量（历史 WNS 0~+0.8 ns）须用 Vivado 重新实现确认。

## 验证

- `run_program_regression.py --packaged-models`：85 项程序测试（含 JTAG、融合/非融合）全部通过；
  新增 5 项错峰拒绝测试（非 MAC 算子、保留位、非法 e 表、融合池化、单 K 组）。
- `profile_fuzz.py` 强制 `schedule=on`：120 个随机模型通过，其中 81 个含错峰层（174 条错峰描述符）。
- G×N 扫描 180 次仿真逐位一致。

复现：

```bash
python hardware/npu/scripts/run_program_regression.py --output build/program_regression --packaged-models --jobs 8
python hardware/npu/scripts/profile_schedule.py --output build/schedule_ab                 # fpga_mem, off vs auto
python hardware/npu/scripts/profile_schedule.py --output build/schedule_ab_asic --memory ra1shd
```

## 未做与后续

- Vivado 实现/时序、ASIC 综合与 STA、上板验收。
- 带融合池化层的错峰（窗口前移需按 2/4 位置对齐）；G>16 层（需更宽 e 表）。
- 每阶段 kernel_prepare（约 10% 周期）可在上一阶段内预计算；激活 SRAM 读写分宏并行。
