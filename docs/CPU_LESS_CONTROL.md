# 无 CPU 主机控制与模型协议（ABI 6.1 及扩展）

当前版本提供七种计算算子和 Exit。基础 ABI 版本号仍为 `0x00050000`，扩展须逐项探测。本协议不兼容旧固定 TinyCNN JTAG/MMIO ABI，也不兼容 ABI 3.0 模型包
（参数字、clamp 编码和描述符 flags 都已改变，须用当前 `npu_program.py` 重新编译）。
数据包仍由专用 JTAG TAP 传输；主机无需 RISC-V Debug Module。

## 传输与生命周期

IR=0x12，72-bit LSB-first 请求 `{opcode[7:0], address[31:0], data[31:0]}`。
响应 `{valid,busy,overrun,error[4:0],address[31:0],data[31:0]}`，opcode=0 轮询。
只有一条在途请求；忙时不得覆盖 mailbox。START/COMMIT 发生主机超时后不能自动重发，
应检查状态，因为原操作可能已经执行。TCK 可在推理过程中停止，系统时钟继续工作。

OpenOCD 主机扫描使用三个 LSB-first 字段，并显式指定十六进制前缀：
`drscan npu.tap 32 0x<data> 32 0x<address> 8 0x<opcode> -endstate IDLE`。
返回的三个字段按 data、address、status 顺序重新组成 72-bit 响应。不能将
`{packet:018x}` 生成的无前缀字符串直接当作 OpenOCD 十六进制参数：本机
OpenOCD 的数值解析器默认按十进制解释，可能把 READ 的 opcode 变成 0，
或拒绝含 a-f 的参数。2026-10-24 的 FPGA 实测据此修正了主机工具。

### 突发传输（ABI 4 新增）

IR=0x13（突发写）和 IR=0x14（突发读）的 DR 为 32 bit。地址接续最近一次 IR=0x12 请求的地址
（+4），之后每次扫描再 +4。0x13 在 Update-DR 写入移入的字（opcode 2 语义）；0x14 在 Update-DR
发起读（opcode 1 语义），每次 Capture-DR 返回**上一次**读的数据，最后一个字通过切回 IR=0x12
的 Capture 取得。相邻两次突发读之间须在 Run-Test/Idle 停留至少 4 个 TCK，使读数据跨过 TCK 侧
同步器。突发扫描遇到 mailbox 忙、或突发请求的应答带错误码时，置位粘滞的 overrun 位，由下一次
IR=0x12 Capture 报告。主机 `write_block`/`read_block` 用突发传送模型、输入和输出，每 64 次扫描
合并为一次 OpenOCD Tcl RPC，并在每段突发后检查 overrun。

MPSSE 快速路径还支持 IR=0x15 连续写和 IR=0x16 连续读。实现见 [JTAG 传输层](../hardware/soc/rtl/control/npu_jtag_transport.sv)和[主机驱动](../software/host/nocpu_jtag.py)。

| opcode | 命令 | 作用 |
|---|---|---|
| 1 | READ | 读寄存器或空闲激活存储 |
| 2 | WRITE | 写配置、顺序模型数据或顺序输入数据 |
| 3 | MODEL_BEGIN | 立即使旧模型/输入失效，开始新事务 |
| 4 | MODEL_COMMIT | 检查完整性并预验证整个程序，成功后 model_valid |
| 5 | INPUT_BEGIN | 开始输入事务 |
| 6 | INPUT_COMMIT | 确认输入完整，并等待写缓冲刷新到激活 SRAM |
| 7 | START | 消费输入有效性，启动一次完整程序，返回 job ID |
| 8 | ACK | 空闲时释放完成结果所有权 |
| 9 | RESET | 中止、清有效性/故障，恢复默认 watchdog，RAM 不清零 |
| 10 | CLEAR_ERROR | 清诊断码；不解除需 RESET 恢复的 fault |

除 READ/WRITE 外 address/data 必须为 0；READ/WRITE 地址必须 4-byte 对齐。
结果未 ACK 时禁止新模型/输入写入及新任务；模型提交后可跨多次推理复用。
模型校验可能在失败之前写入来源记录区。主机在 MODEL_BEGIN 前先完成本地检查，避免无谓使旧模型失效。

## 寄存器与窗口（byte address）

| 地址 | 含义 |
|---|---|
| 0x00 | ABI=0x00050000（5.0） |
| 0x04 | bit0 busy、1 model_valid、2 input_valid、3 done、4 model_loading、5 input_loading、6 fault |
| 0x08 | 最近错误码 |
| 0x0c | 支持算子位图=0xff（opcode 1..8） |
| 0x10 | 模型总 byte 数（4-byte 对齐） |
| 0x14 | 物理描述符数量（1..128） |
| 0x18 / 0x1c | 输入基址 / byte 长度 |
| 0x20 / 0x24 | 输出基址 / byte 长度 |
| 0x28 | watchdog 周期数，默认 10000000，不得为零 |
| 0x2c / 0x30 | 提交 / 完成 job ID |
| 0x34 | 故障物理 op index |
| 0x38 / 0x3c | 执行周期 / MAC 向量发射次数 |
| 0x40 / 0x44 / 0x48 | 激活逻辑写握手 / 模型读事务 / 激活读事务 |
| 0x4c | 控制器任务经过周期 |
| 0x50 / 0x54 | 激活 / 模型 byte 容量，当前分别为16384（物理总量）、8192；可用激活容量为 16384-model_footprint |
| 0x58 | 高16位阵列行数、低16位列数 |
| 0x5c / 0x60 | MAX_K / MAX_OPS |
| 0x64 | 输入 dtype：0=INT4、1=INT32，模型装载时必须配置 |
| 0x68 | 性能计数器版本与数量 `0x00010018`（v1，24 项） |
| 0x6c | 数值格式=0x0f200404：高到低四 byte 为 Q15 接口小数位数15（硬件保留 8 位有效位，见参数字）、raw位宽32、权重位宽4、激活位宽4 |
| 0x70 | EXIT_STATUS，`{taken[31], reserved[30:24], exit_id[23:16], exit_pc[15:8], top1_idx[7:0]}` |
| 0x74 | EXIT_MARGIN，命中时锁存的有符号 32 位最高分与次高分之差 |
| 0x78 | SCRATCH_BASE：MODEL_COMMIT 来源记录区起点（byte，4 对齐），记录区为 `[base, base+4*(op_count+1))`；与其他模型配置一起写，MODEL_BEGIN 复位为 0 |
| 0x7c | HOST_SPAN：`{enable[31], bytes[30:16], offset[15:0]}`，INPUT 事务只写输入区 `[input_base+offset, +bytes)`；空闲且不在输入事务时可写，MODEL_BEGIN 复位为 0 |
| 0x80 | 扩展特性位：bit0=驻留激活（SCRATCH_BASE、HOST_SPAN），bit1=Rice 模型装载，bit2=稀疏增量输入，bit3=环形输入。当前值 `0x0f`，按位探测 |
| 0x84 | RICE_STATUS：`{error[31], finished[30], active[29], 13'd0, stream_bytes[15:0]}`，MODEL_BEGIN/RESET 清零 |
| 0x88 | 两段式装载，读签名 `0x53540101`，写 `{restore[31], top_bytes[30:0]}` |
| 0x8c | INPUT_RING，逻辑输入起点相对物理输入首地址的字节偏移 |
| 0x10000 + offset | 模型写窗口 |
| 0x20000 + offset | 激活读/输入写窗口 |
| 0x30000 + 4·i | Rice 编码模型流写窗口（特性位 bit1），i 从 0 顺序递增，与 0x10000 窗口在一次装载中互斥 |
| 0x38000 + 4·i | 增量输入写窗口，i 从 0 顺序递增 |
| 0x3f000 | 命令定序器签名 `0x53455101` |
| 0x3f034 | 可选激活编解码器，输入解码 `0x41430100`，输入解码和输出打包 `0x41430101` |

普通装载在 MODEL_BEGIN 后先写完 0x10..0x24 六个配置及 0x64 输入 dtype，再从模型 offset=0 顺序写完整模型。
开始模型数据传输后配置不可再改；MODEL_COMMIT 会等待全部描述符/参数检查结束才应答。
MODEL_COMMIT 预验证时把来源记录写入激活区字节 `[SCRATCH_BASE, SCRATCH_BASE+4*(op_count+1))`（每条一个 32-bit word），会覆盖该范围的旧内容；应答前等待这些写入落地。输入只能在提交成功后写入，START 不再重复来源检查（错误码 21 只在 MODEL_COMMIT 出现）。
INPUT_BEGIN 后从输入基址顺序写入，最后一个 word 不足 4 B 的部分按长度屏蔽。
WRITE 成功代表存储已按握手接收数据；INPUT_COMMIT 等待部分word和在途写入全部提交。
硬件每层结束及最终完成前也会等待激活存储排空，done/ACK不会早于结果写入完成。
RESET/超时取消缓存和队列，不清 SRAM 内容，之后必须重新完成模型和输入事务。
读输出按 32-bit 小端读取，主机截取准确 output_bytes；不足一 word 的高位不是有效输出。
INT4 按 NHWC 元素顺序打包：第一个元素在 byte 的低 nibble，第二个在高 nibble，按4-bit两补码解释。
奇数元素张量最后一个 byte 的高 nibble 必须为0，硬件输出会写0；主机工具拒绝非规范输入填充。
INT4 张量长度为 `ceil(H*W*C/2)` byte；INT32 为 `H*W*C*4` byte，禁止按每行或每通道另行补齐。
描述符、CSR 和主机窗口仍使用 byte 地址；计算核与激活存储之间使用 nibble 地址和8位 nibble 写掩码。

全局性能计数器的布局与事件定义不变；trace 改动见下文。激活写事件按
`w_valid && w_ready` 接受握手统计，背压期间保持valid不会重复计数。
`0x40`及性能bank的写次数是计算核逻辑写事务数；多个半字节写合并为一次物理SRAM写后，
该逻辑计数不会随之减少，不能把它直接当作物理SRAM写命令数。

波形trace是可选调试配置。`0x180`扩展版本始终存在；`0x200`起的逐算子摘要表也是可选配置，
`0x1a8`为128表示存在，为0表示本硬件未综合（ASIC默认），此时摘要窗口读返回地址错误2，
`trace(include_samples=False)`明确报未启用；24个全局性能计数器不受影响。
`0x184`为实际波形深度：1024表示启用，0表示本硬件未启用波形RAM。
深度0时采样count、first/last timestamp和captured control/offset为0；
flags只保留任务完成位bit2，started/full/truncated均为0，波形数据窗口读返回地址错误2。
`Npu.trace(include_samples=False)`仍可读取算子摘要；波形导出会明确报未启用，而非生成空波形。
ASIC 与生产 FPGA 默认关闭波形 RAM，普通仿真默认开启，构建时可显式覆盖。

ABI 5 的 trace 扩展版本为 `0x00040080`：摘要窗口为 `0x200..0x11ff`，
波形窗口迁至 `0x2000..0x5fff`，sample[127:120] 为完整 PC，原 opcode/quantized 位移除；
算子类型与量化标志从摘要 descriptor 解码。配置 CSR 的 PC 位为 [11:4]，范围 0..127。

## 驻留激活扩展（特性位 0x80 bit0）

激活 SRAM 在 MODEL_BEGIN、MODEL_COMMIT、RESET 和推理之间都不清零。本扩展让一个程序直接使用前一个程序留在 SRAM 里的张量，
不经主机回传。ABI 版本寄存器 0x00 仍为 0x00050000；两个新 CSR 为 0 时，所有行为与 ABI 5.0 完全相同。

- **校验输入区**：`input_base/input_bytes`（0x18/0x1c）仍是来源校验的种子区间，可同时覆盖主机输入和多个驻留张量。
  种子区间内的 4-bit 数据（或全部 INT32）都视为已初始化来源。
- **来源记录区**：MODEL_COMMIT 把记录写到 `SCRATCH_BASE` 起的 `4*(op_count+1)` byte。要求 4 对齐且不超过
  `16384-model_footprint`，否则后续模型数据写入报错 6、MODEL_COMMIT 报错 7。记录区不得覆盖任何还要用的驻留数据，
  编译器自动选择（会避开输入、驻留张量和 reserved 区间）。
- **主机写入范围**：HOST_SPAN 使能时，INPUT_BEGIN 检查 `offset` 4 对齐且 `offset+bytes<=input_bytes`（否则错误 8），
  随后只接受该子区间的顺序写入，INPUT_COMMIT 按 `bytes` 判断完整性。`bytes=0` 时 INPUT_BEGIN/INPUT_COMMIT 只表示
  "输入已驻留"。一次 START 前可以做多次 INPUT 事务，每次换一个 HOST_SPAN。
- **主机读出**：任务完成后、ACK 前，可以从 `0x20000+offset` 读取任意激活区域（例如需要回传的中间张量）。
- **模型区**：普通单模型镜像占 `[16384-model_bytes,16384)`，驻留张量必须放在所有后续程序的模型区以下。

主机：`Npu.features()`、`Npu.run_resident(writes, reads)`、`Npu.read_activation()`（`software/host/nocpu_jtag.py`）。
编译器：`compile_model(..., placement=, persist=, reserved=, scratch_base=)` 与模型 JSON 的 `resident` 字段
（`software/host/npu_program.py`）；ResNet 第 2 阶段驻留调度与按字节模拟 SRAM 的 mock 在 `software/compiler/resident.py`。
验证：`hardware/npu/scripts/test_resident_activations.py`（RTL 原生/JTAG 链式驻留与 CSR 规则），
`software/host/run_resident_resnet.py`（ResNet-20 逐位对比 golden，`--rtl` 在 RTL 上回放第 2 阶段驻留链）。
前者加 `--matrix` 会用同一套四程序镜像比较 Rice 和激活驻留各自开关的四组 RTL，输出 `matrix.json`。
关闭驻留的对照组在程序间回读并重写中间张量，统计按 32 位传输字对齐。
后者可用 `--plan`、`--samples`、`--golden` 指定已有产物并加 `--rice-matrix` 运行四组全帧 SRAM 模拟；
同时指定 `--rtl` 时额外回放第一帧的两组（原始装载、Rice 自动选择）第 2 阶段驻留 RTL。

## Rice 编码模型装载（特性位 0x80 bit1）

MODEL_BEGIN 和配置之后，主机可以把整个模型镜像的 Rice 码流顺序写入 `0x30000+4·i`，代替写 `0x10000` 的原始镜像。
片上解码器（`npu_rice_decoder`，在 `npu_command_controller.sv` 内）每拍还原一个 nibble，按顺序写入模型区。
码流格式见 `software/host/rice_codec.py`：每段 20-bit 段头 `mode[3:0] | (count-1)[15:0]`，
mode 0 为原样 4 bit，mode 1..4 为 k=0..3 的 zigzag Rice 码。

- 第一个码流字写入后配置冻结（错误 5）；之后写 `0x10000`、地址不连续、解码完成后再写，均返回错误 6。
  先写过 `0x10000` 的装载不能再改用码流窗口（错误 6）。
- 非法 mode、段长超出镜像、Rice 商超范围、末字填充位非 0 都会置 RICE_STATUS.error；之后的码流字返回错误 6。
- MODEL_COMMIT 先等解码器把已缓冲的位全部写完；镜像不完整或解码器报错时返回错误 7，且不会启动验证。
- 权重读取路径和 SRAM 占用不变，执行周期不变。PCIe 邮箱的 BULK_WRITE 也接受 `[0x30000, 0x34000)`。

主机：`Npu.load_model(package, rice='auto'|True|False)`。`auto` 在传输后端和硬件均支持且码流更短时使用，
显式 `True` 在不支持时于 MODEL_BEGIN 前报错。OpenOCD 批处理可选择压缩窗口。
主机按镜像内容和描述符数量缓存最多 128 个码流。装载成功后返回镜像字节数、发送载荷字节数、是否走压缩窗口及码流准备时间。
`TiledRuntime` 的 `model_image_bytes` 为原始镜像字节，`jtag_model_bytes` 按实际选用的窗口计模型载荷，
`rice_model_loads` 和 `rice_encode_ms` 分别记录压缩装载次数和编码或缓存查询的耗时。载荷统计不含协议帧开销。
验证：`hardware/npu/scripts/test_rice_codec.py`（软件往返、原生/JTAG/PCIe-XDMA 压缩装载 + 推理、错误规则）。
设计与后续训练侧计划见 [权重流压缩规划](RICE_WEIGHT_COMPRESSION_PLAN.md)。

## 两段式装载（0x88）

先用普通流程装载并成功校验浅层。A 和 B 分别表示浅层、深层解压后镜像的字节数，均为 4 的倍数且各不超过 8192。浅层末条 Exit 命中时直接读回并 ACK。未命中时，主机读回浅层状态和分数、ACK 后执行以下事务。

1. 发 MODEL_BEGIN，写深层全部配置，再写 `0x88 = A`。这一步冻结配置。按顺序传入深层 Rice 流，发 MODEL_COMMIT。深层占 `[16384-A-B,16384-A)`，顶端 A 字节保持不变。
2. 深层输入与浅层保留特征使用同一地址。写 `HOST_SPAN=0x80000000`，依次发 INPUT_BEGIN、INPUT_COMMIT、START。读回结果并 ACK。
3. 发 MODEL_BEGIN，写浅层原配置，写 `0x88 = 0x80000000 | A` 后直接发 MODEL_COMMIT。无需发送镜像数据，仍要等重新校验成功。

顶端长度来自上一个已校验模型。复位、超时或装载中止后重新开始时应重装浅层。深层执行时 `model_footprint=A+B`，激活与校验工作区共用其下方的空间。深层权重和参数只能引用当前 B 字节镜像。详见[布局和验证](TWO_STAGE_EXIT.md)。

## 稀疏与环形输入（0x80 bit2、bit3）

- 增量事务在 INPUT_BEGIN 和 INPUT_COMMIT 之间连续写 `0x38000 + 4*i`。每段用 `(skip_words << 16) | run_words` 开头，紧跟 run_words 个数据字。游标从输入首字开始，跳过 skip_words 后顺序写入，保留未写部分。无变化可只写一个零头字。尾字按实际输入长度屏蔽，禁止混用普通输入写入、越界或提交未完成的段。
- 环形偏移在输入事务开始前写入 `0x8c`，要求 4 字节对齐且小于输入长度。运行中只有落在输入范围内的计算核读地址按该偏移循环平移。写地址、校验和主机读回仍使用物理布局。MODEL_BEGIN 和 RESET 清零偏移。
- 两种方式均依赖 SRAM 中保留的输入。先写完整帧，确保后续算子不会复用需保留的区域。复位、模型切换或事务失败后重新同步完整帧。见[主机示例](../software/host/README.md)。

## 64-byte 物理执行描述符

当前镜像的起点为 `16384-model_footprint`，长度为 `model_bytes`，普通单模型满足 `model_footprint=model_bytes`。硬件模型端口自动重定位。
激活合法范围为 `[0,16384-model_footprint)`，校验器禁止源/目标覆盖模型。
模型区从 offset=0 开始连续存放描述符，每条 16 个 little-endian uint32。
描述符后放权重和参数，二者都引用模型区 byte offset；不能引用描述符区。

| word | 内容 |
|---|---|
| 0 | bits7:0 opcode：Conv=1、FC=2、MaxPool=3、ReLU=4、Requant=5、AvgPool=6、Add=7、Exit=8。flags 见下 |
| 1 / 2 | 激活源 / 目标 byte offset，4-byte 对齐 |
| 3 | bits7:0 输入 H、bits23:16 输入 W（1..255），其余位0 |
| 4 | 低16位输入 C（FC 为展平长度）、高16位输出 C |
| 5 | 四个 byte：KH、KW、SH、SW。Conv/FC：核 1..7、步长 1/2；独立 Max/AvgPool：窗口与步长（全0 = 2×2/2）；其余填0 |
| 6 | 四个 byte：pad top、left、bottom、right（每个 < 对应核尺寸）；非 MAC 填0 |
| 7 / 8 | Conv/FC 的权重 / 参数 byte offset，Requant 使用参数 offset，Exit 的编码见下。未使用时填 0 |
| 9 | bits4:0 clamp min、bits9:5 clamp max（5-bit 有符号；INT4 输出 -8..7，u4 输出 0..15）；无 Requant 时填0 |
| 10 | 低16位最终输出 H、高16位最终输出 W（融合/独立池化后的尺寸，硬件按 floor 校验） |
| 11 | Add：第二操作数 byte offset（4-byte 对齐）；其余算子为0 |
| 12 | Add：bits7:0 第一操作数权重 wa、bits15:8 第二操作数权重 wb（有符号 8 位）；其余为0 |
| 13..14 | Conv/FC：K 组错峰调度（见下）；其余算子必须为0 |
| 15 | 格式标识 `0x49340f80 \| COLS`，8 列为 `0x49340f88` |

保留字段在取指时检查（错误码 18），不进入执行寄存器。

K 组错峰调度（word13/14，仅 Conv/FC）：word14 bit31 使能，bit30:28 必须为0；word13 依次存 e(0..7)，
word14 bits27:0 存 e(8..14)，每项 4 bit。G 个 K 组时，第 t 轮第 g 个 K 组阶段发射位置窗口
`[16(t-1)+e(g), 16t+e(g))`（裁剪到 `[0, 输出位置数)`），e(G-1)=16 隐含；psum 按绝对位置模 16 索引。
每个位置恰好遇到每个 K 组一次，完成（结果槽占用）均匀分布在各阶段，而不是集中在最后一个 K 组。
使能时要求：TILE=16、2≤G≤16、未融合 MaxPool、e(0)≥1 且 e(0..G-2) 严格递增、其余表项为0；
否则形状校验失败（错误码 19）。非 MAC 算子 word13/14 非0、或 word14 保留位非0 为取指错误（18）。
编译器 `compile_model(schedule=...)`：`off` 全部对齐 tile；`on` 合法处全部错峰；
默认 `auto` 仅在输出位置数 > 16 时错峰，e(g)=floor(16(g+1)/G)。旧模型包（word13/14 为0）行为与周期不变。

word0 flags：bit8 融合 Requant、bit9 融合 ReLU、bit10 融合 MaxPool（Conv/FC，默认 2×2/2）、
bit11 源为 INT32、bit12 目标为 INT32、bit13 深度可分离（Conv，groups=C，C 须为 COLS 的倍数）、
bit14 融合池化为 1×2/(1,2)（须同时置 bit10）、bit15 源为 u4、bit16 Add 第二操作数为 u4、
bit17 目标为 u4。bits19:18 为 Exit 模式，bits21:20 为 Conv/FC 权重类型。未使用的位填 0。

Exit 输入为 1×1×C，输出形状和类型相同。模式 0 比较最高分与次高分之差（至少两类），模式 1 比较最高分，模式 2 无条件跳转。word7 为有符号 32 位阈值，比较采用大于等于。word8 的 bits7:0 为目标物理 PC，bits15:8 为 exit_id。必须满足 `pc < target_pc <= op_count`。目标在程序内时源和目标地址必须相同。目标等于 op_count 时命中即完成，地址不同时先复制分类分数。未命中则顺序执行。校验或运行开始时清空退出寄存器，只有命中才更新。主机若需未命中帧的分差，应从分数复算。

- Requant/ReLU 融合可用于 Conv/FC、MaxPool、AvgPool、Add 头；独立 ReLU/Requant 不能再带融合位。
- AvgPool 输出窗口内的 INT32 和（1/N 并入后续 Requant）；输入须为 INT4/u4。
- Add 输出 `wa*a + wb*b`（INT32），两路输入须为同形状的 INT4/u4；可原地写回任一操作数（同尺寸），
  ReLU 和 Exit 也可原地执行，其余源/目标重叠一律拒绝。
- Conv/FC 输入须为 INT4 或 u4；u4 不能与 INT32 同时声明。
- 硬件执行顺序固定：MAC → +bias → [融合池化] → Requant → [ReLU/clamp] → 写回。

## 权重和参数打包

默认阵列为 8×8，COLS=8。word0 bits21:20 的 0..3 依次表示 i4、t2、i2、s2。W2 每字节从低位起打包四个值，普通 Conv/FC 每个 K 行保留 8 个 lane（2 B），末 tile 不缩窄。t2 的 -1、0、1 编为 2、0、1。i2 为二位补码。s2 的 -2、-1、1、2 编为 0、1、2、3，编译器用 +1 填充无效位置。

i4 权重按 `[输出通道 tile][K 行][lane]` 存放，lane 为连续 nibble，低 nibble 优先。
K 按每八行补齐，未用输出 lane 和 K 行必须填0，权重区起始 offset 4-byte 对齐。
COLS=8 时每个 K 行为4 B；最后一个 tile 的真实输出通道数≤4时每行为2 B，高4个 lane 补0。
模型端口支持2-byte对齐的半字读取并返回到低16位，不增加第二个物理端口。
8列满 tile 的起址为 `weight_base + tile_index*groups*32`，末尾窄 tile 总长为 `groups*16` B。
ABI 2/3/4 的模型包须重新编译；主机按寄存器0拒绝版本不符，硬件还逐描述符检查 word15。
一般 Conv 的 K 顺序为 KH→KW→IC，FC 为连续输入特征。
行填充布局：IC=1、KW≤8、KH>1 时，每个 kernel 行补到一个八行组 `[kx0..kx(KW-1),0..]`，
共 KH 组，每组一次连续读激活；由 kernel/IC 字段推导，不需要额外标志。
深度卷积每个输出 tile 每个 tap 存一行（COLS 个 lane 的该 tap 权重）。i4 的 tile 长 `taps*COLS/2` B，W2 的 tile 长 `taps*COLS/4` B。阵列装载时展开成块对角。

每个输出通道参数为一个 little-endian uint32：`bias[17:0] | (q8 << 18) | ((shift & 63) << 26)`。
bias 为 18 位有符号数（INT4 累加不超过 ±2^17）；q8 为 0..255 的 Q8 乘数；shift=-31..31，编码 -32 非法。
模型 JSON 仍写 Q15 乘数（0..32767），编译器与参考模型用同一规则取 8 位：`q8=(m+64)>>7`，
若进位到 256 则改为 128 并 shift+1（shift 已为 31 时饱和为 255）。Conv/FC 无量化时乘数与 shift 填0；
非 MAC 头（Requant、带融合 Requant 的 Pool/Add）bias 填0。逐张量参数在主机展开为逐通道记录。

量化只舍入一次：INT32 饱和左移 `max(shift,0)`，然后 `floor((x*q8 + 2^(s-1)) / 2^s)`，
其中 `s = 8 + max(-shift,0)`（半整数向上），最后夹到 clamp。ABI 3 先取 Q15 乘积的整数再右移，
两次舍入会把靠近 INT4 判决边界的值推偏一档。

## 错误码

1 opcode、2 地址、3 对齐、4 busy、5 生命周期、6 传输顺序、7 不完整、8 参数、
9 结果未 ACK、10 timeout；17 模型头、18 描述符字段、19 形状、20 范围/别名、
21 源数据未被已知区域覆盖、22 量化参数。
硬件检查物理区域和 dtype；主机负责编译后的逻辑图语义及内存生命周期。
运行中失败/超时不发布成功结果，RESET 后重装模型恢复。

## 工具使用

```powershell
python software/host/make_demo.py --output build/npu_demo
python software/host/npu_program.py build/npu_demo/model.json --output build/program
python software/host/npu_program.py build/npu_demo/model.json --no-fuse --output build/program_plain
```

JSON 模型输入为 `input: {name, shape:[H,W,C], dtype:"i4"或"i32"}（dtype 默认 i4）`，节点使用 `op,input,output`。
Conv/FC 权重为 `[OC,KH,KW,IC]` / `[OC,K]` 的嵌套数组或同顺序扁平数组；
Conv 另有 channels、kernel、stride（整数或 [SH,SW]）、pads，FC 有 channels；Requant 有 multiplier、shift、可选 clamp。
ReLU/MaxPool 按形状连接，不再需要固定层号。`make_demo.py` 生成完整示例。

已有 INT8 训练 NPZ 可由同一入口显式执行 `/16` PTQ 导入（需要 NumPy），权重/激活量化、bias与Q15系数按单位换算，
metadata 写入 `int4_conversion.accuracy_validated=false`。保留 labels，input_scale乘16；旧 FC common-scale 参数不再适用并删除。
硬件输出仍可为原始 INT32 logits。转换不保证模型精度，部署前须校准、评估，必要时进行 INT4 QAT。

```powershell
# 先按适配器配置启动 OpenOCD，加载 software/host/nocpu_openocd.cfg
python software/host/nocpu_jtag.py status
python software/host/nocpu_jtag.py infer --package build/program --input build/npu_demo/input.bin --output build/result.bin
```

`Npu.load_model(Package)` 先查询容量和阵列宽度；`Npu.infer(bytes)` 返回准确长度的输出 bytes。
`Npu.infer_values(values)` 按 manifest 检查逻辑元素数，自动打包输入并解码输出；也可直接使用 `pack_i4/unpack_i4`。
输出 dtype/shape 在 manifest 中，INT32 按小端有符号解码。预处理和分类由主机负责。
编译器固定按两颗 8 KiB SRAM 编译：`--act-bytes` 只接受默认值 8192（第一颗 SRAM 字节数），其他值直接报错；
普通单模型可用激活容量为 `16384-model_bytes` B，超出时编译失败，不会自动换用较小配置。
模型包仍由描述符/权重/参数组成；JTAG 命令格式保留（突发 IR 自 ABI 4 起提供），使用 Exit、W2 或两段式装载前应确认目标 RTL 支持相应扩展。
