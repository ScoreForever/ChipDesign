# EGo1 上板配置与 DSE 对照包

硬件和主机代码固定在提交 `169846fb7d20000cc68b5880fb8172b792337f4f`。两组共用该提交构建的 **50 MHz EGo1 镜像**，目标为 `xc7a35tcsg324-1`、8×8 阵列、TILE=16、FPGA BRAM。关闭逐拍与逐算子 trace，保留 24 项全局计数器。主机使用同一提交的 `software/host/nocpu_jtag.py`，通过 FT232H MPSSE，起始 TCK 为 1 MHz。两组均关闭 Fast JTAG 和 Rice 装载，采用 ABI 5.0 格式的 INT4 包。

| 包 | 选择 | FPGA 内存模式 RTL 周期，首次 / 同输入重复 |
|---|---|---:|
| `default/` | 默认融合、`schedule=auto`、默认 SRAM 布局 | 931 / 931 |
| `selected/` | 预算 24 的 DSE 排名第一，`c008` | 919 / 919 |

两包共用 `input.bin`（80 B）和 `golden.bin`（640 B）。每包均通过 RTL 全写回数值检查，两个运行的 24 项计数器存于 `rtl_reference.json`。RTL 测试使用 `fpga_mem` 并打开逐算子计数以满足原测试台的检查；计划中的板上构建关闭两种 trace。`freeze.json` 保存源码提交、配置、入口和产物 SHA-256。

## 后续构建与验收

在能运行 Vivado 的构建主机上，用固定提交的干净 checkout 构建。`repo` 指向该 checkout，`out` 指向新的构建目录。

```sh
test "$(git -C "$repo" rev-parse HEAD)" = 169846fb7d20000cc68b5880fb8172b792337f4f
CHIPDESIGN_TRACE=0 vivado -mode batch \
  -source "$repo/hardware/fpga/scripts/build_ego1.tcl" \
  -tclargs "$repo" "$out" 4 50 implementation 8
```

## Vivado 2022.2 构建结果

50 MHz 构建通过验收，实际 MMCM 周期为 **20.000 ns**。布线后 setup WNS 为 **0.000 ns**（最差路径标为 `MET`，显示精度下余量为零），hold WHS 为 **+0.021 ns**，setup 和 hold 均有 **0 个失败端点**。写 bitstream 的 DRC 记录 0 个错误、163 个警告，BRAM 检查通过。最终使用 17,968 / 20,800 LUT、85 / 90 DSP、4 / 50 BRAM Tile。[50 MHz bitstream](vivado_50mhz/fpga_top.bit)、[构建回执与 SHA-256](vivado_50mhz/receipt.json)、[布线后时序](vivado_50mhz/route_timing_summary.rpt)。

### 最初的 57.143 MHz 尝试

冻结提交已完成布局布线及一次物理优化后的重布线。MMCM 实际周期为 17.500 ns，对应 57.142857 MHz。布线后 setup WNS 为 **−2.014 ns**，TNS 为 −169.614 ns，218 个 setup 端点失败。Hold WHS 为 +0.023 ns，0 个 hold 端点失败。写 bitstream 的 DRC 记录 0 个错误、167 个警告，BRAM 检查通过。最终使用 18,380 / 20,800 LUT、85 / 90 DSP、4 / 50 BRAM Tile。

最差 setup 路径从命令控制器 `host_span_reg[31]` 到 Rice 解码器 `bits_reg[57]`。Vivado 写出 `.bit` 后因 setup 失败退出。已核对远端和本地生成文件的 SHA-256，归档为未通过验收的调试产物。[构建回执与哈希](vivado_57mhz/receipt.json)，[布线后时序](vivado_57mhz/route_timing_summary.rpt)。

## 板测 TODO

上板时先核对 50 MHz 镜像的 SHA-256，烧录一次并读取状态确认目标。主机使用 `sys_clk_mhz=50.0`，对两包各执行同样的序列。每组从复位开始，用 `Npu.load_model(package, rice=False)` 装载一次，再用同一输入连续 `Npu.infer(frame)` 两次。每次比较输出字节与 `golden.bin`，读取 `Npu.performance()` 的全部计数器。分别报告首次和重复推理的 `active_cycles`，用 `默认周期 / 优选周期` 计算板测加速比，与 `rtl_reference.json` 对照。
