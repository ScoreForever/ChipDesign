# 单帧推理的 Fast-Stream 数据通路

在已经加载模型的 Fast-Stream 会话中，调用 `npu.infer_sequenced(payload)`。输入和输出都是与 `npu.infer` 相同的打包字节。原接口仍是默认路径，通用的 `Sequencer.run` 仍支持多程序脚本。

```python
from nocpu_jtag import Npu, create_transport

transport, close = create_transport("mpsse", fast=True, tck_khz=1000, sys_clk_mhz=50)
try:
    npu = Npu(transport)
    npu.load_model(package, rice="auto")
    output = npu.infer_sequenced(payload)
    print(transport.last_cycles, transport.last_sequenced_ms)
finally:
    close()
```

## 事务和恢复

1. 首次使用时核对签名、FIFO 和模型输入输出配置。完整帧模式会复原先前设置的 HOST_SPAN。主机预填全部 8 个控制字，内容为 START、WAIT、ACK 和 END。输入通过普通激活地址窗口写入，首字设置地址，后续数据走 IR 15h。主机在收到所有写入和 INPUT_COMMIT 的成功回复后才发送 GO。带待读回复的上传包超过 1,024 字节时，先取回寄存器回复，余下输入分批发送。
2. GO、按同一模型上次周期预测的等待和首次状态读取合并提交。未完成时只读状态。检查完成标志、错误、消耗字数和空位数。
3. 通过 IR 16h 读回多字输出，同时读周期并清理已验证成功的定序器。ACK 已由片上执行。连续成功推理可复用空 FIFO 和输入输出配置。主机阶段计时依次为 `upload_ms`、`run_ms`、`read_clear_ms`，包含通信和软件时间。

单个传输会话只允许一个生产者。发生异常时先检查 `Sequencer(transport).status()` 和控制器状态。不得盲目重发 GO。上传中断可能留下已填充的 FIFO，完成或故障状态也可能仍被保留。确认空闲并完成必要的控制器恢复后，再显式调用 `seq.clear()`。通用脚本更换模型后需重新调用 `load_model`。

## 引脚级联合仿真

测试使用 Verilator 5.050、生产 RTL 的 FPGA 存储配置、50 MHz 系统时钟和 1 MHz TCK。Python 驱动真实生成 MPSSE 字节，经 RtlFtdi 驱动 JTAG 引脚。每个模型加载一次，每条路径先预热一次，再执行相同的 16 帧。计时排除加载和脚本构造。测试核对每帧输出和整组任务发起、完成计数，计数检查在计时区间外。

模拟耗时按 TCK 数和每次阻塞读取的 **180 µs 假设间隔** 计算，间隔可通过 `--gap-us` 调整。这里没有测量实际 USB、系统调度或 Python 开销。完整脚本的仿真轮询不附加主机休眠，板测保留原有 1 ms 轮询间隔。以下是模拟中位数，单位为 ms。加速比以完整脚本为基准。原接口指使用 Fast-Stream 的 `Npu.infer`。

| 模型 | 原接口 | 完整脚本 | 仅控制命令 | 加速比 | 完整脚本 → 仅控制命令的往返次数 |
|---|---:|---:|---:|---:|---:|
| ECG | 2.606 | 6.960 | 3.453 | 2.02× | 19 → 3 |
| HAR | 6.765 | 25.968 | 7.612 | 3.41× | 67 → 3 |
| MNIST-L | 5.752 | 19.974 | 6.599 | 3.03× | 52 → 3 |
| Fashion CNN | 5.845 | 19.974 | 6.692 | 2.98× | 52 → 3 |
| KWS-M | 5.578 | 15.253 | 6.425 | 2.37× | 40 → 3 |
| KWS-L | 5.544 | 15.253 | 6.391 | 2.39× | 40 → 3 |
| GTSRB-L | 21.088 | 83.064 | 22.294 | 3.73× | 209 → 5 |

[逐帧数据](fast_stream_cosim.json)包含三条路径的 TCK、阻塞读取次数、模拟时间及每组最后一帧的 NPU 周期。原接口在本组热推理中每帧只需要一次往返。优化版保留启动前的确认和清理前的终态检查，大输入还需分批上传。

## 复现

从仓库根目录运行以下命令。联合仿真使用 POSIX 命名管道。

```sh
mkdir -p build/seq_cosim
verilator --binary --timing -DCHIPDESIGN_FPGA_MEM -Wno-fatal -j 4 \
  --top-module tb_npu_pin_cosim --Mdir build/seq_cosim/obj \
  -f hardware/soc/sim/filelists/chipdesign_nocpu.f hardware/soc/sim/tb/tb_npu_pin_cosim.sv
python3 verification/fpga/board/benchmark_sequencer.py \
  --verilated build/seq_cosim/obj/Vtb_npu_pin_cosim --gap-us 180 \
  --output build/seq_cosim/comparison.json
python3 -m unittest software.tests.test_fast_sequenced_infer -v
```

实板复测需要已配置定序器位流且处于空闲状态的 EGo1。按实际连接选择 FTDI URL。程序会加载测试模型并执行推理，按主机墙钟计时。

```sh
python3 verification/fpga/board/benchmark_sequencer.py \
  --ftdi-url ftdi://ftdi:232h/1 --output build/seq_cosim/board.json
```
