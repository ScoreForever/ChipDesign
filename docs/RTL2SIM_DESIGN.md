# ChipDesign 轻量 RTL2Sim 闭环设计

日期：2026-11-30。源码基线：`8e935d014bd72e8e88dfc2fe2151e31855f8e035`。

**状态：设计完成，已实现首版周期模型与评估/DSE 闭环。** 统一初态下 44 用例、611,785 拍与生产 RTL 的规定事件及 24 counters 零差异；现有主机回归最大周期误差低于 1%。已有候选进程沙箱、串行版本选择及小规模 RTL 验证的编译搜索；完整自动校准/Sim2RTL 尚未完成。本文的完整接口、速度门槛和未实施部分仍是目标，证据及限制见 [实施记录](RTL2SIM_IMPLEMENTATION.md)。生产 RTL 和编译器未变；回归增加 Package 注入，并修复 Recorder 按旧 8 KiB 范围读取输出的错误。

## 1. 目标与精度契约

实现一个 Python 起步、可按性能证据迁移热点到 C++ 的周期级执行模型，读入真实编译模型包，在固定硬件配置和初始状态下预测核心周期、24 项性能计数器、逐描述符摘要及关键事件序列。用冻结 RTL 参考定位缺失机制，让编码 Agent 迭代修正模型；稳定后服务编译调度搜索。

三个层次分别验收，不能相互替代：

| 层次 | 判据 | 可以作出的声明 |
|---|---|---|
| 功能正确性 | 现有独立逻辑 reference 与 RTL 的每次物化张量写回比对通过 | 该 RTL 用例输出正确；不代表时序模型正确 |
| 性能接近 | 每个测试的总周期/逐层周期误差及尾部误差在门槛内 | 在声明负载范围内可作性能估计 |
| 周期精确 | 相同起始状态下，总周期、全部计数器、逐层边界及规定的接口事件在同一边沿完全相同 | 在指定配置、支持域及已覆盖事件上逐周期一致；不等于形式等价 |

24 个聚合数不能唯一恢复内部执行顺序，单靠计数器拟合无法证明周期精确。轻量化来自用 token/队列表达时序、复用既有验证和按需抓 trace，不来自省略决定背压的状态。

首版目标域：ABI 5，固定 8×8、TILE=16，INT4 权重，i4/u4 激活与现有 i32 中间结果，普通/深度 Conv、FC、MaxPool、AvgPool、Add、ReLU、Requant，现有合法融合及错峰调度。先认证 `fpga_mem`，再独立认证 `ra1shd`；`behavioral` 也有独立配置，不能混入二者的误差汇总。

当前代码还存在 Exit、INT2 权重、驻留张量/跨任务复用等扩展。首版须检测并返回 `UnsupportedFeature`，扩展完成后逐项解锁；ABI 号相同不代表时序能力相同。尤其 Exit 的控制流依赖数据，不能在纯 token 模式下假装支持。

核心测量窗口沿用 `cycles`/`perf_active`：排除 MODEL_COMMIT 预验证，包含执行期间描述符读取、参数准备、计算、后处理与必要 drain。模型/输入上传、输出下载、JTAG/PCIe、主机轮询时间另列，不并入核心周期；它们对缓存初态的影响仍需重现。面积/频率/功耗使用独立综合/STA/物理证据，模型不输出伪 PPA。

## 2. 可复用的基础与本次核对

| 现有文件 | 在闭环中的用途 |
|---|---|
| [npu_program.py](../software/host/npu_program.py) | `Package(image, manifest)`、`compile_model()`、独立逻辑 `reference()` |
| [npu_fastref.py](../software/host/npu_fastref.py) | 支持范围内的批量功能参考；不提供时序 |
| [run_program_regression.py](../hardware/npu/scripts/run_program_regression.py) | fixture、真实主机命令、每次逻辑写事务检查、两次推理和结果提取 |
| [sim_build.py](../hardware/npu/scripts/sim_build.py) | 统一 filelist、存储配置、trace defines 与被测源文件清单 |
| [profile_bottlenecks.py](../hardware/npu/scripts/profile_bottlenecks.py) | 24 个名称、互斥 MAC 周期归因、K/OC/复用率/尾部扫描 |
| [profile_schedule.py](../hardware/npu/scripts/profile_schedule.py) | `off/auto/on` 调度 A/B、逐层周期 |
| [tb_npu_program.sv](../hardware/soc/sim/tb/tb_npu_program.sv) | 握手检查、队列上界、32 个覆盖 bin、双宏冲突与输出检查 |
| [npu_program_core.sv](../hardware/npu/rtl/npu_program_core.sv) | 调度、预取、槽位、后处理与计数事件定义 |
| [npu_activation_store.sv](../hardware/npu/rtl/npu_activation_store.sv)、[npu_model_store.sv](../hardware/npu/rtl/npu_model_store.sv) | 缓存、写合并、RMW、模型旁路及配置差异 |
| [npu_trace_capture.sv](../hardware/npu/rtl/npu_trace_capture.sv) | 逐算子摘要和按 PC/offset 选取的 1024 拍波形窗口 |

本次使用现有 `sim_build.compile_program_tb()` 和 `regression.simulate()`，对 cnn/slot_pressure、融合开关、两种存储配置采集了 8 个配置，每个连续推理 2 次。全部保留既有逐写回、计数器和 trace 摘要断言，均通过。未运行整套单元/负例/板测。

| 工作负载 | 融合 | fpga_mem 两次核心周期 | ra1shd 两次核心周期 |
|---|---|---|---|
| cnn | 开 | 571 / 570 | 518 / 517 |
| cnn | 关 | 1656 / 1656 | 1507 / 1507 |
| slot_pressure | 开 | 446 / 446 | 421 / 421 |
| slot_pressure | 关 | 2373 / 2373 | 2324 / 2324 |

机器可读结果、构建设置与源哈希见 [reference_smoke.json](validation/rtl2sim_design_20261130/reference_smoke.json)。这些数只证明参考采集可复用，没有测量高层模拟器精度或加速比。

## 3. 整体闭环与模块接口

```mermaid
flowchart LR
  P[编译模型包与输入场景] --> R[冻结 RTL 参考采集]
  P --> S[候选时序模拟器]
  R --> O[只读参考库]
  O --> C[独立比较器]
  S --> C
  C --> D[首个偏差与诊断实验]
  D --> A[Agent 修改模型实现]
  A --> S
  C --> V[验证集选择]
  V --> H[封存测试与 DSE 排序验收]
  H --> M[带能力声明的模型版本]
  M --> E[编译器外部调度搜索器]
```

外部 seam 放在“已编译 Package → 性能结果”，避免复制编译器融合/布局逻辑。模拟器从二进制描述符解码执行语义，以 manifest 做交叉检查、解释和映射；不能只按原始 JSON 推断物理算子数或物理地址。模块的 Interface 保持一个主要入口，复杂资源状态留在 Implementation 中：

```python
# 完整目标接口；当前 API 是 simulate(package, memory=..., trace=...)。
result = simulate(request: SimulationRequest) -> SimulationResult

# request
# package: Package（image + manifest，先检查二者一致性）
# target: TargetConfig（RTL hash、defines、memory、tile、时序契约版本）
# scenario: SessionScenario（准备过程、输入、两次运行及两次之间的操作）
# initial_state: StartState | None（默认由 scenario 推导，禁止暗含“全空缓存”）
# trace: None | TraceWindow（run_id、pc、起始周期、最大长度）
# max_cycles: 明确的终止上限

# result
# status: ok / unsupported / invalid / timeout
# runs: [{cycles, counters[24], operators[], event_digest, final_state}]
# identity: model_hash / target_hash / case_hash / initial_state_hash
# coverage: 已执行能力与认证域；探索配置必须标记 experimental
```

正常结果是确定性数据，函数不在内部启动 RTL、读取参考周期、访问网络或修改工作区。模型超时/不支持时不能返回貌似可信的周期。外部搜索器判断是否回退到 RTL。

目录设计（多数入口已实现；scenario.py 的完整主机前史仍待补齐）：

```text
software/host/npu_cycles/
  __init__.py          # simulate + 请求/结果类型
  core.py              # 周期内核、序列器、gather、bank、槽位、后处理
  memory.py            # 真实存储协议和三种构建配置
  scenario.py          # 起始状态及主机事务前史
hardware/npu/scripts/
  rtl2sim_collect.py   # 调用现有回归，生成冻结参考库
  rtl2sim_compare.py   # 独立计数、事件比较、错误定位
  rtl2sim_loop.py      # 串行迭代、预算、候选选择与日志
software/tests/
  test_npu_cycles.py   # 按公开 Interface 做差分与反例测试
docs/validation/rtl2sim/<rtl-hash>/<suite-hash>/
  target.json / cases.jsonl / results.jsonl / hashes.json
```

首版不引入 CHIA/集群/多 Agent 管理系统；一个串行驱动、JSONL 清单、内容寻址文件已足够。中间事件使用固定字段 tuple/整数 token，避免每个 PE、每个信号都建对象。先 profile，再决定是否迁移热点。

## 4. 时序模型需要保存什么

| 私有状态集合 | 必须保留的控制状态与行为 | 可以省略的开销 |
|---|---|---|
| 序列器 | PC、描述符逐 word 读取、参数读取、SETUP/DERIVE、kernel_prepare、NEXT、drain；物理 PC 与逻辑层映射 | HDL 表达式求值和无关调试寄存器 |
| 地址/gather | kernel/位置/K 组游标、padding mask、连续/标量 gather、字边界与返回状态 | 数据独立路径中的实际激活算术 |
| 权重预取 | 两个 bank 的 ready/归属/inflight；深度 3 的请求与响应队列；零行补齐、窄通道与 depthwise 复用 | 逐 PE 权重乘法 |
| MAC 与部分和 | 每次 issue 的 position、bank、first/last、slot tag；阵列到达时间；psum 生命周期 | 在支持域内可用 token 表示数值累加 |
| 结果/后处理 | 4 个结果槽的提前预留、ready、释放；双 lane / i32 单 lane；Requant 固定流水；8 项 core 输出 FIFO 与在途 credit | 大规模张量数值存储 |
| 存储 | 两颗 8 KiB 1RW SRAM；64 B 直映读缓存；8 项 nibble 写合并队列、掩码、forwarding、跨字、RMW、flush；模型 side port | 与时序无关的数据位翻转 |

这里有两个独立的深度 8 队列：core 输出 FIFO 和 SRAM 写合并队列。后者可以把多次逻辑写合并为一次物理写。把它们折成“写延迟=常数”会丢掉错峰调度改善背压的原因。

MAC 内部可用定长退休环实现。阵列参数 `LATENCY=ROWS+COLS-1=15`；必须用孤立一次 issue 的边沿实验确定“阵列 out_valid 可见”和“core 消费它”的时间，不凭公式给整个核再任意加/减一拍。同理，Requant 的四级管线与输出入队边沿要分别对齐。

存储必须照现有仲裁表达：模型旁路可以与另一宏的激活物理访问同拍进行，同宏互斥；side 等待一拍后有 claim 行为。激活缓存命中、读 miss 优先、队列接近满时写优先、孤立 nibble 的 RMW 与层间 drain 都影响周期。FPGA 路径含模型响应寄存级和 model_base 就绪条件，不能套用 ASIC 路径常数。

### 时钟边沿约定

每拍先从同一份旧状态计算组合握手和事件，再一次性提交下一状态：

```text
S[t] → 计算 core/store/array 的组合输出与 handshake
     → 观测器采样 edge[t] 前的信号
     → 各模块算出 next state（均只读 S[t]）
     → 同时提交 S[t+1]
```

禁止靠 Python 函数调用顺序让“本拍释放的结果槽”或“本拍写出 FIFO 的 credit”提前可用。组合输出的依赖按实际 RTL 有向关系求值；确有组合直通要明确建模，不能一律延迟到下一拍。

首版逐拍推进。随后仅在可证明没有新仲裁、握手、流水结果或计数状态变化的区间跳时；跳过区间要解析累计等待与最大连续停顿。所有加速版必须与朴素逐拍版逐用例一致。

### 数值与时序的独立性

首版 token 模型只预测地址/掩码/事件时间，不宣称复现输出数值。RTL 的数值仍由 `npu_program.reference()` 独立检查；模型不得用黄金答案的周期或 RTL 发射时间驱动自己。

固定控制流下允许忽略乘加数值，因为访存顺序与数据值无关；描述符、形状、地址、掩码、数据格式和融合标志必须真实。需要数据决定控制流的 Exit 留到后续引入数值执行后认证。若采用参考函数生成数据辅助调试，不能再把它与同一参考的相等当成第二份独立功能证据。

## 5. 24 项计数器的精确契约

来源为 `npu_program_core.sv` 的 `perf_*`，名称沿用 `profile_bottlenecks.py`。地址是 `0x100 + 4*index`，counter ABI 为 `0x00010018`。以下均以执行 active 范围内采样为准。

| index | 名称 | RTL 计数语义与模型注意点 |
|---:|---|---|
| 0 | active_cycles | `state != IDLE && !checking` 的拍数；应等于核心 cycles |
| 1 | model_requests | `m_valid && m_ready`；逻辑读取请求数 |
| 2 | model_stall_cycles | `m_valid && !m_ready`，不是所有模型加载耗时 |
| 3 | model_max_stall | 上一事件的最大连续长度，不是累加量 |
| 4 | model_responses | `m_rsp_valid`，按 RTL 的 valid 计，不擅自改为其他握手 |
| 5 | model_wait_response_cycles | `perf_m_pending && !m_rsp_valid`；pending 是单 bit，非 outstanding 数 |
| 6 | activation_requests | `a_valid && a_ready`，不是物理 SRAM 读次数 |
| 7 | activation_stall_cycles | `a_valid && !a_ready` |
| 8 | activation_max_stall | 上一事件的最大连续长度 |
| 9 | activation_responses | `a_rsp_valid` |
| 10 | activation_wait_response_cycles | `perf_a_pending && !a_rsp_valid`，遵守 RTL 的 pending 更新 |
| 11 | writes | core `write_fire`：逻辑写接受次数，非 SRAM 写命令数 |
| 12 | mac_issues | `issue_fire`：每次向量发射，不是有效标量 MAC 数 |
| 13 | mac_wait_activation_cycles | perf_mac 且 slot 可用、目标 bank ready、gather 未满 |
| 14 | mac_wait_weight_cycles | perf_mac 且 slot 可用、目标 bank 未 ready |
| 15 | mac_wait_slot_cycles | perf_mac 且 slot 不可用；等待归因最高优先级 |
| 16 | kernel_prepare_cycles | EXECUTE/mac/issue_more 且 kernel_prepare |
| 17 | result_slots_peak | 4 个 slot_busy 的和的峰值；含已预留但未出阵列的槽 |
| 18 | weight_banks_peak | 两个 bank_ready 的和的峰值；不是所有 bank 活动的峰值 |
| 19 | inflight_peak | 两 bank inflight 之和的峰值 |
| 20 | post_lanes | 实际每次 `post_fire` 加 1；双 lane 同发也只加 1，名字不等于标量 lane 数 |
| 21 | gather_contiguous_groups | `perf_gather && mask!=0 && contiguous`；按采样条件计数 |
| 22 | gather_scalar_groups | `perf_gather && mask!=0 && !contiguous`；按采样条件计数 |
| 23 | gather_zero_groups | `perf_gather && mask==0`；按采样条件计数 |

实现要求：

1. 采样寄存器先锁存事件，下一拍在 `perf_sample_active` 下累加；结束后再推进到计数器稳定，但这一步不额外增加核心 cycles。reset 或 IDLE 中 validate/run 清零。
2. pending 的更新顺序为“请求接受置 1，否则响应到达清 0”；同拍请求/响应时请求优先。权重可有 3 个请求在途，counter 5 不能替代真实 outstanding 积分。另加诊断计数可以用新名字，不能偷偷改变 ABI 语义。
3. MAC 等待归因互斥优先级为 slot → weight → activation。`other = c0-c12-c13-c14-c15-c16` 应非负，涵盖描述符、独立算子、排空等剩余周期；不得再把 c2/c5/c7/c10 加入这个分解，它们与前者重叠。
4. gather 21–23 是条件采样，不未经核对改为“成功取数一次”。全局峰值不是逐算子峰值的和。
5. 比较器持有独立、版本化的事件规约；从模型事件重算计数，与模型报告及 RTL 同时比较。Agent 不得修改正式计分规则。
6. 32-bit 计数 wrap 必须明确。首版验收限制运行长度小于 `2**32`；长运行单独验证，不用负的 other 解释溢出。

## 6. 初始状态、参考记录与观测层次

### 起始状态不能用 cold/warm 两个布尔值代替

既有 `simulate()` 是“上传并验证模型 → 输入事务 → 推理 → 读结果/读状态 → ACK → 再输入并推理”。预验证会读写 provenance scratch；主机输入写和输出读会改变缓存/队列。第一次正式推理也不必是完全空缓存，第二次更不等于重复一次 reset。

采用两步支持：

- **A，规范化核心场景**：定义已验证配置、确定 SRAM 内容、空缓存/队列、无在途请求的显式 `StartState`。专用测试台在同一状态启动核心，用于先对齐核心与存储小实验；此时不能声称重现现有端到端回归的 cold/warm。
- **B，现有回归场景**：模拟准备事务在共享存储产生的效果，包括 MODEL_COMMIT 检查、输入写/flush、读输出与重复运行；不计入核心周期。按原生主机命令的顺序与必要空闲拍重放，模型自己推导初态。无需模拟 JTAG 引脚或 PCIe，但必须保留影响存储状态的事务及间隔。

调试可只读导出 RTL 的起始状态，用来定位准备阶段误差；最终集成验收必须去掉该依赖，由同一公开场景在模型中生成状态。模型部署和 DSE 不得依赖为每个候选运行 RTL 获取缓存快照。随机背压场景须给双方同一确定事件表，并记录 seed；不能只给相同 seed 却在不同调用次数下推进随机数。

### 参考库身份

每条 Case 的身份包含：RTL/filelist/TB/宏模型 hash、编译器与观测器 hash、工具版本、所有 defines/参数、存储模式、Package image hash、输入 hash、scenario/initial-state hash、融合和调度设置、随机 seed、重复运行序号。运行前后重新检查源哈希；有变更则整次采集无效。

每条 Result 保存：PASS/FAIL、`cycles[run]`、`performance[run][24]`、`operator_trace[run][pc][8]`、写回检查状态与次数、覆盖 bin、完整日志 hash 和事件 trace 的索引/hash。可跨机器复用相同身份的 RTL 结果；不为每次 Agent 修改重新跑全部 RTL。

已有摘要的 8 word 顺序为 start/end/descriptor/flags/wait_activation/wait_weight/wait_slot/mac_issues。普通顺序程序应从 0 开始、相邻边界衔接、最后 end=cycles；三种 wait 和 issue 的逐层和应等于全局。未来 Exit/跳转程序需另设执行实例序列，不能沿用“每个物理 PC 恰执行一次”的假设。

### 三层观测与差异定位

1. **常规层**：24 counters + 逐算子摘要 + 写回检查 + 现有 COVER bins。一般训练运行关闭波形 RAM，保留摘要。
2. **窗口层**：有差异时先定位最早不同描述符，再按 PC/offset 抓现有 1024 拍窗口；与模型同一时间坐标比较，不能用动态时间伸缩隐藏插入/丢失周期。窗口不足就分段重放，起始状态保持相同。
3. **诊断层**：现有 128-bit trace 不包含全部存储内部状态。在仿真 TB 加可开关的被动日志，包含每拍 core/store 状态、m/a 请求与响应、逻辑写地址/掩码、issue/retire tag、slot、bank、两级写队列占用、side_fire/claim、sram_en/we/bank/address、RMW、cache hit、flush/idle。每拍记录零事件也要保留时间，或对稀疏 trace 增加完整长度/idle 区间描述。

拟议诊断输出是新增的 TB 观测，不增加芯片生产 CSR。观测器必须在上升沿前采样旧值，与 `trace_sample` 一致；不允许采到部分 nonblocking assignment 已提交后的混合状态。exact 验收对所有有限验收用例流式比较规定事件，可只保留摘要和首个差异窗口；“只看几个窗口一致”不满足该验收。

## 7. 自动校准：修改机制并保留独立评估

一次迭代流程：

1. 从已通过候选中选择父版本，固定目标、训练集、验证集、计数规约及预算。
2. 跑模型、与缓存 RTL 结果比较，先查输入/版本/起始状态是否相同。
3. 诊断顺序：请求/写/issue 数量 → 第一个事件时间 → 互斥等待归因 → 峰值/逐层周期。工作量不相同先修功能调度解释，不能用延迟常数抵消。
4. Agent 阅读目标 RTL、公开训练 trace 与过去实验记录，提出一个具体机制假设；需要时申请只针对该假设的训练微基准，由采集器执行。
5. 修改模拟器内部状态转移并跑训练；比较器重算事件与指标，执行旧用例防回退。
6. 独立评估进程运行验证集。默认按门槛接受：支持域/接口合法、功能参考仍 PASS、工作计数通过、逐事件差异减少，之后才比较周期误差与速度。
7. 达到候选发布门槛后冻结模型，运行一次封存测试和 DSE 验收，产出报告及能力声明。

初始资源预算建议：每轮至多 1 个语义修改、20 分钟；一次 campaign 至多 20 轮或 4 小时，以先到者为准。连续 3 轮无改进则终止该次 campaign、保存最优版本和未解释差异。预算可配置，以上不是耗时承诺。小实例若模型速度不达标，应先 profile，不能通过丢弃错误用例来换速度。

若修正真实机制导致短期总误差变大，允许建立独立 exploration 候选：记录原因、对应 RTL 依据、新通过的诊断实验和最多 3 轮期限。它不替代发布最优版本，不豁免验证；到期仍不改善则归档。这保留论文 KEEP 的用途，同时限制无限保留错误候选。

### 防止模型“把指标拟合对”

- Agent 可编辑 `npu_cycles` 实现和自用诊断用例；冻结 RTL、正式比较器、参考库、验证/封存清单在其进程外且不可写。
- 普通本地不同目录只能防误改，不能形成安全隔离。若要称为严格隐藏测试，采用独立进程/账户或沙箱挂载，验证输入和参考仅在评估器可读；对不可信模拟器代码还需无网络、无额外文件读写的执行限制。
- Agent 得到训练细节；验证仅用于父候选选择和固定汇总。封存集不参与选择，不返回逐用例误差。若用封存失败修模型，该批用例转入训练，并重新封存新测试，明确不再把旧批次当最终泛化证据。
- 不允许按 benchmark 名字、package hash 或模型家族写修正系数；不允许吞掉 timeout/异常或改变支持域来抬高分数。任何支持域收缩均单列，并对共同支持域作比较。
- 固定资源尺寸来自 RTL 参数，不通过回归拟合；“校准”主要是修复遗漏状态、仲裁、边沿语义。未知宏延迟若需测量，使用独立接口实验确定后冻结。

## 8. 工作负载与验收门槛

### 训练/验证/封存划分

先建立结构分组清单，再运行实验。相同网络拓扑的权重种子、输入帧、融合开关、调度开关、cold/warm 以及存储配置变体必须在同一组，防止把近似重复当泛化；分别统计不同硬件 target 的结果。

训练包含机制覆盖的微基准和少量真实网络；验证包含不同形状组合与完整网络；封存包含独立网络家族、未见边界组合、地址布局和随机种子。每个集合都要有可支持的机制，不能把训练从未出现的整类算子只放入封存后将失败解释为“泛化差”。已被 Agent 看过的仓库 fixture/模型应视为公开数据，不能包装成隐藏集。

| 机制 | 高信息量的实验与边界 |
|---|---|
| 发射/阵列 | one_mac、K=1/7/8/9/16/64/1024、OC=1/7/8/9/16；单次与连续发射 |
| gather | 连续/跨字/标量、rowpad、padding 全零、stride、depthwise、矩形与 1D 核 |
| bank/预取 | 低空间复用 FC、反复切 bank、3 请求在途、响应与消费同拍、在途 bank 禁止覆盖 |
| 结果槽/后处理 | slot_pressure、i32 对比 packed 输出、窄尾通道、slot 满、输出 FIFO 满 |
| 存储 | 同宏冲突/异宏并行、cache hit/miss/替换、跨 8192 B、奇数 nibble RMW、队列 urgent、read-before-write、flush |
| 调度 | K 组 G=1/2/7/8/9/16/17，N=15/16/17/31/32/33；off/on/auto；融合池化合法性 |
| 整网 | cnn、TinyCNN、kws、mnist 等公开训练候选，加未见网络组合；冷/热和层间 SRAM 复用 |
| 初态/协议 | reset 不清 SRAM、validate scratch、输入提交、读输出、重复任务、随机背压 |

复用现有 `fixtures()`、`workloads()`、`limit_workloads()` 与 32 bins；缺少的调度/初态/trace 一致性覆盖补在测试台与清单。负例与超时用来证明明确失败，不参加性能误差均值。当前 scalar `schedule` 接口是全模型设置，逐层候选和自定义 e(g) 是后续扩展，不能当作已支持功能。

### 具体门槛（提议，非当前实测）

定义每例 `e=abs(Csim-Crtl)/max(1,Crtl)`；分别报告 median、P95、max、每种算子/存储/初态的分组结果和失败数量。不得只报一个全局几何平均。

| 关卡 | 通过条件 |
|---|---|
| G0，数据可信 | 源哈希一致；同一场景重复采集完全一致；既有逐写回与握手检查通过；每个用例都有显式支持/拒绝结果 |
| G1，机制可解释 | 机制微基准逐周期事件、全部计数器、边界完全一致；覆盖对应 bin；反例能够被比较器检出 |
| G2，性能模型候选 | 支持域内工作计数准确；整网 median≤1%、P95≤3%、max≤5%；逐层 max≤5%；与 0 对应的事件必须正确为 0。尚不称周期精确 |
| G3，周期精确认证 | 有限认证集所有用例 cycles、24 counters、operator 摘要、规定事件逐拍零差异；初态由模型自行生成；实测覆盖清单与 target hash 一起发布 |
| G4，DSE 可用 | 固定候选集下，选择 regret 的 median≤1%、P95≤2%、max≤5%；不支持/回退率、持平处理和速度同时报告 |

G2 中“工作计数”沿用现有回归的 indices `{1,4,6,9,11,12,16,20,21,22,23}`。等待类另报告逐项绝对差和 `abs(diff)/max(1,Crtl)`；候选阶段提议每项不超过整网周期 3%，峰值误差≤1，并显示所有非零差异；G3 全部改为零容差。counter 0 以及每层周期受更严格的对应周期门槛约束。

反例测试至少包括：模型响应人为多一拍、错误让同宏双访问并行、结果槽提前释放、每次推理强制清缓存、把 post_lanes 翻倍、误把响应等待计成 outstanding 积分。修改候选副本，要求独立比较器在针对性用例上明确失败；仅“测试能通过”不足以说明判据有效。

速度目标先设为相同工作负载纯运行时间相对 `vvp` 中位数 ≥10×，与 G3 一起实测；不是交付保证。另报 P95 延迟、内存、构建时间、包编译时间、准备场景耗时和包括 RTL finalist 验证的 DSE 总时间。一次性 RTL 参考采集成本摊销单列，不能算入每次候选 RTL 时间夸大加速。

## 9. 编译调度搜索如何接入

先做外部 `search_schedule(model, target, objective)`，输出候选 Package、模型预测和 RTL 复核结果。`compile_model()` 保持确定性编译职责；搜索器显式调用它生成 `schedule=off/on/auto` 与合法融合组合。auto 与 on/off 生成相同二进制时按 image hash 去重。

首轮只改变编译器实际支持的设置：固定 8×8/TILE=16、合法融合开关、全模型 schedule。`fuse` 的可选集合/节点标志可以扩大融合候选；逐层 schedule、自定义错峰表和存储布局搜索先增加显式编译接口及校验。TILE=8 属硬件构建变体且现有 skew 要求 TILE=16，不能当运行时 knob。预取队列深度、PE 规模、端口数属于硬件探索，未落到 RTL 并重新认证前只能标为 experimental。

候选必须重新编译包和内存布局，重新生成对应启动场景；融合会改变模型区尺寸/激活分配，不能给所有候选复用旧地址 trace。真实运行如果是单次冷启动就优化该场景；若已知重复运行比例 p，可优化 `p*Ccold+(1-p)*Cwarm`，比例要由使用场景给定。

模型先筛选；初期把预测最好的 3 个候选及当前基线送 RTL，收益接近已知误差范围时扩大 finalist。固定评估用的小候选集应全部跑 RTL，计算真实最优 `C*` 和 `regret=(Cchosen-C*)/C*`，不能只测 finalist 就声称全局最优。候选周期完全相同视作并列，报告有明显差距的 pairwise 排序准确率。

前一方案“等槽少了”并不保证整网更快：新增权重读/换层开销可能抵消收益。对错峰，要求同时预测等槽减少、权重和激活等待的转移及整网变化；对未来行缓冲，要求同时记录减少的中间写回和增加的权重重装载。后者缺少对应 RTL 时只形成假设，不能借用旧模型的 G3 认证。

## 10. 分阶段实施与完成条件

| 阶段 | 交付 | 进入下一阶段的条件 |
|---|---|---|
| M0 参考采集 | target/case/result 格式；冻结计数规约；从现有回归导出数据与 COVER | G0，起始状态可复现；本次冒烟仅证明现有链路可用 |
| M1 微机制 | 存储模块、单 issue 退休、权重 bank、结果槽/后处理；规范化初态 | 对应 G1；所有已实现参数由 RTL 支撑 |
| M2 核心程序 | 解码真实 Package，普通 Conv/FC、七算子、融合、off/on，逐算子 trace | 支持域逐步扩大；拒绝能力明确；G1 + G2 |
| M3 集成与校准 | 完整准备场景、两次推理、第二种存储、串行 Agent loop | G3；隐藏评估与公开训练边界可验证 |
| M4 调度搜索 | 外部编译搜索器、finalist RTL 验证、regret/成本报告 | G4；无支持域之外的自动推广 |

优先实现存储和结果槽，而非先堆大批算子延迟公式。它们直接决定错峰/融合/预取的收益方向。每阶段只要求其声明子域通过；新增算子前先为它加入能推翻错误模型的微基准。

一份发布记录至少包含：模拟器 commit、目标 RTL/config hash、支持域、训练/验证/封存版本、精度层次、逐分组结果、未解释偏差、速度与 DSE regret。RTL 增量变化时先跑旧模型与新参考，按首个差异定位，再修模型；新 target 未重新认证时显式提示 stale，不继续复用原证书。

## 11. 与 BOOMerang 的对应及研究问题

借鉴的是“以 RTL 为基准，生成可编辑的高层执行模型，用独立评测持续校准”的工作方式。本文将 CPU IPC 换成 NPU cycles/资源事件，并用本项目已有计数器和回归降低评估搭建成本。论文的约 3% 聚合 IPC 对齐不是逐拍等价，也不是本设计的预期实测值；Medium→Mega 一轮迁移仅是论文特定配置的观察。

可检验的研究命题：**资源事件监督能否帮助轻量模型在未见形状和配置上保持调度排序，从而减少 RTL DSE 成本？**

建议在实现后做三组同预算对照：固定解析周期公式；Agent 仅用总周期反馈；Agent 用总周期+24 counters+事件差异反馈。统一输入、目标、训练/封存、Agent 预算，报告误差、regret、RTL 调用量、总墙钟时间、迁移时的修复迭代数。另将“计数器”与“计数器+事件”分开消融，以判断 trace 的增益。比较器和封存用例独立，任何结论均限于实测支持域。

不能预先断言事件监督一定有效；例如聚合周期已经足以区分候选时，增加 trace 可能只增加成本。这个对照实验将工程工具与可发表的研究论证连接起来。
