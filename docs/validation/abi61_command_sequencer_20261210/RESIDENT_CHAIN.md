# 多程序激活驻留链性能测试

在 1 MHz TCK、每次阻塞读取假设等待 180 µs 的条件下，逐程序提交 8 字控制脚本使四程序残差链的模拟时间缩短 4.0%～4.5%。ResNet-20 的第二阶段仅缩短 0.23%～0.26%，首次运行还会多花约 2.7 ms。现有应用默认沿用原驻留接口。

## 运行方式

四种方式都在每次执行链时重新加载同一组模型，主机仅写首个输入和读最终输出。中间激活保留在 SRAM。

| 方式 | 控制与数据传输 |
|---|---|
| 原驻留接口 `legacy` | 主机通过 `Npu.run_resident` 发送 START、轮询状态并 ACK。模型和激活使用 Fast-Stream。 |
| 逐程序短脚本 `control` | 每个程序由主机切换模型并配置输入，由片上执行 START、WAIT、ACK、END。每次 8 字，一次装满 FIFO。 |
| 整链脚本 `full` | 首次 GO 后由定序器执行多个程序，模型和输入也经过脚本 FIFO。主机按空位补写。 |
| 合并补写 `batched` | 与整链脚本使用相同指令流。每批补写、尾字确认、下一次空位查询合并到一次 USB 往返。 |

短脚本仍需主机在程序之间切换模型。RTL 在定序器繁忙时独占下游控制器，模型无法同时通过普通主机接口写入。

对完全驻留的输入，驱动配置零长度 HOST_SPAN，以连续 JTAG 扫描提交输入并接收前一次回复。驱动确认写入与提交成功后才发送 GO。预测等待扣除 GO 回复及状态提交期间已经经过的 154 个 TCK，预测不足时只补读状态。没有主机读回的中间程序仅在首次学习等待时间时读周期。中间程序可通过寄存器 0x38 单独复核周期。

## 热运行对照

测试采用 Verilator 5.050 和 FPGA 存储配置，50 MHz 系统时钟。每种方式使用首帧预热一次，交替正序和逆序测试。每组统计中位数，单位为 ms。四程序链每组 3 帧，ResNet-20 第二阶段每组 2 帧。所有路径都核对了每帧最终输出及发起、完成任务计数。

| 工作负载 | 模型编码 | 原驻留接口 | 短脚本 | 整链脚本 | 合并补写 |
|---|---|---:|---:|---:|---:|
| 8×8 残差链 | 原始 | 29.787 | 28.463 | 79.114 | 56.074 |
| 8×8 残差链 | Rice | 29.147 | 27.823 | 75.684 | 53.724 |
| 16×16 残差链 | 原始 | 32.859 | 31.535 | 93.346 | 65.986 |
| 16×16 残差链 | Rice | 32.027 | 30.703 | 88.794 | 62.874 |
| ResNet-20 第二阶段 | 原始 | 500.765 | 499.615 | 未测 | 未测 |
| ResNet-20 第二阶段 | Rice 自动 | 434.171 | 433.021 | 未测 | 未测 |

四程序残差链包含卷积、残差相加、全局平均池化和全连接。8×8 与 16×16 指输入空间尺寸。参考值来自未拆分模型。ResNet-20 使用通过仓库 SHA-256 核对的样本和分块计划，以全图整数参考核对第二阶段的全部 4,096 字节输出。计时只覆盖 11 个程序及其模型加载、8,192 字节输入和最终读回。使用 Rice 自动模式后，模型载荷从 42,944 降至 34,916 字节，光传输这 34,916 字节在 1 MHz 下就需要 279.328 ms。此时压缩模型的收益大于减少控制往返的收益。

## 冷启动和通信延迟

ResNet-20 第二阶段使用同一首帧、Rice 自动模式，各路径使用独立新会话且不预热，结果如下。

| 方式 | 时间 ms | 往返 | 脚本字数 |
|---|---:|---:|---:|
| 原驻留接口 | 435.305 | 131 | 0 |
| 短脚本 | 438.032 | 108 | 88 |
| 整链脚本 | 1695.844 | 4214 | 11180 |
| 合并补写 | 1192.204 | 1416 | 11180 |

8×8 Rice 四程序链的热运行中位数如下。短脚本节省 17 次往返，但增加 1,736 个 TCK。若扫描和往返次数保持不变，在 1 MHz 下两者大约在 102 µs 每次往返时持平。缓存状态、执行时间和实际 USB 调度均可能改变该估计。

| 假设每次往返等待 | 原驻留接口 ms | 短脚本 ms |
|---|---:|---:|
| 0 µs | 22.667 | 24.403 |
| 180 µs | 29.147 | 27.823 |
| 650 µs | 46.067 | 36.753 |

以上数据均来自驱动与 SoC RTL 的 JTAG 引脚级联合仿真。模拟时间按 TCK 和阻塞读取间隔计算，不含 Python 执行、主机 sleep、操作系统及实际 USB 开销。完整脚本预先构造。板测模式按主机墙钟计时。小于 1% 的差异需要实板复测。[逐帧记录](resident_chain_cosim.json)包含各模式的传输量、TCK、往返次数、最后一个程序的周期和输出摘要。

## 使用与复现

```python
# 每次 load_model 后调用一次。无主机输入或无需读回时传空列表。
out = npu.run_resident(writes=writes, reads=reads, sequenced=True)

# 也可在已有 ResNet 分块计划中为第二阶段启用逐程序短脚本。
runtime = HybridRuntime(npu, plan, rice="auto", sequenced=True)

# 对已编码的整链脚本启用合并补写。完成后由调用方检查终态并清理。
status = seq.run(program, burst=True, batch_refills=True)
```

从仓库根目录按[单帧测试说明](FAST_STREAM.md)构建 Verilator 可执行文件。ResNet-20 还需要本地 `build/resnet20_public_vc707` 样本、golden 和分块计划，可通过 `--fixtures` 指定目录。

```sh
bench=verification/fpga/board/benchmark_resident_chain.py
sim=build/seq_cosim/obj/Vtb_npu_pin_cosim
out=build/seq_cosim/phase2
for shape in 8x8 16x16; do
  for rice in off on; do
    python3 "$bench" --verilated "$sim" --case "$shape" --rice "$rice" --output "$out/$shape-$rice.json"
  done
done
for rice in off auto; do
  python3 "$bench" --verilated "$sim" --case resnet20-s2 --rice "$rice" --frames 2 --output "$out/resnet20-s2-$rice.json"
done
for mode in legacy control full batched; do
  python3 "$bench" --verilated "$sim" --case resnet20-s2 --rice auto --frames 1 --cold --modes "$mode" --output "$out/long-$mode.json"
done
for gap in 0 650; do
  python3 "$bench" --verilated "$sim" --case 8x8 --rice on --gap-us "$gap" --modes legacy control --output "$out/gap-$gap.json"
done
```

已配置定序器位流的 EGo1 可用 `--ftdi-url ftdi://ftdi:232h/1` 替换 `--verilated "$sim"`，按实际设备调整 URL，并单独指定板测输出文件。
