# FPGA 第五阶段 · 激活无损传输

ResNet-20 S2 的 11 程序链在留出的 6 帧上，热帧中位耗时由 [第四阶段](RESIDENT_SCRIPT.md) 的 110.796 ms 降到 **92.343 ms**，缩短 16.7%。与原接口相比加速 **4.70×**。两条小残差链按收益判断回退，链路耗时与第四阶段一致。

这些时间来自 Verilator 5.050 运行实际 FPGA RTL 和主机 MPSSE 驱动的 JTAG 引脚仿真。未连接实板，未测真实 USB 端到端耗时。S2 仅指 ResNet-20 第二阶段。第五阶段保留 32 KiB 模型库、片上脚本和一次 GO，仍在 SRAM 中按原布局存放中间激活。额外压缩只作用于跨 JTAG 的首输入与末输出。

## 对照结果

同一版第五阶段 RTL，8×8 阵列、两类 trace 关闭，系统时钟 50 MHz，TCK 1 MHz，每次阻塞读取模拟 180 µs 间隔。计时含首槽选择、输入、GO、状态轮询、输出和清理，不含校验读数或 Python 执行时间。原接口逐程序加载模型并由主机控制，四程序链使用 Rice，S2 使用 auto。第四、五阶段只在安装时传模型和脚本，软件通过开关选择激活传输方式。

每个组合独立启动，依次运行相同的 10 帧。S2 码表仅由第 0–3 帧构建，为避免偏差，三条链统一报告第 4–9 帧的中位数。全部 90 次执行均校验输出字节、发起和完成计数。各模式最后一个任务的周期一致，第四、五阶段的整链周期逐帧一致。旧两条路径的前五帧与第四阶段记录逐项核对。详见[逐帧数据、校验摘要及间隔扫描](activation_transport_cosim.json)。

| 热帧 | 原接口 ms | 第四阶段 ms | 第五阶段 ms | 对原接口加速 | 较第四阶段减少 |
|---|---:|---:|---:|---:|---:|
| 8×8 四程序 | 29.147 | 3.666 | 3.666 | 7.95× | 0 |
| 16×16 四程序 | 32.027 | 6.871 | 6.871 | 4.66× | 0 |
| S2 十一程序 | 434.171 | 110.796 | 92.343 | 4.70× | 18.453 ms |

| 冷启动，含安装 | 原接口 ms | 第四阶段 ms | 第五阶段 ms |
|---|---:|---:|---:|
| 8×8 | 30.281 | 21.750 | 21.750 |
| 16×16 | 33.161 | 25.161 | 25.161 |
| S2 | 435.305 | 351.585 | 334.649 |

S2 第 0 帧属于校准集，冷启动仅用于观察安装成本。第五阶段的 334.649 ms 包含建库 237.576 ms、安装脚本 2.299 ms 及首次推理 94.774 ms。码表在综合时固化，无运行时装表。首次使用时读取能力签名。

### S2 传输明细

| 六帧平均载荷 | 第四阶段 B | 第五阶段 B | 减少 |
|---|---:|---:|---:|
| 首输入 | 8,192 | 6,570.7 | 19.79% |
| 末输出 | 4,096 | 3,232.7 | 21.08% |
| 合计 | 12,288 | 9,803.3 | 20.22% |

载荷含末字补零，不含寄存器命令。与[前期离线实验](ACTIVATION_LOSSLESS.md)相比，每帧少计两个 4 B 头，长度由命令及其回复传递，实际命令开销包含在 TCK 中。S2 的 6 帧耗时为 93.181、93.457、94.865、89.597、90.257、91.505 ms。平均 92.144 ms。中位 TCK 从 107,736 降到 89,553，中位阻塞读从 17 次降到 16 次。整链 GO 计数保持 363,667 周期，约 7.273 ms。压缩节约的是传输时间。

另做预热后交替执行的对照，在模拟阻塞读间隔为 0 µs 和 650 µs 时，第四阶段分别为 107.736 和 118.786 ms，第五阶段分别为 89.553 和 99.628 ms。每种间隔均完整运行 10 帧并报告第 4–9 帧。Python 3.12.16、arm64 上单独测每帧预热后 51 次调用的进程 CPU 时间，再取留出帧中位数，编码约 0.90 ms，解码约 2.03 ms。该项与真实 USB 调度尚未联合实测。四程序链虽未增加引脚耗时，软件仍需试编码输入。

## FPGA 实现与协议

在定序器与模型库之间接入 [npu_activation_codec.sv](../../../hardware/soc/rtl/control/npu_activation_codec.sv)，仅在 CHIPDESIGN_FPGA_MEM 打开时编译。普通命令直通。解码与编码复用已有控制器的激活访问握手。模型 Rice 通路不变。激活编码按原始半字节处理，不改变有符号值的位模式。每个张量从通道零开始，每字节低半字节在前，每个码字最低位先传，末字补零。

- 输入使用 16 通道周期，输出使用 32 通道周期，各自按通道映射到四棵前缀树。每个符号都有编码。依据前四帧逐通道统计合并直方图，码表由同一工具生成 Python 与 RTL 常量。其他数据布局可以无损往返，压缩率不作保证。
- 主机只在输入为整字且压缩后节约超过 20 B 时发送压缩流，以抵消额外命令。FPGA 每周期解一个比特，每凑齐 8 个符号就按原始地址写 32 位。跨字保留树节点。乱序、短流提交、额外字和末字非零填充均被拒绝。未成功提交输入时主机不发 GO。
- 对齐且 256–4096 B 的读回区域使用 PACK。成功完成整链后，FPGA 顺序读取 SRAM，按位编码到 4 KiB 暂存区。达到原始字数时停止并返回 0，主机读回原始数据。回退仍需承担已执行的编码扫描。其余输出直接读原始区域。S2 的读回覆盖上下两个分块，四程序链的 20 B logits 直接读回。
- 第五阶段显式启用，使用压缩命令前检查签名。校验位数、长度和填充只能发现部分损坏，未增加传输 CRC。不能将无损编码当作纠错机制。固化表或位序变更时需同步更新主机与硬件的版本签名。

| 地址 | 接口 | 语义 |
|---|---|---|
| 0x3f034 | R | 版本签名 0x41430101 |
| 0x3f038 | W | UNPACK，INPUT_BEGIN 后写入，高 16 位为原始字节数，低 16 位为激活字节基址 |
| 0x60000…0x63ffc | W | 连续递增写入压缩字，复用 Fast-Stream，最后正常执行 INPUT_COMMIT |
| 0x3f03c | W | PACK，长度与基址格式同上，回复压缩字节数或 0 |
| 0x64000…0x64ffc | R | 读取最近一次成功 PACK 的有效字，后续修改会使缓存失效 |

## EGo1 资源与时序

第五阶段在 agi 上使用 Vivado 2018.2 Linux，器件 xc7a35tcsg324-1，沿用第四阶段的板级工程、8 列配置、50 MHz 系统时钟、1 MHz TCK、XDC、I/O 及 CDC 审计。第四阶段数据来自同一工具版本的原始布线报告。原接口仍可在两版上运行，性能对照中的原接口指软件调用路径。下表的硬件增量以第四阶段为基线。

| 布线后指标 | 第四阶段 | 第五阶段 | 变化 |
|---|---:|---:|---:|
| Slice LUT | 19,365 | 19,909 / 20,800（95.72%） | +544 |
| 寄存器 | 8,795 | 8,995 / 41,600（21.62%） | +200 |
| BRAM36 | 12 | 13 / 50（26.00%） | +1 |
| DSP48 | 83 | 83 / 90（92.22%） | 0 |
| 建立裕量 WNS | 0.000 ns | +0.102 ns | +0.102 ns |
| 保持裕量 WHS | +0.025 ns | +0.031 ns | +0.006 ns |
| TNS / THS | 0 / 0 | 0 / 0 | 0 |
| 最差脉宽裕量 | +3.000 ns | +3.000 ns | 0 |

编解码器层次本身占 344 LUT、196 FF、1 BRAM36。整机变化还包括其他模块的重新映射。余下 891 个 LUT，继续增加逻辑时需考虑布线拥塞。共享模型库仍占 8 个 BRAM36，原共享存储占 4 个，输出缓存新增 1 个。独立的 Yosys XC7 默认映射和 ABC9 相对第四阶段分别增加 263 和 601 个逻辑 LUT，两者均增加 206 FF、1 BRAM36 和 0 DSP。两种工具范围和打包方式不同，表中使用 Vivado 全芯片实现结果。

首轮综合因 JTAG 的异步复位寄存器直接驱动输出缓冲读地址，出现 10 项 REQP-1839。修复后用系统时钟地址寄存器和一个等待状态隔离 RAM 地址，未放宽约束或关闭检查。最终结果均基于修复版，重跑的 90 次独立执行与 40 次交替执行的记录逐项一致。

修复后综合、布局和最终布线 WNS 依次为 −2.794、−0.593 和 +0.102 ns。初次布线出现负裕量，脚本按既有流程执行 AggressiveExplore 物理优化与 Explore 再布线。最终 37,125 个建立、37,016 个保持和 10,769 个脉宽端点均无违例。全芯片关键路径从控制器 model_bytes_o_reg[3] 到权重 Rice 解码器 bits_reg[44]，27 级逻辑，数据路径 19.877 ns，其中布线占 66.2%。50 MHz 满足约束，但时序余量较小，不能据此保证更高频率或更换工具后依然通过。

内部最大延迟未约束端点为零。配置和 BRAM 检查、JTAG I/O 审计与跨时钟审计通过。72 条请求与 37 条响应载荷在 20 ns 跨域约束下最小裕量分别为 17.952 和 17.789 ns。109 条 CDC-15 对应有界的握手载荷，没有 Critical CDC。仍有 DSP 流水、BUFG 连接、原激活存储 BRAM 输出寄存器、复位组合逻辑与异步复位输入延时等警告。两条 Critical Warning 均为 report_timing 的 -nets 参数已弃用。

从最终 route.dcp 复查，30,534 条需布线网络全部完成，布线错误为零。以编解码器时序单元为起点和终点的最差建立裕量分别为 8.861 和 6.950 ns，最差保持裕量分别为 0.031 和 0.110 ns。全芯片最紧的保持路径为编解码器回复寄存器到 JTAG 回复邮箱。片上脚本、模型库和编解码器的路径、资源及文件校验值见[实现记录](activation_transport_fpga.json)。位流生成成功，已核对本地和服务器文件的 SHA-256，未烧写开发板。

## 使用与复现

在支持该签名的 FPGA 上，使用 fast=True 的 MPSSE 传输。编译器运行时可直接使用 `HybridRuntime(npu, plan, activation_compression=True)`，该选项同时打开模型与脚本常驻。低层接口可逐帧切换。

```python
npu.install_model_library(packages)
chain = npu.install_resident_chain()
result = npu.run_resident_chain(chain, payload, readback=(base, size),
                                activation_compression=True)
print(npu.transport.last_activation_transfer)
```

固化码表已随源码提供。需要复核码表时，先按[前期实验](ACTIVATION_LOSSLESS.md)采集数据，再运行 `python3 verification/fpga/board/generate_activation_tables.py`。本次复核 Python 表与 RTL 常量均一致。以下命令从仓库根目录运行，S2 使用第四阶段相同的十帧夹具。每个输出文件中的 median 汇总整个会话，复现上表时需对 frames[4:10] 单独取中位数。

```bash
out=build/phase5
mkdir -p "$out"
verilator --binary --timing -DCHIPDESIGN_FPGA_MEM -DNPU_ENABLE_OP_TRACE=0 \
  -DNPU_ENABLE_WAVE_TRACE=0 -Wno-fatal -j 6 --top-module tb_npu_pin_cosim \
  --Mdir "$out/obj" -f hardware/soc/sim/filelists/chipdesign_nocpu.f \
  hardware/soc/sim/tb/tb_npu_pin_cosim.sv
sim="$out/obj/Vtb_npu_pin_cosim"
python3 verification/fpga/board/check_activation_codec.py --verilated "$sim" \
  --fixtures build/resnet20_public_vc707
python3 verification/fpga/board/check_model_library.py --verilated "$sim"
iverilog -g2012 -DCHIPDESIGN_FPGA_MEM -s tb_npu_activation_codec \
  -o "$out/codec.vvp" hardware/soc/rtl/control/npu_activation_codec.sv \
  hardware/soc/sim/tb/tb_npu_activation_codec.sv
vvp "$out/codec.vvp"
for shape in 8x8 16x16 resnet20-s2; do
  rice=on
  if [ "$shape" = resnet20-s2 ]; then rice=auto; fi
  for mode in legacy chain compressed; do
    python3 verification/fpga/board/benchmark_resident_chain.py --verilated "$sim" \
      --case "$shape" --rice "$rice" --modes "$mode" --frames 10 --cold \
      --output "$out/$shape-$mode.json"
  done
done
```

### 功能验证

- 在 GO 前独立读回 10 帧 S2 输入 SRAM，共 81,920 B，与实际输入逐字节一致。两个样本另经 HybridRuntime 核对 S2 完整输出。主机输入编码、输出解码和所有 S2 压缩字节数与离线参考交叉核对。
- 4 项压缩引脚测试、6 项模型库与脚本测试通过。覆盖输出膨胀回退、原始区域不变、格式错误、复位、重复运行和单次 GO。Icarus 四态测试在上下游暂停时验证跨字译码和稳定响应。两种存储配置的 JTAG 回归均通过 413 条命令和 1,119 个 Fast-Stream 字。
- 45 项主机专项测试通过。全量软件测试共 182 项，178 项通过、1 项跳过、3 项报错。三项与第四阶段基线一致，涉及编译器测试替身缺少 transport 和两个 ECG 示例的模型包与 model.json 不匹配。
