# ABI 6.1 片上命令定序器

本版以 `d2dc80260afcfeab1c54e149b5610a4c8cb010b7` 为基线。其硬件树与已上板和完成课程版图验收的冻结 RTL 一致。定序器放在系统时钟域的传输端与 ABI 控制器之间。主机装入一段脚本并启动，定序器依次取得命令回复，在芯片内部等待每次推理完成。四程序驻留链可以按顺序加载各份模型并复用片上中间激活。

## RTL 接口

现有 JTAG 指令、跨时钟域协议、算子和两颗 SRAM 直接复用。脚本入口是 8 × 32 位 FIFO。每组写入使用一次普通 ABI 写入设置地址，组内其余数据可用原有 Fast-Stream 写入。只有一个主机生产者。在途命令段由定序器独占下游控制器，主机可访问定序器的状态和脚本入口。原 ABI 的 IRQ 继续报告程序级事件。主机以定序器状态确认整段结束。

| 地址 | 访问 | 语义 |
|---|---|---|
| `0x3f000` | 读 | 能力签名 `0x53455101` |
| `0x3f004` | 读 | 位 3:0 空闲字数，位 4 运行中，位 5 完成，位 6 失败，位 12:8 错误码，位 31:16 已消耗字数（饱和到 65535） |
| `0x3f008` | 写 | `1` 启动已经装入首字的段，`2` 清理空闲定序器的 FIFO 和状态 |
| `0x40000–0x40fff` | 对齐写 | 所有地址都是向同一个 FIFO 写入一字的别名。满或终态时返回 ABI 错误 4 |

| 指令头 | 后续字 | 行为 |
|---|---|---|
| `0x01000000 \| op` | 地址、数据 | 执行 ABI 操作 2–8，等回复。非写操作的地址和数据为零 |
| `0x02000000` | 无 | 紧跟每条成功提交的 `START`。片上读 ABI 状态，等待 `DONE` 或报告 `FAULT` |
| `0x03000000 \| n` | 起始地址、n 个数据字 | 以 4 字节为步长发 n 次 ABI 写命令，n 取 16 位非零值 |
| `0xff000000` | 无 | 成功结束，主机按原 ABI 读回结果 |

终态保留至显式清理。脚本词法错误、任一 ABI 命令错误或执行故障都会终止脚本，保留错误码和已消耗字数。解析器缺少后续字时，在 50 MHz 下等待约 1 秒后返回错误 10。推理及下游 ABI 命令由原控制器看门狗计时。发生部分执行后，可以读状态并按原 ABI 恢复 NPU，再清理定序器和装载新段。

切回普通主机推理时，若脚本换过模型，用 `Npu.load_model` 更新模型和软件端清单。若模型相同且脚本为驻留输入设置了 `HOST_SPAN`，在任务 ACK 后写 `npu.write(0x7c, 0)`，恢复普通的完整输入上传。

## 前仿复现

运行环境是 Icarus Verilog 或 Xcelium，Python 需能运行现有驻留参考模型。以下命令从仓库根目录执行。

```sh
iverilog -g2012 -s tb_npu_cmd_sequencer -o /tmp/tb_npu_cmd_sequencer.vvp \
  hardware/soc/rtl/control/npu_cmd_sequencer.sv hardware/soc/sim/tb/tb_npu_cmd_sequencer.sv
vvp /tmp/tb_npu_cmd_sequencer.vvp
python -m unittest software.tests.test_npu_sequencer -v
python hardware/npu/scripts/test_command_sequencer.py --simulator xrun --memory behavioral
python hardware/npu/scripts/test_command_sequencer.py --simulator xrun --memory fpga_mem \
  --output build/command_sequencer_fpga_mem
python hardware/npu/scripts/test_command_sequencer.py --simulator xrun --memory ra1shd \
  --macro-model /path/to/RA1SHD_2048x32M8.v --output build/command_sequencer_ra1shd
```

`--generate-only` 可单独导出 `raw_program.json`、`rice_program.json` 和预期结果地址。连到支持定序器的板卡后，从上电或管脚复位状态开始，用 `python software/host/npu_sequencer.py run --program build/command_sequencer/rice_program.json --backend mpsse --burst --fast` 提交对应脚本。

引脚级测试使用 50 MHz 核心和 1 MHz TCK。原始镜像和 Rice 镜像各跑一次四程序驻留链，逐字读回五个 INT32 logits。定向负例覆盖 FIFO 满、错误指令、非法工作顺序、模型前置条件、运行中故障、被拒绝的并行主机操作、清理和引脚复位。单元测试另外覆盖主机延迟接收回复和输入超时。

| 前仿项目 | 结果 |
|---|---|
| 定序器单元 | Icarus 通过。覆盖块写、成功和故障的 WAIT、命令回复背压、FIFO 满、上传超时及缺失 WAIT |
| 引脚级定序器 | Xcelium 的行为 RAM、FPGA 存储逻辑、ASIC 宏功能模型均通过。每种配置执行 413 条 JTAG 命令、1,119 个连续 Fast-Stream 数据字 |
| 四程序驻留链 | 原始镜像 514 个脚本字，Rice 镜像 494 个。两组最终 INT32 输出均为 `[-28, 17, 25, -14, 1]` |
| 旧接口回归 | 物理 JTAG 基线通过，193 条命令、365 次突发扫描。行为 RAM 和原厂 ASIC 宏模型各通过 85 个程序用例 |
| 既有专项 | 激活驻留／Rice 对照、Rice 装载、早退和混合 W2 均通过 |
| 主机回归 | 5 项定序器客户端测试及 45 项相关运输、RPC、性能与 INT4 测试通过 |

厂商 SRAM 模型的 RTL 功能前仿使用零延迟连线。在 Xcelium 直接启用其正 hold 限值会触发模型诊断，因此这组功能测试关闭模型时序检查。门级 SDF 流程单独启用时序检查并记录其反标覆盖率。

[前仿结果和输入哈希](front_validation.json)

## 主机链路联合仿真

用真实 Python MPSSE 客户端驱动 RTL JTAG 引脚。两程序链使用同一模型、输入和驻留布局，50 MHz 核心、1 MHz TCK。第二个程序直接使用第一个程序保留的激活，所有传输组合均读回 `[0, 4, 0, 1, 1, 0, 3, 3]`。

| 方式 | 原始镜像 TCK 周期／往返 | Rice 镜像 TCK 周期／往返 |
|---|---:|---:|
| 当前主机调度 + Fast-Stream | 8,285／19 | 6,596／17 |
| 片上定序器 + Fast-Stream | 11,865／57 | 10,223／49 |
| 片上定序器 + 单字写 | 48,664／632 | 42,196／548 |

往返由联合仿真统计，USB 额外等待设为 0。这个小链的模型载荷仅 160 B／88 B，8 字 FIFO 每次补充的状态读和组开销占比较高。在这个用例上，定序模式保留了片上任务等待功能，但整体传输开销高于已有的主机 Fast-Stream 调度。

[定序器联合仿真](mpsse_cosim.json) · [主机调度对照](mpsse_baseline_fast.json) · [恢复 HOST_SPAN 后的普通推理](mpsse_mixed_usage.json)

## EDA 复现

沿用课程 180 nm 流程、两颗 8 KiB SRAM、50 MHz 核心和 1 MHz TCK。裸片每边上限为 1950 µm。课程后端运行根目录为 `~/chip-fullstack-2026/abi61_sequencer_20261210/v2`，原 ABI 6.1 的交付目录仍可用于对照。

综合使用 Genus 19.17。新版和基线使用相同标准单元库、硬 SRAM 库、时钟门控选项和时钟约束。以下面积是映射库单元面积。

| 设计 | 单元数 | 面积 |
|---|---:|---:|
| ABI 6.1 基线 | 56,331 | 2.059433 mm² |
| 加入定序器 | 57,606 | 2.089727 mm² |
| 新版中的定序器 | 1,313 | 0.030535 mm² |

整芯片映射面积增加 **1.47%**。定序器的 FIFO 映射为 256 个触发器，存储位面积 **0.010682 mm²**。新版综合网表仍包含两颗 RA1SHD SRAM，完整的定序器包含 438 个时序单元。综合报告中的 setup 余量为 **+5.712 ns**。

同版映射网表在 Xcelium 完成了 413 条命令和 1,119 个 Fast-Stream 数据字的功能回归。这一步使用综合门级网表和硬宏功能模型，布局后的延迟反标另行执行。

[映射综合与基线对照](synthesis.json)

### 首轮布线后检查

Innovus 21.16 已完成布局、CTS、布线并导出首轮网表、SDC、SPEF、SDF、DEF、LEF 和 GDS。裸片为 **1949.36 × 1949.92 µm**，核心面积 **2.715243 mm²**。已放置的 68,414 个活动标准单元约占 **1.423578 mm²**，两颗 SRAM 共占 **0.802887 mm²**。定序器的 **1,564 个**活动单元占 **0.033391 mm²**，约为核心面积的 **1.23%**。该模块面积用导出的 DEF 与 LEF 独立核对。

Innovus 的实际布线寄生下，setup 为 **+0.187 ns**，TNS 为 0。Hold 为 **−0.042 ns**，TNS 为 **−0.169 ns**，共 **9 条**相邻阵列 deskew 寄存器间的 Q→CN 路径。最终报告中的信号几何规则仍有 **19 项**，集中在 M3 至 M5 的普通走线。电源 DRC、Innovus 工艺天线及未放置单元数均为 **0**。连通性报告保留 Lab 4 所述的 VDDPST 和 VSSPST 原生侧轨诊断，完成几何修复后还需以同版合并 GDS 的 Calibre 比对复核。

附加 RC 压力分析在 **+20% RC** 的 setup 视图仍有 **+0.155 ns**，在 **−20% RC** 的 hold 视图仍有上述 9 条违规。有效电气规则报告中最大转换时间有 146 个违规报告条目，最差超出 **0.119 ns**，最大电容有 2 个违规报告条目，最大扇出为零。报告条目数按工具报告计，单一网络可出现多项。

[首轮布线实测与报告哈希](initial_postroute.json) · [定序器 DEF／LEF 面积](sequencer_def_lef_area.json) · [旧候选 I 同口径放置面积](baseline_i_placed_area.json) · [课程 Lab 4 的连通性检查边界](https://full-stack-ai-chip.tianyuj.com/lab-4/)

### 首轮门级后仿及等价复核

同一布线网表的三角 SDF 后仿均通过。每角使用 50 MHz 核心和 1 MHz TCK，执行同一套 **413 条 JTAG 命令、1,119 个 Fast-Stream 字**的功能回归，包含原始与 Rice 四程序链、非法顺序、任务故障和复位恢复。每角反标 **548,010 / 557,016** 条路径延迟（98.38%），**80,514 / 80,514** 项启用时序检查全部反标，反标错误为零。CDC 接收端沿用 36 项时序检查例外，日志仍保留库模型警告。

Formality 首次调用引用路径错误。修正为本次真实的映射网表并核对两份网表哈希后，功能等价性通过。PrimeTime 的独立 TT25 标准单元和 IO 检查为 **+8.746 / +0.031 ns**。该次 PrimeTime 对 SRAM 使用黑盒，SRAM 接口的实际时序以 Innovus 的结果为准。

[SS125／MAX](sdf_initial_ss125.json) · [TT25／TYP](sdf_initial_tt25.json) · [FFM40／MIN](sdf_initial_ffm40.json) · [独立 STA 和 Formality 回执](sta_lec_initial.json)

### 首轮封环、填充和 Calibre

同版 GDS 完成封环和 Dummy Fill，实际外轮廓 **1980 × 1980 µm**。Calibre 的 **523** 条 DRC 规则中有 **6** 个课程阻塞性标记，M4 间距 2 个、M5 间距 4 个。天线和打线焊盘各 **0** 违规。LVS 在课程 **3.48%** IO 电阻容差下仍为 `INCORRECT`，12 个端口匹配，实际存在连通性、网络数和器件数差异。ERC 有 **7** 个层次标记，待评审。首轮封环文件是诊断候选。

[同一 postDummy.gds 的 Calibre 回执与哈希](lab5_initial.json)

首轮已布线导出位于服务器运行根目录下的 `pnr/outputs/`。合并后的诊断 GDS 为 `lab5/work/postDummy.gds`，LVS 检查在 `lab5/work/lvs/`。用于复查的工艺库及数据库留在课程服务器。

[首轮 Innovus 全片图](initial_layout.png)
