# JTAG 主机工具（ABI 6.1 及扩展）

当前主机使用 INT4、W2 / 8×8 描述符格式。先按板卡连接配置启动 OpenOCD，加载
`software/host/nocpu_openocd.cfg`；默认 Tcl RPC 为本机 6666 端口，TCK 配置为 1 MHz。

每条逻辑命令默认用一个 RPC，在 OpenOCD 内执行完整的 pending 预检查、提交和应答轮询。
返回后仍检查字段宽度、完成状态、地址回显和 NPU 错误码。burst 数据通路保留，按每批最多
64 个字传输。MPSSE 后端另支持 Fast-Stream。寄存器与能力探测见[控制协议](../../docs/CPU_LESS_CONTROL.md)。

## 双 SRAM 浅层常驻

将 `software/host` 加入模块搜索路径。`first` 和 `second` 是模型字典，`frames` 提供已打包的输入帧。会话独占设备，构造时安装浅层。

```python
from two_stage import TwoStage, compile_stages

session = TwoStage(npu, compile_stages(first, second))
for frame in frames:
    result = session.infer(frame)
    print(result.early, result.margin, result.model_payload_bytes, result.output)
```

浅层末条 Exit 的分差达到阈值时无需传输深层。其他帧由会话补传深层，复用片上特征，读回后恢复浅层。需要 `0x88` 返回 `0x53540101`。接口不依赖 FPGA 模型库。详见[训练、布局和验证](../../docs/TWO_STAGE_EXIT.md)。

## 连续帧增量输入

以下示例各自从新加载的单模型开始。先检查编译后输入区域，推理结束时要保留下一帧仍会读取的字节。若后续输出或临时张量覆盖了输入，使用全帧 `infer`。重置、切换模型或传输失败后重新初始化窗口。

```python
previous = None
for frame in frames:
    current = bytes(frame)
    result = npu.infer_delta(current, previous)
    previous = current
    print(npu.last_delta_stats)
```

首次输入、硬件缺少 bit2 或编码器选择全帧时走普通输入。若每次只追加一列，且 `npu.features() & 0x0c == 0x0c`，可使用下列环形窗口。窗口和列长度均按字节计，须为 4 的倍数，列长度须整除窗口长度。

```python
from delta_stream import RingInputStream

ring = RingInputStream(len(full_window), col_bytes)
offset, payload = ring.initial_frame(full_window)
npu.set_input_ring(offset)
result = npu.infer(payload)
for column in columns:
    result = npu.infer_ring_step(ring, column)
```

切回普通输入前调用 `npu.set_input_ring(0)`。完整重写输入可重新同步主机和设备的窗口内容。

## 单次推理

```sh
python3 software/host/nocpu_jtag.py infer --package build/program \
  --input build/input.bin --output build/result.bin
```

## 同一连接加载一次、连续推理

```sh
python3 software/host/nocpu_jtag.py infer-many --package build/program \
  --inputs build/input0.bin build/input1.bin build/input2.bin \
  --output build/infer_many_results
```

输出目录必须是新目录。输入按参数顺序串行处理，输出为 `0000.bin`、`0001.bin` 等；
`report.json` 记录成功加载次数、完成的输入/输出和主机耗时。出错后停止，已完成结果保留，
报告的 `passed` 为 false。此报告表示协议操作完成，不代替应用的 golden/精度验证。

SDK 已支持同一模型连续推理，`infer()` 本身不重新加载：

```python
npu.load_model(package)
for frame in frames:
    result = npu.infer(frame)
```

独立启动多次单次 CLI 会分别加载模型；连续应用可使用 `infer-many` 或上述常驻会话。

## 对照与错误处理

`--legacy-rpc` 显式选择原来分开的预检查/提交/轮询 RPC，burst 仍然启用。
SDK 对应 `JtagTransport(rpc, batch_rpc=False)`。默认不会在错误后自动切换或重放操作。

RPC 断连或超时意味着操作可能已经执行。先检查/恢复当前状态，再决定下一步；工具不会
自动重发 START、COMMIT 或其他命令。连接的 socket 超时应为服务端事务留出足够响应时间。

```sh
python3 -m unittest discover -s software/tests -p 'test_nocpu*.py'
```

批处理测试通过真实 `tclsh` 执行协议脚本，覆盖占用、地址错配、设备错误、overrun、
超时/断连和不重放语义；缺少 `tclsh` 时会明确跳过这些 Tcl 执行测试。
