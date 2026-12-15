# FPGA 第六阶段 · JTAG 带宽与 Rice 解码器

在 50 MHz、8×8 阵列、关闭两类 trace 的 EGo1 无 CPU 系统上，保留 32 KiB 模型库、常驻脚本、一次 GO 和第五阶段的激活编码。高速档把 S2 十一程序链的热帧中位耗时从 **92.343 ms 降到 21.227 ms**。加速主要来自 TCK 提频。固定 7.5 MHz 后，批量传输另省 1.032 ms。整链仍用 363,667 个系统周期，约 7.273 ms。

所有时间和带宽均由 Verilator 在真实主机驱动和 FPGA RTL 之间逐 TCK 回放，按 TCK 数除以频率加每次阻塞读取 180 µs 计算。引脚仿真不包含真实 USB 调度、分次写入间停钟、Python 运行时间、信号完整性或温压影响。没有连接 FT232H 实板。详见[逐帧记录与源码摘要](jtag_rice_cosim.json)。

## 独立 JTAG 带宽

逐帧将 S2 的 8,192 B 原始输入写入激活 SRAM，再按地址读回。包含启动、提交、检查和读尾，计时排除建库与首槽选择。全程不发 GO，检查发起任务计数不变和回读字节相等。四种配置各运行 10 帧，取中位数。MB/s 采用十进制，每个方向只计有效载荷。

| TCK | 分块 | 写 MB/s | 读 MB/s | 写 / 读阻塞次数 |
|---|---|---:|---:|---:|
| 1 MHz | 原配置 | 0.1211 | 0.1187 | 6 / 18 |
| 1 MHz | 大分块 | 0.1227 | 0.1209 | 3 / 11 |
| 7.5 MHz | 原配置 | 0.8228 | 0.6821 | 6 / 18 |
| 7.5 MHz | 大分块 | **0.8739** | **0.7621** | **3 / 11** |

相对默认配置，写、读分别为 7.22×、6.42×。相同 7.5 MHz 下，增大分块分别提升 6.2% 和 11.7%。单向连续移位上限为 0.9375 MB/s，对应利用率 93.2% 和 81.3%。

- [主机驱动](../../../software/host/nocpu_jtag.py)新增 `--batch-stream`，需启用 MPSSE Fast-Stream。IR 15h 纯写分块从 512 增至 2,048 个字。一个逻辑批次可跨多次不超过 4,096 B 的 MPSSE 写操作，中间保持 Shift-DR，最后一次退出并检查粘滞状态。带寄存器回复的模型和定序器上传包仍限制在 1,024 B。
- IR 16h 独立读回从 128 增至 240 个字，最多 961 B。附带寄存器回复的输出批次从 110 增至 220 个字，预留头尾回复后最多 981 B。调度器检查未读回复总量不超过 1,000 B。压缩输入首字与同包末尾在高频下额外等待解码器，上传成功前不发 GO。传输异常会丢弃主机对 TAP 和驻留状态的假设。
- [高速时序档](../../JTAG_IO_TIMING.md)选用 132 ns 周期。保留原有 20 ns 外部裕量、FT232H 直连条件和 CDC 数据束上限。默认位流构建与驱动仍选择 1 MHz。

## 多程序激活驻留链

每组独立启动并按相同顺序执行 10 帧。前 4 帧用于第五阶段码表校准，报告第 4–9 帧的中位数。三条链的 1 MHz 旧分块结果与[第五阶段记录](ACTIVATION_TRANSPORT.md)逐帧一致。其余列统一使用新 RTL、7.5 MHz 和大分块，原接口逐程序加载模型，四程序使用 Rice，S2 使用 auto。第四阶段路径仅关闭激活压缩。计时含首槽选择、上传、执行、读回及清理，排除外部验证读取。

| 热帧 ms | 第五阶段 1 MHz | 原接口 7.5 MHz | 第四阶段路径 7.5 MHz | 第六阶段 7.5 MHz | 较第五阶段加速 |
|---|---:|---:|---:|---:|---:|
| 8×8 四程序 | 3.666 | 9.777 | 1.235 | 1.235 | 2.97× |
| 16×16 四程序 | 6.871 | 10.161 | 1.812 | 1.812 | 3.79× |
| ResNet-20 S2 | 92.343 | 79.754 | 22.654 | **21.227** | **4.35×** |

| 冷启动 ms，含建库与装脚本 | 第五阶段 1 MHz | 原接口 7.5 MHz | 第四阶段路径 7.5 MHz | 第六阶段 7.5 MHz |
|---|---:|---:|---:|---:|
| 8×8 | 21.750 | 10.087 | 6.260 | 6.260 |
| 16×16 | 25.161 | 10.471 | 6.871 | 6.871 |
| S2 | 334.649 | 80.063 | 57.355 | **56.274** |

S2 冷启动含 33.078 ms 建库、1.245 ms 安装脚本和 21.951 ms 首帧。原接口无需安装。S2 热帧相对同频原接口加速 3.76×，压缩比同频原始激活节省 1.428 ms。第五阶段单独测得 Python 编解码合计约 2.93 ms，因此在高速实板上，未压缩路径可能有更短的主机端到端延迟。两条小链均回退至原始激活。

| S2 热帧 | 1 MHz | 2 MHz | 3 MHz | 5 MHz | 6 MHz | 7.5 MHz |
|---|---:|---:|---:|---:|---:|---:|
| 大分块 ms | 91.041 | 50.762 | 37.338 | 26.597 | 23.911 | 21.227 |
| 原分块 ms | 92.343 | — | — | — | — | 22.258 |

7.5 MHz 下，原分块与大分块的阻塞读取中位数分别为 16 和 10 次。大分块将每次间隔改为 0 / 180 / 650 µs 时，热帧分别为 19.427 / 21.227 / 25.927 ms。20 组共 200 次链执行均与软件参考逐字节一致，完成计数及末任务周期一致，驻留整链周期与第五阶段相同。频率扫描仅代表引脚仿真。

## Rice 与布线后时序

[模型 Rice 解码器](../../../hardware/soc/rtl/control/npu_command_controller.sv)在 FPGA 配置下使用两个对齐的 32 位寄存器、5 位读指针和一个 32 位前视窗口。旧版每拍对 64 位缓存做可变右移，再按剩余位数对新字做可变左移。新版只在跨字时换寄存器，恰好耗尽并同时接收时直接把新字放在当前槽。段头最多 20 位，码字最多 16 位，尾部最多 31 位。无效位保持零。保留原有 RAW、Rice k=0–3、末尾补零、错误状态和每拍一个半字节的能力。模型常驻链在热帧不再重传模型，Rice 改动主要改善面积和时序。

Vivado 2018.2 在 xc7a35tcsg324-1 上分别实现两版。旧 Rice 对照只替换回第五阶段控制器源文件，使用与新版相同的高速约束和实现流程。[实现数据、内部路径、I/O 与 CDC](jtag_rice_fpga.json)取自布线报告。第五阶段历史资源和时序仅作为跨阶段参考。

| 指标 | 第五阶段 1 MHz | 旧 Rice 7.5 MHz | 新 Rice 7.5 MHz | 同频变化 |
|---|---:|---:|---:|---:|
| Rice LUT | 1,866 | 1,904 | **1,701** | −203（−10.7%） |
| Rice FF | 175 | 175 | 180 | +5 |
| 全芯片 Slice LUT | 19,909 | 20,122 | 19,888 | −234 |
| FF | 8,995 | 9,006 | 8,987 | −19 |
| BRAM36 / DSP48 | 13 / 83 | 13 / 83 | 13 / 83 | 0 / 0 |
| Rice 内部最大路径逻辑级数 | — | 26 | 20 | −6 |
| Rice 内部最大路径数据延时 ns | — | 17.623 | 16.236 | −1.387 |
| Rice 内部建立余量 ns | — | +2.342 | **+3.186** | +0.844 |
| Rice 内部保持余量 ns | — | +0.154 | +0.158 | +0.004 |
| 全芯片 WNS ns | +0.102 | +0.044 | **+0.138** | +0.094 |
| 全芯片 WHS ns | +0.031 | +0.045 | **+0.019** | −0.026 |

新版占用 LUT 95.62%、FF 21.60%、BRAM 26.00%、DSP 92.22%。两版 TNS / THS 均为 0，最差脉宽余量 +3.000 ns。实现器在两版上执行物理优化，模块外的变化也受摆放、复制及路由影响。新版最紧建立路径从 `i_npu/elem_pool_reg` 到 `i_rice/following_word_reg[1]/R`，22 级逻辑，19.392 ns 数据延时中布线占 14.284 ns。内部路径的起点和终点均限定在 Rice 寄存器，不能据其 +3.186 ns 推算整机频率。整机保持余量较小，后续优化宜优先缩短跨模块控制路径并重新检查保持时间。

新版 JTAG 的 TDI、TMS 和 TDO 最差建立余量分别为 +30.998、+29.431、+12.543 ns，最差保持余量分别为 +40.107、+39.129、+49.945 ns。72 条请求、37 条响应跨域载荷的 20 ns 约束余量分别为 +18.257 和 +17.989 ns。内部未约束最大延时端点和布线错误均为零。CDC-15 仍有 109 条有界握手载荷警告，无 Critical CDC。保留 DSP 流水、复位组合逻辑 LUTAR-1 和异步按键 `rst_ni` 的 TIMING-18 告警。日志中两条 Critical Warning 均涉及报告选项 `-nets` 已弃用。旧版 Vivado 表格的可用容量列位置与原摘要解析不同，已修正构建脚本的显示列并用本次原始报告复核。

## 验证与复现

- 两版在 322 组、89,889 周期内比对全部输出和缓存内容，覆盖所有指针位置、随机背压、跨字补数、非法头、超长商和错误填充。脚本默认用可移植移位寄存器实现作参考，本次也独立回放了冻结的第五阶段源码。
- Rice 软件模型、RTL 直连和 JTAG 的模型加载推理与异常 CSR 轨迹、PCIe DMA 回归通过。FPGA 存储配置下额外回放直连和 7.5 MHz JTAG 两套轨迹。7.5 MHz 大分块另通过 4 项激活、6 项模型库及脚本引脚测试。
- 生成位流时的软件基线为 185 项，181 项通过、1 项跳过、3 项报错。后续修复并增加 1 项回归测试后，**186 项全部通过，无跳过**。7 个发布模型的 112 帧整数输出与编码字节均匹配 golden。

### 软件回归修复

快速 MPSSE 已返回周期数时直接复用，否则通过寄存器 `0x38` 读取，兼容无 `transport` 属性的会话。参考推理与模型库校验统一检查元数据，并要求整个模型镜像能以 `auto` 或历史 `off` 调度逐字节重建。测试覆盖调度字单比特破坏、元数据不一致和错误 golden。未重写发布模型包，未修改 RTL 或编译器默认调度。

本工作区已有的 ONNX、PyTorch 等依赖位于 `build/model_lib/deps`。可选 USB 依赖安装在单独目录，供后端解析测试使用，无需连接板卡。在仓库根目录复现完整软件检查可运行以下命令。

```bash
# 仅首次准备 USB 依赖时执行
python3 -m pip install --target build/sw_regression/usb_deps pyftdi pyusb libusb-package
PYTHONPATH="$PWD/build/sw_regression/usb_deps:$PWD/build/model_lib/deps" \
  python3 -m unittest discover -s software/tests -v
python3 software/zoo/check_golden.py
```

### FPGA 验证

在仓库根目录运行。S2 需要已有 `build/resnet20_public_vc707` 测试数据。执行多组对比时分别启动进程以隔离冷启动与周期学习。

```bash
python3 hardware/npu/scripts/test_rice_banks.py
python3 hardware/npu/scripts/test_rice_codec.py --output build/phase6/rice
mkdir -p build/phase6
verilator --binary --timing -DCHIPDESIGN_FPGA_MEM -DNPU_ENABLE_OP_TRACE=0 \
  -DNPU_ENABLE_WAVE_TRACE=0 -Wno-fatal -j 6 --top-module tb_npu_pin_cosim \
  --Mdir build/phase6/obj -f hardware/soc/sim/filelists/chipdesign_nocpu.f \
  hardware/soc/sim/tb/tb_npu_pin_cosim.sv
sim=build/phase6/obj/Vtb_npu_pin_cosim
board=verification/fpga/board
python3 "$board/check_activation_codec.py" --verilated "$sim" \
  --fixtures build/resnet20_public_vc707 --tck-khz 7500 --batch-stream
python3 "$board/check_model_library.py" --verilated "$sim" --tck-khz 7500 --batch-stream
python3 "$board/benchmark_resident_chain.py" --verilated "$sim" --case resnet20-s2 \
  --io-only --frames 10 --tck-khz 7500 --batch-stream --output build/phase6/raw_io.json
for mode in legacy chain compressed; do
  python3 "$board/benchmark_resident_chain.py" --verilated "$sim" --case resnet20-s2 \
    --modes "$mode" --rice auto --cold --frames 10 --gap-us 180 --tck-khz 7500 \
    --batch-stream --output "build/phase6/s2-$mode.json"
done
python3 hardware/fpga/scripts/build_nocpu.py --vivado-root "$VIVADO_ROOT" \
  --output build/phase6/rebuild --mhz 50 --cols 8 --tck-khz 7500 --implement
```

将 `--case` 换为 `8x8` 或 `16x16` 时使用 `--rice on`。省略 `--batch-stream` 即原分块。板上对照可将 `--verilated "$sim"` 换为 `--ftdi-url ftdi://ftdi:232h/1`，按[时序说明](../../JTAG_IO_TIMING.md)从低速验证。实板模式记录主机墙钟时间。

本次通过时序和位流生成检查的新版 bit 文件 SHA-256 为 `04b3207990c1eb4e14df28ab690e5167b6fe92ef7e8d4266108c7816560f0a0c`。
