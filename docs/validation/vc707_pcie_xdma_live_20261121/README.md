# VC707 PCIe/XDMA Live Benchmark Archive & Comparison with GitHub EGo1 JTAG

## 1. 测试平台与版本溯源

- **硬件平台**：Xilinx VC707 (`XC7VX485T-2FFG1761`)，NPU 系统时钟 **`50 MHz`**（`CHIPDESIGN_FPGA_MEM` 同步 BRAM），PCIe Gen2 ×8 (`0000:01:00.0`, `10ee:7028`)，驱动 `xdma`（用户 BAR `/dev/xdma0_user` + DMA 通道 `/dev/xdma0_h2c_0`, `/dev/xdma0_c2h_0`）。
- **服务器单一工作目录**：`agent` (`bn-ws`): `/data0/workspace_zgy/Chipdesign`
- **Bitstream**：`chipdesign_vc707.bit`（SHA-256: `79ce8674a9acd6635cbafba2078554ad0d2cffa19bfffc06369a58e4dfbd5e2b`，修复 copy port B 顶层互连，Setup/Hold 时序全部满足），JTAG 烧录核验 `DONE=1 CRC_ERROR=0`（见 [program.log](program.log)），热重启后 PCIe/XDMA 正常枚举。
- **GitHub 对比基线**：`origin/main` commit `07f7eaa`（PR #33，`docs/validation/fpga_final_live_20261121/`），测试平台为 Digilent EGo1 (`XC7A35T`, **`57.143 MHz`**)，通过 **FT232H USB-to-JTAG MPSSE 接口**（`10 MHz TCK`）运行，并包含 PR #29 编译器/运行时协同优化（`OP_ADD=7` 硬件残差切分、`host_post_ops=0`）。

---

## 2. VC707 实板测试结果

### 2.1 ECG 冒烟测试（XDMA Bulk 模式）
见 [ecg-dma.log](ecg-dma.log)：
- **Frame 1**：**PASS**，20 字节与 golden 逐字节一致，耗时 **`2.152 ms`**
- **Frame 2**：**PASS**，20 字节与 golden 逐字节一致，耗时 **`1.894 ms`**

### 2.2 ResNet-20（CIFAR-10 INT4，10 帧）同镜像对比：Mailbox vs XDMA Bulk
见 [comparison.json](comparison.json)、[mailbox.json](mailbox.json)、[xdma.json](xdma.json)：
- **正确性**：两种传输模式下全部 **10/10 帧** `bit_exact=True`（与 `golden_frames.json` 及彼此逐整数完全一致，分类正确 7/10）。
- **加速效果**：XDMA Bulk 模式相比 Mailbox 逐字模式实现 **3.76× 端到端加速**（中位数延迟降低 **73.4%**）。

| 指标 | VC707 Mailbox 逐字模式 | VC707 XDMA Bulk 模式 | 变化 |
| --- | ---: | ---: | ---: |
| 端到端中位数延迟 | `925.94 ms` | **`246.33 ms`** | **3.76× 加速（-73.4%）** |
| 延迟范围（Min ~ Max） | `908.58 ~ 946.07 ms` | `230.87 ~ 281.41 ms` | — |
| NPU 硬件周期（`@50 MHz`） | `887,710` (`17.75 ms`) | `887,710` (`17.75 ms`) | 一致 |
| Host 侧处理中位数 | `4.57 ms` | `4.77 ms` | 一致 |
| 传输与协议开销（`wall - host - npu`） | `903.48 ms` | `223.49 ms` | 降低 75.3% |
| Model Loads / Tile Infers | `33` / `39` | `33` / `39` | 一致 |
| 有效载荷（Model / In / Out） | `141,160 / 160,544 / 100,392 B` | `141,160 / 160,544 / 100,392 B` | 一致 |
| Mailbox 操作总次数 | `101,448` 次 | `1,035` 次 | 减少 99.0% |
| WRITE / READ（次数 / 中位数耗时） | `75,657` (`494.02 ms`) / `25,569` (`172.38 ms`) | `231` (`1.66 ms`) / `471` (`5.36 ms`) | — |
| BULK_WRITE / BULK_READ | `0` / `0` | `72` (`12.61 ms`) / `39` (`4.64 ms`) | — |
| XDMA H2C / C2H | — | `72` 次（`301,712 B`, `4.25 ms`） / `39` 次（`100,400 B`, `2.72 ms`） | — |

---

## 3. 与 GitHub 最新更新记录（EGo1 JTAG 接口）对比

GitHub `origin/main`（commit `07f7eaa` / PR #33 & PR #29）归档了 EGo1 (`57.143 MHz`) 通过 **FT232H JTAG MPSSE (`10 MHz TCK`)** 的最新实板数据。以下将本次 VC707 PCIe/XDMA 实测与 GitHub JTAG 记录进行对照：

### 3.1 ECG 单帧对比
| 指标 | GitHub EGo1 JTAG (`@1 MHz` / `@10 MHz` / `@15 MHz TCK`) | VC707 PCIe + XDMA Bulk | 对比 |
| --- | ---: | ---: | --- |
| 平台与时钟 | EGo1 (`57.143 MHz`) | VC707 (`50 MHz`) | — |
| 正确性 | 100% 0-bit exact | 100% 0-bit exact (`20 B`) | 一致 |
| NPU 周期 | `14,571` (`0.255 ms`) | `14,571` (`0.291 ms`) | 周期完全一致 |
| 端到端推理延迟 | Warm: `16.55 / 17.64 / 16.70 ms`<br>Load: `112.65 / 48.01 / 44.59 ms` | **`1.894 ~ 2.152 ms`** | 较 10 MHz JTAG Warm **快 ~9.3×** |

### 3.2 ResNet-20（CIFAR-10 INT4）端到端对比
| 指标 | GitHub EGo1 JTAG (`@10 MHz TCK`, PR #29+#33) | VC707 PCIe Mailbox（逐字） | VC707 PCIe XDMA Bulk（批量） |
| --- | ---: | ---: | ---: |
| 通信接口 | FT232H USB-to-JTAG MPSSE (`10 MHz`) | PCIe Gen2 ×8 AXI-Lite Mailbox | PCIe Gen2 ×8 XDMA Bulk + Mailbox |
| NPU 系统时钟 | `57.143 MHz` | `50 MHz` | `50 MHz` |
| 编译器/分片方案 | PR #29 协同优化版（QAT，`host_post_ops=0`） | 公开版 INT4（`host_post_ops=18`） | 公开版 INT4（`host_post_ops=18`） |
| Program Groups / Tile Calls | `42` / `51` | `33` / `39` | `33` / `39` |
| 每帧有效传输字节 | `533,040 B` | `402,096 B` | `402,096 B`（XDMA 16B 对齐 `402,112 B`） |
| 验证帧数与逐位一致性 | `5/5` 帧 `bit_exact=True`（4/5 分类正确） | `10/10` 帧 `bit_exact=True`（7/10 分类正确） | `10/10` 帧 `bit_exact=True`（7/10 分类正确） |
| NPU 硬件周期 | `983,666` cycles | `887,710` cycles | `887,710` cycles |
| NPU 硬件计算耗时 | `17.21 ms` (`@57.143 MHz`) | `17.75 ms` (`@50 MHz`) | `17.75 ms` (`@50 MHz`) |
| Host 处理中位数 | `4.63 ms` | `4.57 ms` | `4.77 ms` |
| 传输与协议开销 | `4,242.40 ms`（占 99.49%） | `903.48 ms`（占 97.57%） | `223.49 ms`（占 90.73%） |
| **端到端中位数延迟** | **`4,264.02 ms`** | **`925.94 ms`** | **`246.33 ms`** |
| **相对 EGo1 JTAG 加速比** | `1.00×`（基线） | **4.61×**（-78.3%） | **17.31×**（-94.2%） |

### 3.3 核心结论与差异说明
1. **传输瓶颈大幅缓解**：在 GitHub 的 EGo1 JTAG 实测中，USB/JTAG 链路与轮询占用了 **99.49%** 的端到端时间（`4,242.40 ms / 4,264.02 ms`），即使 TCK 提升至 10 MHz，每帧 ResNet-20 仍需约 `4.26 s`。切换到 VC707 PCIe 后，逐字 Mailbox 模式将端到端延迟降至 `925.94 ms`（**4.61×**），进一步启用 XDMA Bulk 批量搬运后降至 **`246.33 ms`**（相对 JTAG 提速 **17.31×**，相对逐字 PCIe 提速 **3.76×**）。
2. **NPU 计算周期口径差异**：两套测试使用的模型包和分片计划不同（GitHub 使用 PR #29 优化后的 42 groups / 51 tiles / 533 KB 计划，VC707 使用 33 groups / 39 tiles / 402 KB 公开版计划），因此硬件周期略有差异（`983,666` vs `887,710`，相差约 9.8%），且因频率不同（`57.143 MHz` vs `50 MHz`），实际 NPU 纯计算时间非常接近（`17.21 ms` vs `17.75 ms`）。按单位有效载荷吞吐折算，VC707 XDMA 实测仍比 10 MHz JTAG 快一个数量级以上（`H2C ~67.8 MiB/s`, `C2H ~35.2 MiB/s` vs JTAG 有效吞吐 `~122.7 KiB/s`）。
3. **后续可结合 PR #29 进一步优化**：GitHub `origin/main` 已合入 PR #29（`software/compiler/` 协同优化与 `host_post_ops=0`）和 PR #30（RTL 写队列复位清理），后续将本地分支与 `origin/main` 合并后，可在 VC707 XDMA 上直接跑同一套 PR #29 编译产物（含 ResNet-20 与 ResNet-18）进行同分片口径对照。

---

## 4. 归档文件清单
- [program.log](program.log)：VC707 JTAG 烧录日志（`DONE=1 CRC_ERROR=0`）
- [ecg-dma.log](ecg-dma.log)：ECG XDMA 冒烟测试输出
- [mailbox.log](mailbox.log) / [mailbox.json](mailbox.json)：ResNet-20 10 帧 PCIe Mailbox 逐字模式详细数据
- [xdma.log](xdma.log) / [xdma.json](xdma.json)：ResNet-20 10 帧 PCIe XDMA Bulk 模式详细数据
- [comparison.json](comparison.json)：同镜像 10 帧对比汇总 JSON
