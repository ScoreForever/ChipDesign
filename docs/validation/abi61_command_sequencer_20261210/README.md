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

引脚级测试使用 50 MHz 核心和 1 MHz TCK。原始镜像和 Rice 镜像各跑一次四程序驻留链，逐字读回五个 INT32 logits。定向负例覆盖 FIFO 满、错误指令、非法工作顺序、模型前置条件、运行中故障、被拒绝的并行主机操作、清理和引脚复位。单元测试另外覆盖主机延迟接收回复和输入超时。

## EDA 复现

沿用课程 180 nm 流程、两颗 8 KiB SRAM、50 MHz 核心和 1 MHz TCK。裸片每边上限为 1950 µm。课程后端运行根目录为 `~/chip-fullstack-2026/abi61_sequencer_20261210/v2`，原 ABI 6.1 的交付目录仍可用于对照。
