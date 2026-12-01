# RTL2Sim 实施记录

日期：2026-11-30。设计见 [RTL2SIM_DESIGN.md](RTL2SIM_DESIGN.md)。已实现轻量周期模型、隔离评估、串行版本选择和编译 DSE；完整四阶段目标仍在进行。

## 实现与边界

| 文件 | 当前行为 |
|---|---|
| `rtl2sim_collect.py` | 准备分层套件、封存源码/输入哈希，调用原数值回归采集 cycles、24 counters、逐算子 trace 和覆盖率 |
| `npu_cycles/core.py` | 描述符/参数读取、prepare/gather、深度 3 权重预取、双 bank、15 拍 MAC、4 个结果槽、4 拍 requant、写 FIFO、drain |
| `npu_cycles/memory.py` | 双单口 SRAM、64 B 缓存、8 项写合并队列、RAW/RMW、跨字、side 仲裁、dirty/base_ready、FPGA 响应寄存 |
| `rtl2sim_core_check.py` | 在统一初态下与原样生产 RTL 比较 23 个规定信号和 24 counters |
| `rtl2sim_sandbox.py` | macOS deny-default 沙箱；只带入候选快照和一个二进制包，拒绝外部文件读取、写文件、联网和子进程 |
| `rtl2sim_compare.py` | 原始逐例/计数器误差、几何平均对称比值、median/P95/max；1% deadband 仅供搜索 |
| `rtl2sim_loop.py` | 代码快照、父代、训练详细反馈、验证聚合评分、哈希链日志、选中版本一次性留出审计 |
| `npu_dse.py` / `rtl2sim_dse.py` | 有预算的融合/错峰/张量布局搜索；编译器检查生命周期、容量和别名合法性，RTL 独立验证候选的全部数值写回 |

首版支持固定控制流 ABI 5、8×8/TILE=16、INT4 权重与 i4/u4/i32 激活；Exit/INT2 未支持。模型读取二进制描述符，使用时序 token，不读取 RTL 答案、不计算乘加数值，也不代替独立数值 reference。

当前 API：`npu_cycles.simulate(package, memory='fpga_mem', trace=False)`。初态明确是镜像已驻留、缓存/队列为空。`simulate_baseline()` 保留 Iteration 0。上传、验证 scratch、输出下载和连续运行的缓存前史还未完整重现。

## 精度证据

统一初态完整差分：**44 个用例（含 7 个发布网络）、611,785 拍，23 个规定事件字段与全部 24 counters 零差异**。这是指定范围内的逐周期一致，不是形式等价或所有配置认证。无效请求的地址及部分 idle ready 线被归一化，不比较无意义 idle 地址。

额外差分覆盖 forced-on 错峰、关闭融合和 behavioral 存储。存储模块另有 7,500 拍激活存储 + 9,000 拍共享包装器随机差分，覆盖三种存储构建、所有存储状态、同宏冲突、异宏并行、响应保持和 dirty/重定位。

与真实主机冷/热回归比较：

| 公开分组 | 配置 / 推理 | 几何平均对称周期比值 | 最大周期误差 | 总周期完全相同 |
|---|---:|---:|---:|---:|
| Train | 22 / 44 | 1.00032854 | 0.9288% | 39 / 44 |
| Validation | 6 / 12 | 1.00014608 | 0.1754% | 11 / 12 |
| 预留真实网络组 | 9 / 18 | 1.00008973 | 0.0434% | 10 / 18 |

三组误差中位数均为 0，全部预测含完整 24 counters。剩余偏差主要体现在激活等待，符合初始缓存状态差异；完整前史尚未逐拍重现，因此这些主机场景只能声明性能接近，比较器保留 `cycle_exact_certified=false`。

Iteration 0 的训练/验证中位误差曾为 88.20% / 62.39%。当前模型由本次编码迭代实现；控制器的两版本记录验证选择流程，**不构成“全自动 Agent 从零一次生成”的实验**。

本机沙箱模型评估耗时 train 2.10 秒、validation 0.55 秒、公开网络组 4.46 秒。RTL 采集包含上传、数值检查及每包两次推理，而模型只运行一次统一初态，不能直接声称 100×–1000× 同工作量加速。

摘要、源哈希、事件 digest、比较报告和迭代记录见 [周期模型证据](validation/rtl2sim_cycle_v1_20261130/normalized_summary.json)。相关自动测试累计 26 项通过：采集/增量/控制器/沙箱 15、模型 8、DSE 2、记录器边界 1。

## 编译 DSE 首轮结果

每例最多 24 个唯一包，搜索融合策略、off/auto/on、逐层合法 K-group offset、32/64/128/8192 字节布局位置。这是有限贪心搜索，不声称全局最优。

| 用例 | 实际候选数 | RTL 默认 → 选中周期（第一次） | 实测加速比 |
|---|---:|---:|---:|
| strided | 13 | 650 → 647 | 1.00464× |
| slot_pressure | 5 | 446 → 446 | 1.00000× |
| dwconv | 18 | 1798 → 1796 | 1.00111× |
| residual_add | 12 | 931 → 919 | 1.01306× |

默认包与排名前两名均通过原 RTL 全写回数值验证，每包连续两次推理。所选包在已验证候选中的 regret 为 0；未验证候选的真实排名未知。最大预测误差低于 1%。额外验证非均匀早发 offset：预测 718、RTL 718/714 cycles，数值正确。详见 [DSE 结果](validation/rtl2sim_cycle_v1_20261130/dse_smoke.json)。

全部七个发布网络已完成 DSE：ECG/HAR/GTSRB/KWS-L/KWS-M/MNIST-L 各 24 个唯一候选，Fashion-CNN 为 12 个（去重后）。排名前两名与默认包均通过 RTL 数值回归，七网都保留默认包，没有发现额外编译收益。详见 [ECG/HAR](validation/rtl2sim_cycle_v1_20261130/dse_networks.json)及[其余五网](validation/rtl2sim_cycle_v1_20261130/dse_remaining_networks.json)。未将微基准收益外推为整网收益。

DSE 暴露了旧 Recorder 的地址范围错误：普通输出读仅覆盖 `0x20000..0x21fff`，第二宏首字返回 0，burst 路径正常。已扩到完整 16 KiB，增加边界失败→修复测试；生产 RTL 未改。修正后重新封存并采集 74 次参考推理，全部通过，cycles/24 counters 与原参考逐例一致；新 seal 与隔离复评见 [reference_v2](validation/rtl2sim_cycle_v1_20261130/reference_v2/train_summary.json)，旧证据保留原 hash。

## 复现

仓库根目录运行，每次使用新的输出目录。需要 Python、Icarus/vvp；隔离比较器要求 macOS sandbox-exec，缺失时拒绝无隔离降级。

```sh
python3 hardware/npu/scripts/rtl2sim_collect.py prepare --output build/rtl2sim_run/suite
python3 hardware/npu/scripts/rtl2sim_collect.py seal --suite build/rtl2sim_run/suite --memory fpga_mem --output build/rtl2sim_run/seal.json
python3 hardware/npu/scripts/rtl2sim_collect.py collect --suite build/rtl2sim_run/suite --seal build/rtl2sim_run/seal.json --split train --output build/rtl2sim_run/train
# validation / holdout 各用对应 --split 和独立输出目录
python3 hardware/npu/scripts/rtl2sim_compare.py --suite build/rtl2sim_run/suite --reference build/rtl2sim_run/train/results.jsonl --output build/rtl2sim_run/train_score.json
python3 hardware/npu/scripts/rtl2sim_core_check.py --output build/core_check --packaged-models
python3 hardware/npu/scripts/rtl2sim_dse.py --output build/dse_check --budget 24

python3 -m unittest discover -s software/tests -p 'test_rtl2sim*.py' -v
python3 -m unittest discover -s software/tests -p 'test_npu_cycles*.py' -v
python3 -m unittest discover -s software/tests -p 'test_npu_dse.py' -v
python3 -m unittest discover -s software/tests -p 'test_program_recorder.py' -v
```

三个参考 split 齐备后：

```sh
python3 hardware/npu/scripts/rtl2sim_loop.py record --experiment build/loop --suite build/rtl2sim_run/suite --reference build/rtl2sim_run --name baseline --engine baseline
python3 hardware/npu/scripts/rtl2sim_loop.py record --experiment build/loop --suite build/rtl2sim_run/suite --reference build/rtl2sim_run --name candidate1 --parent baseline --candidate software/host/npu_cycles
python3 hardware/npu/scripts/rtl2sim_loop.py audit --experiment build/loop --suite build/rtl2sim_run/suite --reference build/rtl2sim_run
```

编码 Agent 提交候选目录，控制器 `record`，Agent 依 train.json 修正并重交。validation.json 仅留聚合评分。`audit` 先记录留出已消费，失败也禁止反复探测，随后不能提交候选。控制器没有自动调用付费模型 API。

## 编译器入口与 Python 运行时间

默认编译行为保持不变；可显式开启搜索，导出优选 `model.bin`、`manifest.json` 和包含选择依据的 `dse_report.json`：

```sh
python3 software/host/npu_program.py software/zoo/pretrained/ecg/model.json \
  --output build/ecg_dse --dse-budget 24 --dse-memory fpga_mem
```

该入口只支持已校准的 8×8、双 8 KiB、固定控制流 INT4 目标。模型选出的新包仍须用独立 RTL 数值 oracle 复验；上述专用 DSE 验证驱动自动验证默认包与排名前列候选。CLI 导出的 residual_add 优选包实测为 919/919 cycles，全部写回检查通过。[入口验证](validation/rtl2sim_cycle_v1_20261130/compiler_cli/rtl_validation.json)。

运行时间优化跳过关闭 trace 时未使用的逐拍字典构建。七网 Python 对照合计快 **1.184×**，结果/24 counters 完全不变，四例完整 trace 相同；集成后另跑 44 个 RTL 逐拍对照全部一致。[测量与冻结前后源码](validation/rtl2sim_cycle_v1_20261130/python_runtime/summary.json)。这不是 100×–1000× 加速证明；Verilator 的 112.52× 数据来自前述 Icarus/Verilator A/B，不能当作 Python 模型的加速比。

## 增量 RTL 重对齐

在独立副本中将实际 RTL 的 `localparam LQ=3` 改为 1，完成 74 次数值回归。旧模型的训练/验证最大周期误差上升到 **50.78% / 17.49%**；自动适配器从 RTL 提取 LQ，只修改模型中“在途请求 + 已排队响应”的额度条件，一轮修正后分别降至 **0.5634% / 0.1447%**，公开网络组最大 **0.0418%**。

四个诊断用例还通过统一初态的逐拍事件与全部计数器对齐。此结果证明已知 LQ 结构变化可自动重新对齐，**不是任意 RTL 改动的通用 LLM 修复能力**。生产 RTL 与默认模型均未改变。原始记录见 [增量实验](validation/rtl2sim_incremental_20261130/summary.json)，复现命令：

```sh
python3 hardware/npu/scripts/rtl2sim_incremental.py --output build/incremental_lq1 --depth 1
```

## 候选生成进程隔离

`rtl2sim_agent.py` 将候选生成、评估和选父代串成最多三轮的控制器。`rtl2sim_proposer.py` 在独立 macOS 沙箱中执行提供的离线 Python 提案程序：只导出 RTL、Train 包/计数器和聚合选择反馈，只有候选目录可写；Validation/Holdout 和评估器留在控制端。访问测试确认隐藏文件读写、训练参考改写、网络连接和子进程创建均被拒绝，候选源码编辑成功。

选父代按 `search_geomean_ratio` 排名，单例 <1% 的对称比值误差按零计；容忍区内保持原父代，原始误差仍单独报告。优先保留所有用例通过 <3% 门槛的候选，避免聚合分数掩盖单个异常用例。旧、新评分版本不允许混在同一实验中。

使用 LQ=1 实验的冻结参考重放，隔离提案进程一轮修复成功，公开 Holdout 最大误差 0.0418%。[完整闭环记录](validation/rtl2sim_incremental_20261130/isolated_worker_v2/summary.json)。这次提案是结构化适配程序，并未调用付费 LLM；当前 Codex 会话承担可信控制端角色，不能据此宣称它本身受到沙箱限制或论文意义上的盲测。

```sh
python3 hardware/npu/scripts/rtl2sim_agent.py --output build/isolated_loop \
  --suite build/incremental_lq1/suite --reference build/incremental_lq1 \
  --proposer docs/validation/rtl2sim_incremental_20261130/isolated_worker_v2/proposal.py
```

## Sim2RTL 筛查与物理验证进度

模型先行筛查 7 个公开网络：

| 候选 | 几何平均预测加速比 | 最大预测加速比 | 决策 |
|---|---:|---:|---|
| 预取额度在本拍归还后复用 | 1.00000× | 1.00000× | 无收益，不进入 RTL |
| 结果槽在本拍后处理释放后复用 | 1.00192× | 1.00663× | 小收益试点，需重点检查关键路径代价 |
| 激活读缓存 64 → 128 B | 1.02369× | 1.08733× | RTL / PPA 试点 |
| 激活读缓存 64 → 256 B | 1.02895× | 1.09577× | RTL / PPA 试点 |

这些是模型预测，不是物理或上板加速比。[筛查数据](validation/rtl2sim_sim2rtl_20261130/model_screen.json)保留无收益候选。候选 RTL 放在 build 下独立目录，新增槽复用次数或缓存命中/未命中调试计数器，保持原 24 项主机 ABI。调试寄存器由归一化 TB 读取；综合时无外部连接，可能被工具消去，物理报告将单独注明。

`rtl2sim_sim2rtl.py` 对候选做统一初态逐拍对照和真实网络的全写回数值验证。失配候选写入 KEEP 记录，保留最多三轮诊断预算，不自动作为可发布版本。三种候选已分别通过 11 个统一初态诊断（逐拍事件、24 项计数器及新特性计数器完全一致）和 18 次真实主机序列推理；主机序列最大误差分别为 0.0434%、0.0434%、0.1738%。[完整试点结果](validation/rtl2sim_sim2rtl_20261130/fpga_memory_pilots.json)。这些是 `fpga_mem` RTL 仿真结果，物理筛查通过前不改生产 RTL。

三个候选进一步分别通过原有 **85 项程序回归**、**24 项拒绝/生命周期检查**、共享 SRAM 并发压力、随机停顿、20,000 个量化向量，以及其余 **105 个发布模型输入帧**（每帧连续推理两次）。完整回归用 `rtl2sim_regression.py` 在编译命令中替换候选源文件，保留原数值 oracle 和检查逻辑；生产 RTL 未被临时覆盖。逐候选回执在对应的 `full_regression/` 目录。

全仓库 Python 测试在当前环境执行 135 项，有 1 失败、9 错误、1 跳过；在 HEAD 源码副本中复现了相同失败，未发现本次新增失败。问题包括缺少 scipy/torch/onnx 和既有接口/测试预期不一致，未将这些项目计为通过。[基线对照](validation/rtl2sim_sim2rtl_20261130/python_baseline_comparison.json)。

ASIC `ra1shd` 主机参考也已收齐：基线及三个候选各 18 次数值推理均通过，最大模型误差均 <0.18%。七网等权冷启动几何平均实测 cycle 加速比为：槽复用 1.00197×、128 B 缓存 1.02417×、256 B 缓存 1.02956×；最大单网收益 1.09667×（256 B，GTSRB）。[ASIC 周期数据](validation/rtl2sim_sim2rtl_20261130/asic/measured_speedups.json)。这些数值将与同源 ASIC 时序比较。另有 **44 个 ASIC 宏模式逐拍诊断**全部精确对齐，包含特性新增计数器；三个候选均通过宏模式的存储语义、六组共享存储压力、旁路优先级和写队列压力检查。[逐拍诊断](validation/rtl2sim_sim2rtl_20261130/asic/normalized.json)、[存储压力回执](validation/rtl2sim_sim2rtl_20261130/asic/memory_stress.json)。

已通过 SSH 实测确认课程 `soc` 节点、Genus、Innovus、TSMC180 PDK 和双 SRAM 宏库可访问；已启动独立同源 ASIC 综合基线。此前“本机缺少 EDA 工具”不再是综合阻碍。综合结果尚未完成，不能复用历史 PPA 作为当前候选证据。

## Verilator 加速入口

新增 `rtl2sim_verilator.py`，编译原程序测试台并重放相同主机命令和数值写回检查，支持冻结的 core/store 实验副本。已重放全部 **37 配置 / 74 推理**，总周期与 24 counters 对 Icarus 零差异。构建和仿真耗时分开记录。

全套同源、同事务 A/B：纯仿真 Icarus **181.604 s**、Verilator **1.614 s**，合计 **112.52×** 加速；各自计入首次编译后 **32.39×**。此测量针对 37 个配置合并执行，不外推到任意短用例或包含 Python 模型搜索的端到端流程。[完整证据](validation/rtl2sim_verilator_20261130/full_ab.json)。标准采集器也支持 seal 时指定 `--backend verilator`：22 个 Train 配置含构建共 **3.720 s**，44 次推理的数值、周期和计数器与旧 Icarus 参考一致。[采集器证据](validation/rtl2sim_verilator_20261130/native_collector_train.json)。

当前 Verilator 快速路径已验证 `fpga_mem` 模式。`ra1shd` 功能宏的三态数组连接触发工具不支持错误；ASIC 模式继续使用原 Icarus 路径，不修改宏语义绕过检查。

```sh
python3 hardware/npu/scripts/rtl2sim_verilator.py --reference build/rtl2sim_run --seal build/rtl2sim_run/seal.json --output build/verilator_ab --compare-icarus
```

## FPGA 实测 TODO（用户已明确延期）

EGo1 上板配置和同一镜像的默认／优选 DSE 对照包已冻结。相同源码的 50 MHz 镜像已通过 Vivado 布线后验收。详见 [配置、模型包和 RTL 参考](validation/rtl2sim_fpga_freeze_20261130/README.md)。

2026-11-30 用户要求“先不做 FPGA 实测，标为 todo”。本轮不再连接或操作板卡；后续需提供可访问的板卡入口，确认同源 bitstream，执行默认/优选编译包的数值与周期 A/B，并归档硬件时钟和版本。RTL、综合或历史 FPGA 结果均不能代替该 TODO。

## 冻结后生成的隐藏子图验收

先冻结当前候选并保存源码承诺，再用控制端的随机种子生成 6 个 Validation、7 个新 Holdout 拓扑；所有新拓扑族都排除了之前公开套件的族，按预先声明的算子数、张量大小与算术工作量约束筛选，**未使用候选预测或 RTL 误差筛选**。Train 保持原有 22 例；9 个公开 Holdout 配置另行保留，不混称秘密数据。

88 次 RTL 数值推理全部通过。新 Validation 最大周期误差 **0.0446%**，新合成 Holdout 最大 **0.1814%**；均提供完整 24 counters。冻结后没有模型提案或修正，Holdout 只审计一次。对外仅归档[聚合分数](validation/rtl2sim_blind_audit_20261130/summary.json)和[预先承诺](validation/rtl2sim_blind_audit_20261130/precommit.json)，新拓扑和种子留在控制端目录。它是未见合成负载检查，控制端仍由同一操作者管理，不能替代独立机构保管的真实网络盲测。

## 完整性、隐藏和后续工作

seal 检查评估源码/RTL/输入前后哈希，哈希链检测日志修改，候选快照可复现。同一用户仍可整体重写 seal/日志。模拟器沙箱实测阻止候选执行进程读取外部答案、改写文件、联网、启动子进程，不继承主进程环境变量。新增提案沙箱进一步约束离线候选生成进程，只允许改写候选目录；它们**不约束可信控制端的 Codex 会话或同一系统管理员**。

套件源自公开仓库，预留组不能称为秘密留出。正式研究仍需独立控制端保管新拓扑/种子、评估器和日志，只给训练 Agent 暴露 train 与可写候选目录。公开组审计是工程验证，不是盲测泛化证据。

下一步：收尾 ASIC 宏模式对照和同源综合，按真实面积/时序筛选；完整候选回归已通过，冻结后的新合成拓扑验收已完成；独立真实网络研究盲测仍属证据边界。受限 LQ 增量重对齐已经完成，通用自动修复尚未证明。本机有 Verilator/Yosys，远端 ASIC 工具可用；FPGA 实测明确保留 TODO；Verilator 全套 A/B 已达到 10× 以上。
