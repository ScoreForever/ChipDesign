# ResNet-20 stage 2 无 spill 调度

`s2_b0` 先执行 `c1`，再分 6 行和 10 行生成下采样结果。第一块写入 `c1` 输出与 stage 输入之间的空隙，第二块复用第一块已经读完的输入地址。两个残差 Add 作业从 SRAM 读取连续的 skip。基线为 `dc640e9` 上已经启用 activation 驻留的调度。

| 每帧指标 | 原驻留调度 | 分块调度 | 变化 |
|---|---:|---:|---:|
| Spill 读回与回写 | 8,192 B | 0 B | −8,192 B |
| Activation 载荷 | 215,880 B | 207,688 B | −8,192 B |
| 模型装载载荷，Rice auto | 123,540 B | 123,968 B | +428 B |
| 总载荷 | 339,420 B | 331,656 B | −7,764 B（2.29%） |
| 模型装载次数 | 36 | 37 | +1 |
| NPU 启动次数 | 42 | 43 | +1 |
| 共享 SRAM 峰值 | 15,232 B | 15,232 B | 0 B |

共享 SRAM 容量为 16,384 B。峰值按编译器同一阶段的活跃区间并集计算，计入模型尾区、跨作业保留区和验证 scratch。原调度与分块调度的载荷和 SRAM 数据覆盖同一组 10 帧。 [逐帧对比](evidence/frame_comparison.json)

## 数值回归

以 ResNet-20 的 10 帧 CIFAR-10 fixture 和整数 golden logits 为基准。现有逐层 TiledPlan 与启用分块的驻留调度，在 raw 和 Rice auto 模型装载下均达到 **10/10** 帧 logits 逐位一致。分块调度的 stage 2 在现有 native RTL testbench 上也达到 **10/10** 帧输出逐字节一致，每帧比较 4,096 B。整网 logits 由 SRAM 软件模型运行，native RTL 验证范围为 stage 2。 [整网日志](evidence/regression.log) · [整网回执](evidence/regression.json) · [逐作业 RTL 周期](evidence/stage_cycles.json)

从仓库根目录运行以下命令。默认 fixture 目录为 `build/resnet20_public_vc707`，输入和 plan 文件的哈希见回执。 [Fixture 哈希](evidence/fixtures.sha256)

```sh
python3 software/host/run_resident_resnet.py --frames 10 --rice-matrix
python3 -m unittest software.tests.test_compiler_coopt software.tests.test_mpsse_transport
```

## 整帧延迟估算

用第 0 帧在 `VirtualFtdi` 上重放当前 MPSSE Fast-Stream 主机流程。TCK 为 1 MHz，NPU 核心为 50 MHz，模型使用 Rice auto。Stage 2 使用 native RTL 的逐作业周期。其他 stage 的周期来自已归档的 VC707 XDMA 数据，按各层 tile 数平均。模型包含实际 host 代码发出的装载、启动、状态轮询和确认。0.65 ms 为 USB 往返敏感性假设。 [整帧传输回执](evidence/latency.json) · [XDMA 周期来源](../vc707_pcie_xdma_live_20261121/xdma.json)

| USB 往返假设 | 原驻留调度 | 分块调度 | 每帧节省 |
|---|---:|---:|---:|
| 0 ms | 2,860.749 ms | 2,800.110 ms | 60.639 ms（2.12%） |
| 0.65 ms | 3,040.023 ms | 2,971.584 ms | 68.439 ms（2.25%） |

两种 USB 假设下均少用 60,639 个 TCK，模拟 USB 往返减少 12 次。Stage 2 本身从 307,448 增至 308,965 个核心周期，增加 30.34 µs。表中时间为协议模型估算，未实测目标设备的 USB、主机计算与调度延迟。

## 配对脚本的软件模型试跑

用同一组 10 帧按帧交替执行旧驻留和无 spill 调度。两种调度各预热一帧，随后逐帧计时并对照 golden logits。两种调度均为 **10/10** 帧逐位一致。回执记录了每帧的执行顺序、输出 logits 和主机运行时间。主机运行时间来自 `SramMock`，用于检查脚本的计时和报告流程，硬件性能对比仍以目标接口的实测为准。 [配对试跑回执](evidence/paired_sram_mock.json)

```sh
python3 software/host/benchmark_resident_spill.py --mock
```
