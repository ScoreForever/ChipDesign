# 双 SRAM 两段式早退

浅层只安装一次。每帧先跑浅层，末条 `OP_EXIT` 比较最大和次大分数之差。差值大于或等于阈值时直接返回浅层结果。差值小于阈值时主机补传 Rice 编码的深层程序，复用片上的中间激活。深层执行完成并读出结果后，主机用原配置重新校验浅层，恢复过程不传模型数据。

## 在自己的模型中使用

将 `software/host` 放在 Python 模块搜索路径上。两个参数都是 `npu_program` 格式的模型字典。第二段输入的名称、形状及类型必须与第一段保留的 i4/u4 特征相同。两段分类输出需采用相同的形状、类型和类别顺序。切分点要落在物理算子边界，必要时用 `fuse=false`。示例见 [训练与导出](../software/train/train_two_stage.py) 的 `models()`。

```python
from two_stage import TwoStage, compile_stages
from npu_program import encode_tensor, decode_tensor

pair = compile_stages(first, second)
session = TwoStage(npu, pair)
for values in frames:
    result = session.infer(encode_tensor(values, pair.shallow.manifest['input_dtype']))
    m = pair.shallow.manifest
    scores = decode_tensor(result.output, m['output_dtype'], m['output_elements'])
    print(scores, result.early, result.margin, result.model_payload_bytes)
```

一个会话独占一个 NPU。替换模型、重置或传输失败后，需要检查设备状态并重新安装。主机不会自动重放可能已执行的 START。老 RTL 缺少 `0x88`，须用新 RTL 重新构建。普通单模型接口仍可使用。

## SRAM 与协议

两颗 SRAM 共 16,384 B。每段镜像各自最多 8,192 B，描述符、偏置和量化参数都计入。令两段解压后大小分别为 A 和 B。浅层独占最高 A 字节，难帧把深层装入它下方的 B 字节。深层期间最多有 `16384 - A - B` 字节可用于输入、临时张量、输出和校验工作区。浅层运行时深层区域可复用，所以每个难帧都要重新补传。这个机制节省常见帧的传输，物理容量仍为 16 KiB，无法容纳任意 32 KiB 模型。

| 四关键词示例的字节区间（左闭右开） | 用途 |
|---|---|
| [12496, 16384) | 常驻的 3,888 B 浅层镜像 |
| [6464, 12496) | 难帧的 6,032 B 深层镜像 |
| [0, 6464) | 深层可用空间。中间特征在 [80, 120)，深层校验工作区在 [0, 12) |

- `0x88` 读回签名 `0x53540101`。首次浅层使用普通装载。每次 `MODEL_BEGIN` 只从上一个已校验模型保留顶端长度。复位、超时失效或中止后再次开始装载时丢弃该记录。
- 深层装载依次发送 `MODEL_BEGIN`、常规模型配置、写 `0x88 = A`、写 `0x30000` 起的 Rice 流、`MODEL_COMMIT`。恢复时用浅层配置，写 `0x88 = 0x80000000 | A` 后直接提交。提交仍走完整校验。未使用此 CSR 的普通装载保持原行为。
- `model_bytes` 限制当前镜像的权重和参数访问，`model_footprint` 决定物理基址、激活和校验区上界。编译器固定跨段特征地址并延长其生命周期，深层校验区避开该特征。深层以 `HOST_SPAN=0x80000000` 提交零字节输入。
- 主机检查 `EXIT_STATUS` 的 taken、ID、PC 和 top1。未命中时硬件不锁存 margin，主机用浅层 logits 复算诊断值。MPSSE 快速路径把退出状态与完成轮询合并，提前采样则在完成后重读。难帧也会读浅层分类分数，跨段特征始终留在片上。

## 2026-12-16 验证结果

[测试摘要、模型与源码哈希](validation/dual_sram_20261216/summary.json) · [其他回归与物理验证范围](VALIDATION_FLOW.md)

采用本地 Speech Commands v2 的 yes、no、up、down 四类。官方划分有 12,440 条训练样本、1,530 条验证样本、1,655 条测试样本。使用 20×16 log-mel，相邻时帧合并后逐样本标准化量化为 160 个 INT4。浅层为 160→80→4 的三值 W2 分类器，深层从 80 个 u4 特征继续做 80→128→4 的 INT4 分类。训练时两个分类头共同优化。按验证集 85% 早退目标选得整数阈值 7。

| 测试指标 | 结果 |
|---|---:|
| 浅层单独分类准确率 | 84.95% |
| 每帧都走深层的准确率 | 88.94% |
| 两段分流的准确率 | 87.67%（1,451/1,655） |
| 浅层命中 | 1,417 帧（85.62%），其中 43 帧恰好等于阈值 |
| 补传 | 238 帧（14.38%），其中 56 帧的前一帧也是难帧 |
| 初装模型载荷 | 3,684 B，单独计时 5.620 ms |
| 初装后每帧模型载荷 | 简单帧 0 B，难帧 4,980 B，平均 716.16 B |
| 每帧仿真时间 | 简单帧中位数 0.567 ms，难帧中位数 8.265 ms，全体平均 1.675 ms |

Verilator 驱动 `my_soc_top` JTAG 引脚，50 MHz 系统时钟、7.5 MHz TCK、每次阻塞 USB 往返假设 180 µs。全量 1,655 帧逐帧检查分流与输出，均匹配逻辑整数参考。耗时包含输入、执行、轮询、读回、难帧补传和恢复，不计首次安装、音频预处理和主机软件计算。相同样本单独读取退出状态时平均 1.855 ms。上述数字是仿真结果，未与 32 KiB 实板常驻库做同条件延迟对照。模型载荷排除了输入、寄存器和协议开销。85.62% 的载荷节省以每帧都发送同一份 Rice 深层镜像为基准。

Icarus 在行为存储和双 RA1SHD 功能模型下均通过连续帧、阈值相等、顶端完整性、错误恢复、描述符和校验区越界检查。另对双宏功能模型回放前三帧 JTAG，覆盖一次早退和两次连续补传。Verilator 5.050 无法处理该宏模型三态输出连接到数组元素的写法，因此全量引脚验证采用行为存储。

控制器新增 12 位顶端字数和 1 位模式状态，无新增 SRAM。Yosys 0.68 对 `npu_command_controller` 含 Rice 解码器做 `synth -flatten`，保留其他功能，仅移除两段扩展作为对照，通用单元数从 11,362 增至 11,465，触发器从 795 增至 808。此对照不包含核心地址检查的物理代价。尚未做工艺库面积、布线时序、功耗或上板签核。

## 复现

从仓库根目录运行。定向回归不需要数据集。训练依赖 NumPy，默认读取 `data/downloads/speech_commands_v0.02.tar.gz`，生成模型 JSON、两个编译包、特征缓存和指标。切换数据集时用新的 `--output` 目录。

```sh
python3 hardware/npu/scripts/test_two_stage.py
VECLIB_MAXIMUM_THREADS=1 OPENBLAS_NUM_THREADS=1 python3 software/train/train_two_stage.py
out=build/two_stage
verilator --binary --timing -DNPU_ENABLE_OP_TRACE=0 -DNPU_ENABLE_WAVE_TRACE=0 \
  -Wno-fatal -j 5 --top-module tb_npu_pin_cosim --Mdir "$out/obj" \
  -f hardware/soc/sim/filelists/chipdesign_nocpu.f hardware/soc/sim/tb/tb_npu_pin_cosim.sv
python3 hardware/npu/scripts/benchmark_two_stage.py --verilated "$out/obj/Vtb_npu_pin_cosim" \
  --tck-khz 7500 --gap-us 180 --output "$out/batched.json"
```

双宏功能模型复核命令如下。

```sh
iverilog -g2012 -s tb_npu_pin_cosim -DNPU_USE_RA1SHD_ACTIVATION -DNPU_USE_RA1SHD_MODEL \
  -DNPU_ENABLE_OP_TRACE=0 -DNPU_ENABLE_WAVE_TRACE=0 -o "$out/macros.vvp" \
  -f hardware/soc/sim/filelists/chipdesign_nocpu.f hardware/npu/tb/ra1shd_functional_model.sv \
  hardware/soc/sim/tb/tb_npu_pin_cosim.sv
python3 hardware/npu/scripts/benchmark_two_stage.py --iverilog "$out/macros.vvp" \
  --frames 3 --output "$out/macro_check.json"
```
