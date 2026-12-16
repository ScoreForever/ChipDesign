# NPU 架构（ABI 6.1 及扩展）

当前接口见[控制协议](CPU_LESS_CONTROL.md)，训练、分段布局和推理流程见[双 SRAM 两段式早退](TWO_STAGE_EXIT.md)。历史实现见 [ABI 4 基线](BASELINE_MAIN_20261106.md)和 [ABI 5 扩展记录](SOC_EXPANSION_20261106.md)。

## 默认实例树

主机负责训练、预处理、量化、静态图编译和存储分配；芯片不含指令 CPU，不解析 JSON。

```text
my_soc_top
├─ npu_jtag_transport：IR 0x12 普通命令、0x13/14 突发传输、0x15/16 Fast-Stream、握手邮箱 CDC
└─ npu_control_subsystem
   ├─ npu_cmd_sequencer：8 × 32 bit 命令 FIFO
   ├─ npu_activation_codec：可选输入解码，FPGA 配置另支持输出打包
   ├─ npu_model_library：仅 FPGA 专用配置
   ├─ npu_command_controller：模型/输入事务、完成保护、超时与复位
   ├─ npu_shared_store：模型旁路读取、镜像写入刷新与激活存储接口
   │  └─ npu_activation_store：两颗 8 KiB SRAM、逐宏互斥、激活缓存和写队列
   ├─ npu_trace_capture：可选逐算子摘要与 16 KiB 波形存储
   └─ npu_program_core：预验证、描述符调度、算子执行
      ├─ npu_mac_array：共享 8×8 MAC、双权重 bank、波前寄存器使能
      └─ requant_lane：双 lane 半字节输出、单次舍入
```

默认源文件表为 `hardware/soc/sim/filelists/chipdesign_nocpu.f`。默认阵列为 8×8。
`NPU_TILE=8` 是空间 tile 选项，不表示 8×8 MAC。ABI 4 及更早的旧模型必须重编译。
CPU、AXI 和旧课程代码不属于默认实例树。

## 算子和数值

- Conv：普通/深度卷积、1–7 矩形核及 1D；具体 stride、padding、对齐和容量条件由协议限定。
- FC：与 Conv 共用 MAC；两者均支持 signed i4 和 W2（t2/i2/s2）权重及 i4/u4 输入。
- MaxPool、AvgPool/GAP：一般窗口；AvgPool 输出整数和，平均比例并入后续 Requant。
- Add：同形状 i4/u4 输入，计算 `wa*a + wb*b`，支持满足协议条件的原地写回。
- ReLU、Requant：支持独立执行和合法后处理融合；不支持的配置在提交时拒绝。
- Exit：按分数差、最高分或无条件向前跳转。目标为程序末尾时可提前完成。

i4/u4 每 byte 两个元素，低 nibble 优先；原始张量为 i32。
每通道参数为一个 32-bit 字：signed bias 18 bit、Q8 multiplier 8 bit、shift 6 bit。
JSON 接受 Q15 multiplier，编译器规范化为 Q8，执行采用饱和左移后的单次舍入与 clamp。
ABI 2.x/3.0 二进制包不能复用，旧双次舍入精度结论也不适用。

## 融合与存储

编译器只省略单消费者且非模型输出的合法中间值，可按融合类型或节点关闭融合。
Conv/FC 可接池化、Requant、ReLU；Pool/Add 支持合法的 Requant/ReLU 后处理。
Conv→Conv 不融合，中间激活正常写回；关闭融合可能增加 i32 中间张量峰值；当前分配器可使用两颗 SRAM 的连续空闲空间。
结果槽、ready/valid 背压及层边界 drain 保证在途计算和写队列正确提交。

单模型的描述符、权重、参数占最多 8 KiB，放在第二颗 SRAM 高端；输入、中间值和输出共享低端 `16384-model_bytes` B。
最多 128 条物理描述符，执行地址为编译后的 byte offset，不做 tensor-ID 间接查表。
主机分析生命周期，硬件预验证形状、类型、有效区域和边界；成功才设置 model_valid。
来源（provenance）记录在 MODEL_COMMIT 期间暂存于激活区 `SCRATCH_BASE` 起的 `4*(op_count+1)` B，每条一个 32-bit word，不再占用标准单元寄存器阵列；提交后描述符与配置不可变，START 直接复用验证结论，不重复查找。
ReLU、Add 和 Exit 可在协议允许的条件下复用完全相同的区域。

两颗单端口 32-bit SRAM 按宏仲裁：模型通过不可变镜像读旁路访问，激活访问另一颗宏时可以同拍并行；同一颗宏每拍仍只有一次访问。旁路等待一拍后获得访问优先权，模型写入则阻塞旁路直到写队列落地。激活读缓存、写合并及转发保持 RAW 顺序；
孤立 nibble 写在仅有 byte 写使能的宏上使用读改写。提交和层边界等待必要的写入落地。
运行中锁定模型/输入，完成输出保留到 ACK；RESET/超时取消在途状态并清有效性，不清 RAM。
JTAG 只允许一条在途事务，超时后须检查状态，不能盲目重复 START/COMMIT。

未融合池化、K 组 2..16、输出位置 >16 的 Conv/FC 默认采用 K 组错峰调度（描述符 word13/14），使结果槽占用均匀分布，见 [错峰调度记录](FLEX_DATAFLOW_SKEW_20261118.md)。

权重加载使用深度 3 的请求/响应队列，在不覆盖在途权重 bank 的前提下流水读取；MAC 数据寄存器按 issue 波前使能。寄存器使能本身不代表 ASIC 已插入时钟门控单元，也不构成功耗下降的实测证据。

## 跨帧和跨段复用

- 两段式推理把浅层镜像 A 保留在顶端。末条 Exit 的分数差达到阈值时即可返回。否则主机把深层镜像 B 装到 A 下方，深层通过零字节输入事务复用特征，完成后恢复浅层并重新校验。两段各自上限 8 KiB。特征与深层校验工作区须互不重叠且都位于 `[0,16384-A-B)`。
- 稀疏输入只写变化的 32 位字。环形输入将逻辑输入读地址按窗口长度回绕，可逐列更新。两者都要求上次输入的保留部分未被后续算子覆盖。普通张量生命周期分配可能复用输入地址，启用前需检查布局。
- 模型 Rice 解码默认使用双字缓冲，`NPU_RICE_SHIFT_REF` 保留移位参考实现。模型传输、输入传输和两段式装载分别探测能力，见[寄存器表](CPU_LESS_CONTROL.md)。

## 平台和验证边界

双 SRAM ASIC 默认没有独立模型库。综合选项 `--act-decode` 可启用 `NPU_ENABLE_ACT_DECODE` 输入流解码（`ENABLE_PACK=0`），省去输出打包缓存。`CHIPDESIGN_FPGA_MEM` 配置另有 32 KiB、16 槽的 FPGA 模型库和完整编解码器。该容量仅适用于 FPGA 配置。


ASIC 用 `NPU_USE_RA1SHD_MODEL`、`NPU_USE_RA1SHD_ACTIVATION` 实例化两颗
`RA1SHD_2048x32M8`。公开行为存储用于仿真/FPGA 推断，不能当作硬宏面积证据。
ASIC 和生产 FPGA 构建默认关闭波形及逐算子 trace；普通仿真默认开启。
FPGA 脚本可用 `CHIPDESIGN_TRACE=1` 请求调试配置，须重新验证时序和资源。
24 项全局性能计数器保留，主机按能力寄存器判断 trace 是否可用。

ABI 4 历史 ASIC 选择 `diagonal_facing_h25`：1920 µm die，两颗宏相对角放置，TT corner 签核。
ABI 4 历史 FPGA 为 50 MHz、4×8、trace-off，setup WNS 0.000 ns，不能宣称充足裕量。
112 帧 / 224 次实板验证与 67,245 次软件完整测试集评分属于不同验证层。
物理按键、断电恢复、电气波形、多角 STA、IR/EM 等缺项见 baseline 记录。

2026-11-10 合入的模型旁路、权重流水和波前使能改变了生产 RTL。[分支整合验证记录](validation/branch_integration_20261110/README.md)记录功能验收范围；2026-11-09 的 +0.533 ns 与板测证据只适用于冻结提交 `81876b3`，新 RTL 仍需重新实现与上板验收。
