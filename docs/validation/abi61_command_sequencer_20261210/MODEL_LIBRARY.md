# FPGA 第三阶段 · 32 KiB 共享模型库

在 ResNet-20 的 S2 驻留链上，11 个程序的热帧从原接口的 434.171 ms、第二阶段短脚本的 433.021 ms 降至 **132.755 ms**。独立新会话计入建库后，首帧为 **374.537 ms**。这是已有驱动与新增 FPGA RTL 的引脚级仿真。尚未生成新版位流或上板，50 MHz 布线时序未签核。

## 对照结果

Verilator 5.050，FPGA 存储，8×8 阵列，关闭两类 trace，系统时钟设为 50 MHz，TCK 1 MHz，每次阻塞读模拟 180 µs 间隔。计时按 TCK 和间隔累计，不含 Python、USB 驱动调度及操作系统开销。三种方式都在同一版新 RTL 上运行，首输入与最终输出通过 Fast-Stream 传输，中间激活留在原有共享 SRAM。S2 只覆盖 ResNet-20 的第二阶段。

- 原接口由主机启动、轮询及确认，每个程序都重新加载。第二阶段仍逐程序加载，由 8 个字的脚本启动、等待及确认。两者在四程序链使用 Rice，在 S2 使用自动 Rice。
- 第三阶段保留短脚本，首次安装去重后的原始镜像，以后发送槽号进行本地切换。安装单独计时。当前没有一次 GO 执行整链、模型预取或额外激活压缩。
- 每种方式预热一次，每个样本交替正序、逆序运行，表内为 4 个样本的中位数。冷启动每种方式各开独立会话，使用同一首样本。三种方式均核对每帧最终输出的全部字节及发起、完成任务计数。各模式最后一个任务的周期一致。

| 热帧 | 原接口 ms | 第二阶段 ms | 第三阶段 ms | 对原接口 | 对第二阶段 |
|---|---:|---:|---:|---:|---:|
| 8×8 四程序残差链 | 29.147 | 27.495 | 10.534 | 2.77× | 2.61× |
| 16×16 四程序残差链 | 32.027 | 30.375 | 13.606 | 2.35× | 2.23× |
| S2 十一程序链 | 434.171 | 433.021 | 132.755 | 3.27× | 3.26× |

| 冷启动 | 原接口 ms | 第二阶段 ms | 建库 ms | 首次执行 ms | 第三阶段合计 ms |
|---|---:|---:|---:|---:|---:|
| 8×8 | 30.281 | 29.434 | 15.013 | 11.668 | 26.681 |
| 16×16 | 33.161 | 32.314 | 15.013 | 14.740 | 29.753 |
| S2 | 435.305 | 438.032 | 237.576 | 136.961 | 374.537 |

S2 的 42,944 B 原始镜像经参数区比对后只存 27,968 B，另传 352 B 目录。首帧相比第二阶段缩短 14.5%。热帧模型载荷从 34,916 B 降至 0，TCK 中位数从 417,450.5 降至 122,495，阻塞读取从 86.5 次降至 57 次。脚本仍为 88 个字。前一版[分析](PHASE3.md)假设首帧照常加载并旁路填库，本版单独安装去重数据，首次也避免了重复传输参数。热帧略高于原估算的 131.676 ms，当前实现通过控制器逐字握手回放和等待验证。

[逐帧数据与独立冷启动记录](model_library_cosim.json)保留输出摘要、计数、建库与执行分项。为兼容 Icarus，将定序器和模型库的枚举状态三元赋值改成等价的 if/else，随后重编译并复跑 S2 前两个样本，三种路径的记录逐项一致。

### 激活的传输和存储

激活继续沿用 INT4 或 U4 打包，每字节两个值，INT32 输出按原格式。S2 每帧仍传 8,192 B 输入和 4,096 B 输出，净载荷占 98.304 ms，约为第三阶段热帧的 74.0%。[Rice 与驻留联合回归](https://github.com/ScoreForever/ChipDesign/commit/e0d09ec023737c3d5086fcd2e2f3f324d3ff3c06)和[熵感知 QAT 记录](../entropy_qat_20261210/README.md)区分了模型压缩与激活驻留。当前的 Rice 解码器仅写模型区。

额外的离线试验把上述四帧的输入和输出分别作为一个连续段，用 rice_codec.encode_image(payload, 0) 编码，再用 decode_stream 核对无损往返。输入四次都是 8,196 B，输出为 4,076、4,036、4,064、3,996 B。两端均编码平均 12,239 B，较原打包只少 49 B，即 0.4%。该结果仅适用于这四帧及单段有符号 Rice 的选择策略，不计编解码或协议开销，未启用硬件激活编码。

## 硬件与主机接口

[模型库](../../../hardware/soc/rtl/control/npu_model_library.sv)位于定序器与命令控制器之间，只在 CHIPDESIGN_FPGA_MEM 配置启用。新增 8,192×32 位同步块 RAM 及 128×32 位分布式目录，最多 16 槽。原 16 KiB 激活和活动模型共享区、单份 8 KiB 模型上限及 NPU 数据路径保持不变。未采用 FPGA 存储的配置仍直连控制器。

| 地址 | 操作 | 语义 |
|---|---|---|
| 0x3f010 | READ | 返回版本签名 0x4d4c0100 |
| 0x3f014 | WRITE OPEN | 开始替换整个库，写入非零 28 位内容标签，立即撤销旧库选择权限 |
| 0x50000–0x57fff | WRITE | 原始镜像字，独立从 0 连续追加，可用 Fast-Stream |
| 0x58000–0x581ff | WRITE | 每槽 8 字目录，独立从 0 连续追加 |
| 0x3f018 | WRITE SEAL | 高 16 位为槽数，低 16 位为镜像总字数。核对已写计数后冻结 |
| 0x3f01c | WRITE SELECT | 高 28 位为内容标签，低 4 位为槽号。回放和 MODEL_COMMIT 成功后才回复成功 |

目录前六字依次为模型长度、算子数、输入基址和长度、输出基址和长度。第七字高半为 scratch_base，低半为 input_i32。第八字低半为描述符起始字偏移，高半为参数起始字偏移，相对库首。主机按 64 × op_count 字节切分，完全相同的参数区复用一个偏移。空参数区偏移置零。模型库以主机指定的单生产者方式管理，标签取目录和镜像内容 SHA-256 的截断值，用于防止误用旧库，硬件不重算哈希。

SELECT 先检查封存状态、标签、槽号、长度、算子数和两段读边界。再向原控制器提交 MODEL_BEGIN、配置写入、顺序模型写入和 MODEL_COMMIT，沿用任务锁定、来源校验和超时处理。每条子命令均等候回复，首个错误立即返回。只有成功后主机才发布新 manifest。普通 load_model 不覆盖库，允许同一会话切回原接口。管脚复位、ABI RESET 或重新 OPEN 后需重新安装。安装失败不会自动恢复旧库，需重新安装。库过大时主机在 OPEN 前报错，调用者可使用原有逐程序路径。

```python
# 已有 fast=True 的 MPSSE 会话
stats = npu.install_model_library(packages)
for i in range(len(packages)):
    npu.select_model(i, expected_tag=stats['tag'])
    outputs = npu.run_resident(writes=inputs[i], reads=readbacks[i], sequenced=True)

# 也可在已有混合运行时中仅为 S2 启用模型库
runtime = HybridRuntime(npu, plan, rice='auto', sequenced=True, model_library=True)
```

## 硬件开销与时序限制

对照 335ab61 与当前工作树，在 Yosys 0.68+post 上分别用 synth_xilinx 的默认映射和 ABC9 映射，目标为 XC7、my_soc_top，关闭波形及操作 trace。[综合统计、源码哈希和主要路径](model_library_xc7.json)保留两种映射计数。

| 资源 | 基线 | 第三阶段 | 变化 |
|---|---:|---:|---:|
| LUT1–6 默认映射 | 20,331 | 21,271 | +940 |
| LUT1–6 ABC9 映射 | 18,855 | 19,246 | +391 |
| FF | 8,806 | 9,047 | +241 |
| RAM32M | 468 | 468 | 0 |
| RAM64M | 0 | 22 | +22 |
| RAMB36E1 | 4 | 12 | +8 |
| DSP48E1 | 84 | 84 | 0 |

单独综合模型库得到 548 个 LUT1–6、241 FF、22 个 RAM64M 和 8 个 RAMB36E1。整机重新映射会改变其他逻辑。LUT1–6 计数不含分布式存储，无法直接换算为布线后占用。默认映射已超过 XC7A35T 的 20,800 个物理 LUT 数，ABC9 虽低于该值，还需考虑分布式 RAM、双输出 LUT 的打包与布线。[上一版 Vivado 布线](../../../verification/fpga/results/2026-12-13-sequencer/report.md)为 18,441 LUT，WNS +0.099 ns，WHS +0.041 ns，余量很小。

Yosys 重新读取 Xilinx cells_sim.v 的 specify 延迟弧再执行 sta，基线和新版本最长单元到达时间分别是 13.683、13.661 ns，均落在原 Rice 解码器。模型库单独分析为 5.272 ns，涉及参数段范围校验。0.022 ns 的差异不能说明实际时序改善。上述值不含真实布线延迟、时钟偏斜和完整的器件约束，不能用 20 ns 减去到达时间报告 WNS。当前本机无 Vivado，项目指定的 mywin SSH 多次超时。还需 Vivado 在 XC7A35T 上确认能否布局布线，复核 WNS、WHS、CDC、BRAM DRC 和实板数据。

## 验证及复现

```sh
out=build/model_lib
mkdir -p "$out"
verilator --binary --timing -DCHIPDESIGN_FPGA_MEM -DNPU_ENABLE_OP_TRACE=0 -DNPU_ENABLE_WAVE_TRACE=0 -Wno-fatal -j 6 \
  --top-module tb_npu_pin_cosim --Mdir "$out/obj" -f hardware/soc/sim/filelists/chipdesign_nocpu.f hardware/soc/sim/tb/tb_npu_pin_cosim.sv
sim=$out/obj/Vtb_npu_pin_cosim
python3 verification/fpga/board/check_model_library.py --verilated "$sim"
bench=verification/fpga/board/benchmark_resident_chain.py
for shape in 8x8 16x16 resnet20-s2; do
  rice=on
  if [ "$shape" = resnet20-s2 ]; then rice=auto; fi
  python3 "$bench" --verilated "$sim" --case "$shape" --rice "$rice" --modes legacy control library --frames 4 --output "$out/$shape-warm.json"
  for mode in legacy control library; do
    python3 "$bench" --verilated "$sim" --case "$shape" --rice "$rice" --modes "$mode" --frames 1 --cold --output "$out/$shape-$mode.json"
  done
done
python3 hardware/fpga/scripts/estimate_xc7.py --output "$out/xc7" --define NPU_ENABLE_OP_TRACE=0 --define NPU_ENABLE_WAVE_TRACE=0
```

ResNet 需要 [第二阶段基准](RESIDENT_CHAIN.md)相同的 build/resnet20_public_vc707 样本。对照综合可给估算脚本传入 --root 指向基线源码。ABC9 对照在生成的 run.ys 的 synth_xilinx 命令增加 -abc9，单独输出统计。单元延迟检查使用默认映射，追加 write_json 导出网表后在新 Yosys 进程中执行以下命令。

```text
read_json net.json
read_verilog -overwrite -lib -specify +/xilinx/cells_sim.v
setattr -mod -unset keep_hierarchy
setattr -unset keep_hierarchy
flatten my_soc_top
sta my_soc_top
```

- 模型库引脚级专项 3 项通过，覆盖满 32 KiB 和 16 个槽、超限、共享、乱序、未对齐、未封存、越界、错误令牌、无效模型、重装及复位。HybridRuntime 的 S2 路径另跑两个样本，累计完成 22 个任务，输出与整数参考逐元素相同。
- Verilator 和 Icarus 分别回放 FPGA 存储和行为存储的原定序器引脚测试，每组 413 条命令、1,119 个连续 Fast-Stream 字均通过。
- 软件全量回归 180 项，176 通过、1 跳过、3 报错。3 个报错在单独导出的 335ab61 中逐项复现，分别为编译器测试的假会话缺少 transport、ECG 原始模型与已发布镜像不一致、错误 golden 测试的 runs 为空。未为本轮修改无关模型和测试预期。
