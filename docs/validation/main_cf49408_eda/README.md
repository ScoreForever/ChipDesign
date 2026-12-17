# main 双 SRAM 全芯片 EDA 报告

**完整物理流程基于 `cf49408`，已核对运行期间更新的 `main` 提交 `36e5026`。** 顶层为 `my_soc_top`。本次保留设计逻辑，改动集中在物理实现流程、测试及取证。

## 结论

**推荐使用 [主配置驱动调整版](fixed/default/postroute.json) 继续做课程展示和物理收敛。** 原始设计与开启输入解压的对照设计均可在两颗 8 KiB SRAM、8×8 阵列、50 MHz 核心和规定的裸片范围内完成布局布线。两组修订版的四个标称角和额外 RC 视图均无负时序余量。下表中的“初版”均指已放宽电源条带组间距、完成全流程的第一版。

| 物理版本 | setup WNS，ns | hold WNS，ns | setup / hold TNS，ns | 转换时间超限网数 | 电容超限网数 | TT 估算功耗，mW |
|---|---:|---:|---:|---:|---:|---:|
| [主配置初版](default/postroute.json) | +0.129 | +0.031 | 0 / 0 | 31 | 1 | 72.025 |
| [主配置调整后](fixed/default/postroute.json) | +0.128 | +0.032 | 0 / 0 | 16 | 1 | 72.058 |
| [解压组初版](decode/postroute.json) | +0.333 | -0.017 | 0 / -0.017 | 126 | 11 | 72.890 |
| [解压组加缓冲后](fixed/decode/postroute.json) | +0.333 | +0.019 | 0 / 0 | 126 | 11 | 72.895 |

表中 WNS 和 TNS 取自填充后并行分析的 3 个 setup 和 5 个 hold 视图。下文另外列出逐角与 RC 敏感性结果。

**仍不能签核流片。** 主要问题是信号转换时间和电容超限、ERC 残项、原始 DRC 报告中的项目接受类别以及严格电阻容差下的 LVS 差异。流片签核还需要对最终填充版图做独立 PEX 与多角复核，并验证电源网格。全流程脚本保留了电气审计的非零退出码。

**完整 GDSII 下载**　[主配置修订版](layout/default-postDummy.gds.gz) · [输入解压修订版](layout/decode-postDummy.gds.gz) · [校验码及展示图](layout/README.md)

[面积与层级明细](AREA.md) · [后仿逐角覆盖率](SDF.md) · [完整复跑步骤](REPRODUCE.md) · [向量设计](replay/README.md)

## 1. 本次实现的硬件

### 版本对应关系

2026 年 12 月 16 日晚启动时，`origin/main` 指向 `cf49408e833609691372d5b9f81697e11c8a0284`。17 日收尾时，远端已更新为 `36e502641ccf08d75252071b06abbe486182175a`。新增提交在 17 份 ASIC 综合输入中只改了 `npu_mac_array.sv`，加入 `NPU_MAP_MAC_TO_DSP` 分支。两组 ASIC 均未定义该宏或 `CHIPDESIGN_FPGA_MEM`。

对两个提交分别运行 Genus，使用各组实际宏定义，导出技术映射前的全芯片展开网表和约束。去掉生成时间，SDC 逐字节一致。新文件多 4 行源码，Genus 自动生成的 56 个加法器实例名中 `add_135_46` 变成 `add_139_46`。仅对这些实例名逐一还原行号后，两组各自的新旧网表均逐字节一致。新版又独立通过两组新功能 RTL 回放和定序器测试。详见[主配置核对](default/main_check.json)、[解压组核对](decode/main_check.json)和[核对脚本](flow/check_head.py)。

因此本报告的物理结果可用于评估当前相同的 ASIC 逻辑。完整映射、布局、布线和 GDS 来自启动时的提交。未对 `36e5026` 从零重复物理流程，不能保证工具重跑会生成相同的布线与数值。

### 实现配置

| 项目 | 主配置 | 额外对照 |
|---|---|---|
| 阵列、数据和时钟 | 8×8，W4A4，时钟门控，核心周期 20 ns | 同主配置 |
| 共享存储 | 2 × RA1SHD 2048×32，16 KiB | 同主配置 |
| TCK | 1,000 ns，1 MHz | 132 ns，约 7.576 MHz |
| 激活压缩 | 输入解码关，输出编码关 | 输入解码开，输出编码关 |
| 向量 | 视频差分、音频环形输入、两段式早退、非法访问 | 同左，加输入解压与原始输出回退 |

两颗 SRAM 组成统一工作区，模型在高地址，激活占用低地址。浅段可以保留，遇到难帧再装入深段。有效激活容量需扣掉驻留镜像和工作区。接口报告沿用 `activation` 和 `model` 两个角色名，物理实例都是共享存储的 `g_bank`。没有实例化 FPGA 专用的整库驻留存储。详见[模型装载与分流](../../TWO_STAGE_EXIT.md)。

额外对照同时改变了 TCK 与解码配置。面积和功耗之差包含综合、时序约束和物理布局的共同影响。对照组只说明所设约束下的实现情况，未测量板级 TCK 上限。旧接口后仿沿用单独的 1 MHz 测试台。

## 2. 从综合到版图

采用课程 180 nm 工艺库和真实 SRAM、IO 模型。Genus 19.17 进行综合，Innovus 21.16 做布局、时钟树、布线、寄生提取和多视图分析，Xcelium 21.09 做引脚回放。PrimeTime、Formality 和 Calibre 用于独立核对。两组的 17 份综合输入均以统一换行与源提交逐文件比对，两组 RTL 回放中的 13 个 SystemVerilog 文件与综合清单一致。

| Genus 指标 | 主配置 | 额外对照 |
|---|---:|---:|
| 标准单元数 / 时序单元数 / 门控单元数 | 58,447 / 13,352 / 313 | 59,190 / 13,478 / 323 |
| 标准单元面积，mm² | 1.306232 | 1.319421 |
| 两颗 SRAM 合计，mm² | 0.802887 | 0.802887 |
| 合计，mm² | 2.109119 | 2.122308 |
| 综合 setup WNS，ns | +4.598 | +3.446 |
| 未解析引用 / 空模块 | 0 / 0 | 0 / 0 |

对照组增加约 0.625% 的映射总面积。解码逻辑可归属 758 个单元，其中 126 个时序单元，面积 13,280.96 µm²。对照组综合最差路径为请求翻转位到首级同步寄存器，不能用这一条跨域路径倒推核心最高频率。

### 布局、供电与拥塞

- 目标裸片边长上限 1,950 µm。实际为 **1,949.36 × 1,949.92 µm**，面积 3.801096 mm²。宽、高分别只剩 0.64 与 0.08 µm。核心面积 2.715243 mm²。原生封环外框为 **1,980 × 1,980 µm**，采用仓库中 Lab 5 的封环外框限制。若 1,950 µm 上限适用于封环外框，这份 GDS 会超出每边 30 µm。
- 原供电条带组间距下，全局布线阶段记录到水平和垂直溢出 6.91% / 6.95% 与 6.75% / 6.72%。详细布线与优化仍有大量标记，该轮停止，未生成可用交付件。
- 保持同一综合网表，采用 `high` 拥塞优化和 0.86 的全局布局密度上限。M4 和 M5 供电条带组间距从 20 / 30 µm 改为 40 / 60 µm，信号布线溢出降至 1.89% / 1.92% 和 2.18% / 2.19%。供电连通和电源 DRC 通过，稀疏网格的压降、电流密度仍待核算。
- 时钟树完成后，主配置 setup / hold WNS 为 +0.006 / +0.047 ns，对照组为 +0.002 / +0.038 ns，四项 TNS 为 0。首次独立天线检查分别有 15、10 处，第一次布线优化后分别有 1、20 处 DRC。最终增量布线和填充后两类检查全部清零。
- 常规连通检查保留 VDDPST 和 VSSPST 两条相邻单元接触供电信息。核心 VDD / VSS、焊盘几何、信号端口、两颗宏的引脚方向和布局合法性均复核。每组初次布局记录两次 `IMPSP-9099`，设计使用可扫描单元，但未定义测试扫描链。DFT 未完成。

### 布线后修改

1. 主配置从填充前检查点提取 31 个超限网络的驱动单元。最初的局部合法化无法容纳放大后的单元，改用全局细化布局后重布线。共 262 个实例的位置、方向或类型发生变化，最大位移约 392.56 µm。重新完成物理检查和全流程复核。超限网数降至 16，最差转换时间余量从 −3.075 改善到 −2.771 ns。仍有一条电容超限。
2. 对照组最短路径位于 `i_array_deskew[3].delayed` 的 `delay_reg[1][1]/Q → delay_reg[2][1]/CN`。原先 FF −40 °C 下 hold 为 −0.010 ns，RC 缩小 20% 时为 −0.017 ns。只在该接收端前插入一个 `BUFFD1BWP7T`，重新合法化、布线和填充后最差 hold 达到 +0.019 ns。此处没有放宽时钟或设置额外假路径。

### 最终布局与功耗

| 版本 | 有效标准单元数 | 标准单元面积，mm² | 标准单元与宏占核心 | CTS 命名单元 | 普通布线总长，m | 内部 / 开关 / 漏电，mW |
|---|---:|---:|---:|---:|---:|---:|
| 主配置初版 | 69,132 | 1.440306 | 82.615% | 864 | 5.4944 | 51.5928 / 20.3942 / 0.0375 |
| 主配置调整后 | 69,132 | 1.440416 | 82.619% | 864 | 5.5061 | 51.5934 / 20.4268 / 0.0375 |
| 解压组初版 | 69,874 | 1.449271 | 82.945% | 879 | 5.6931 | 51.9549 / 20.8974 / 0.0375 |
| 解压组加缓冲后 | 69,875 | 1.449280 | 82.945% | 879 | 5.6946 | 51.9555 / 20.9015 / 0.0375 |

CTS 计数取各级层次中末段实例名以 `CTS_` 开头的全体实例，已包含在各功能组内。功耗是 TT25、输入和时序单元活动参数均设为 0.1 的无向量估算，不代表实测功耗或某个模型的能耗。

## 3. 时序与电气检查

全芯片使用传播时钟和布线寄生。标称角对应 SS 1.62 V / 125 °C、TT 1.80 V / 25 °C、FF 1.98 V / 0 °C、FF 1.98 V / −40 °C。以下各格为 setup / hold WNS，单位 ns，标称角来自逐角报告。多视图最差值另取自 `timeDesign -expandedViews` 的 3 个 setup 和 5 个 hold 视图。单角、并行多视图和 RC 敏感性分别求解，不能将不同报告中的数值混为一个时序视图。

| 版本 | SS125 | TT25 | FF0 | FFM40 |
|---|---:|---:|---:|---:|
| 主配置初版 | +0.245 / +0.385 | +7.668 / +0.151 | +11.204 / +0.048 | +11.700 / +0.035 |
| 主配置调整后 | +0.211 / +0.385 | +7.892 / +0.152 | +11.321 / +0.050 | +11.828 / +0.037 |
| 解压组初版 | +0.345 / +0.257 | +2.909 / +0.074 | +3.182 / +0.001 | +3.214 / -0.010 |
| 解压组加缓冲后 | +0.345 / +0.328 | +2.909 / +0.114 | +3.182 / +0.033 | +3.214 / +0.019 |

RC 敏感性另外核对慢角互连放大 15% 和 20%、快冷角互连缩小 15% 和 20%。该扫描使用项目的比例系数，不能替代代工厂 RC 提取角。修订版每个标称角和敏感性检查 TNS 均为零。对照组初版在 FF −40 °C 标称角和两个快 RC 场景各有一条负余量路径。

| 版本 | SS ×1.00 | SS ×1.15 | SS ×1.20 | FFM40 ×1.00 | FFM40 ×0.85 | FFM40 ×0.80 |
|---|---:|---:|---:|---:|---:|---:|
| 主配置初版 | +0.243 | +0.129 | +0.170 | +0.035 | +0.032 | +0.031 |
| 主配置调整后 | +0.209 | +0.128 | +0.170 | +0.037 | +0.033 | +0.032 |
| 解压组初版 | +0.361 | +0.333 | +0.330 | -0.010 | -0.016 | -0.017 |
| 解压组加缓冲后 | +0.361 | +0.333 | +0.330 | +0.019 | +0.034 | +0.033 |

SS 三列取 setup，FFM40 三列取 hold，单位 ns。

### 独立复核与接口覆盖

| 版本 | PrimeTime TT setup / hold，ns | 等价比较点 | 到 SRAM 的最小 setup / hold，ns | 从 SRAM 的最小 setup / hold，ns | CDC 最小余量，ns |
|---|---:|---:|---:|---:|---:|
| [主配置初版](default/sta_lec.json) | +8.830 / +0.149 | 13,767 | +0.407 / +0.181 | +1.499 / +0.984 | +0.297 |
| [主配置调整后](fixed/default/sta_lec.json) | +8.830 / +0.152 | 13,767 | +0.407 / +0.181 | +1.499 / +0.984 | +0.297 |
| [解压组初版](decode/sta_lec.json) | +2.942 / +0.079 | 13,903 | +0.520 / +0.157 | +1.364 / +1.000 | +0.310 |
| [解压组加缓冲后](fixed/decode/sta_lec.json) | +2.942 / +0.112 | 13,903 | +0.520 / +0.157 | +1.364 / +1.000 | +0.310 |

- Formality 比较综合映射网表与布线后网表，覆盖物理优化带来的逻辑变化。未执行独立的 RTL 到综合网表形式等价证明。
- PrimeTime 用 TT25 和导出的 SPEF 独立核对标准单元与 IO，SRAM 在这一步按黑盒处理。时序完整性报告没有列出无时钟或无约束端点，但提示时钟、复位和 JTAG 输入共五个端口带寄生而未指定外部驱动单元。板级负载和驱动建模仍可完善。
- Innovus 使用 SRAM 时序模型对每颗宏逐角检查输入输出。每份结果含 8 行 SRAM 报告和 452 条 CDC 路径。每角核对 72 条请求、37 条响应，以及请求和应答同步器各自的早晚路径。此项为指定路径时序检查，未做全芯片 CDC 形式验证。
- 电气超限按多视图报告的网络和引脚计数，`report_constraint` 的负余量行数可能更少。修订版最大扇出超限为 0。优先处理最慢网络的负载、接收端分支与跨区长线，再复核 setup、hold、天线和供电。仅凭当前结果无法断言需要重构 RTL。

主配置调整后的最差 setup 路径从 `d_reg[0][1]/Q` 到 SRAM bank 1 的 `WEN[1]`。最差 hold 在 `psum_reg[11][90]` 反馈路径。解压组加缓冲后的最差 hold 已移到阵列第 0 行至第 1 行的部分和寄存器之间。两份修订版的转换时间超限分别涉及 52、706 个引脚，最差余量为 −2.771 和 −2.352 ns。电容最差余量分别为 −0.059 和 −0.032，数值沿用 Innovus 报告单位。

## 4. 前仿、映射仿真和后仿

| 版本 | 新功能 RTL / 映射 | SS125 MAX | TT25 TYP | FFM40 MIN | 定序器 TT25 | 旧接口双角 | SDF-802 / 808 次数 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 主配置初版 | [通过](default/rtl.json) / [通过](default/mapped.json) | [通过](default/sdf_ss125.json) | [通过](default/sdf_tt25.json) | [通过](default/sdf_ffm40.json) | [通过](default/fifo_tt25.json) | [通过](default/legacy.json) | 3 / 1 |
| 主配置调整后 | [通过](fixed/default/rtl.json) / [通过](fixed/default/mapped.json) | [通过](fixed/default/sdf_ss125.json) | [通过](fixed/default/sdf_tt25.json) | [通过](fixed/default/sdf_ffm40.json) | [通过](fixed/default/fifo_tt25.json) | [通过](fixed/default/legacy.json) | 3 / 1 |
| 解压组初版 | [通过](decode/rtl.json) / [通过](decode/mapped.json) | [通过](decode/sdf_ss125.json) | [通过](decode/sdf_tt25.json) | [通过](decode/sdf_ffm40.json) | [通过](decode/fifo_tt25.json) | [通过](decode/legacy.json) | 4 / 1 |
| 解压组加缓冲后 | [通过](fixed/decode/rtl.json) / [通过](fixed/decode/mapped.json) | [通过](fixed/decode/sdf_ss125.json) | [通过](fixed/decode/sdf_tt25.json) | [通过](fixed/decode/sdf_ffm40.json) | [通过](fixed/decode/fifo_tt25.json) | [通过](fixed/decode/legacy.json) | 4 / 1 |

初版与相应修订版共用同一份前仿和映射回执，布线后重新做独立回放。每种配置的新版向量贯穿 RTL、映射和后仿。主配置含 939 条普通命令、812 次突发、24 项作业和 3,032 B SRAM 读回，另核对 18 个预期错误。解压组含 962 条命令、812 次突发、24 项作业和 3,064 B 读回，另核对 20 个预期错误，包括 28 B 压缩输入到 32 B 原始值的检查。两段式用例有 6 次判决，其中 3 次早退、3 次继续深段。命令数不含隐式轮询。测试采用定向样例，未在门级重跑 1,655 帧关键词识别准确率评估。

定序器独立用例覆盖原始装载和 Rice 装载、四段程序链，共 413 条命令、1,119 个快速传输字、148,511 个 TCK 周期。旧接口在 SS125 MAX 和 FFM40 MIN 分角文件上另测，每次 42 条命令和 301 次突发。前仿与映射功能回放关闭模型时序检查，布线后回放开启时序检查。

[逐角反标统计](SDF.md)列出了覆盖率和模型告警。三元组 SDF 来自 Innovus 的布线版图，未覆盖 Lab 5 后加的封环和全部虚拟填充。导出时有 `SDF-802` 负 SETUPHOLD 和修正，以及 `SDF-808` 同引脚多弧共享延时提示。原解压组 FFM40 引脚回放通过时，静态分析仍识别出负 hold，这也说明仅靠这组仿真无法排除最短路径风险。

流程自测在课程 Linux 节点用 Python 3.12 重跑，`hardware/asic/optimize` 46 项、`hardware/asic/week3` 16 项均通过。前者有未关闭文件的 ResourceWarning。额外尝试的原生 Windows 回归未能通过，涉及 `/bin/sh`、`fcntl`、文件锁及默认编码差异。该流程在 Linux 环境执行。

## 5. GDSII 与 Calibre

从各组布线输出解压原始 GDS，逐字节比对哈希。采用 2,000 DBU/µm，加入原生封环、项目既有的 B776 焊盘 CO.R.4 局部 PIMP 补丁以及 OD、PO、M1–M6 填充。下列结果针对各自的 `postDummy.gds` 和同源 CDL。

| 版本 | 原始 DRC 层级 / 展开 | 阻塞项 | 天线 / 键合 | LVS 零容差 / 3.48% | ERC 层级 / 展开 |
|---|---:|---:|---:|---:|---:|
| [主配置初版](default/calibre.json) | 2,427 / 16,935 | 0 | 0 / 0 | INCORRECT / CORRECT | 7 / 977 |
| [主配置调整后](fixed/default/calibre.json) | 2,427 / 16,935 | 0 | 0 / 0 | INCORRECT / CORRECT | 7 / 977 |
| [解压组初版](decode/calibre.json) | 2,427 / 16,935 | 0 | 0 / 0 | INCORRECT / CORRECT | 7 / 977 |
| [解压组加缓冲后](fixed/decode/calibre.json) | 2,427 / 16,935 | 0 | 0 / 0 | INCORRECT / CORRECT | 7 / 977 |

- **DRC** 执行 523 条规则。2,427 项层级结果由 ESD.24g 30、ESD.25g 2,384、LUP.3.3g_3.3V 1、LUP.5.3g_3.3V 10、MOM.R.2 1、DRM.R.1 1 组成。仓库的[课程流程](../../../hardware/asic/week3/run_lab5_signoff.py)将这六类单独接受。这里的“阻塞项 0”限于该判定规则，未提供代工厂豁免。
- **LVS** 对比包含两颗 SRAM 的 12 端口整芯片。零电阻容差时有 45 项属性差异，最大 IO 电阻偏差 3.47%。仅对 R_PR 使用项目既有的 3.48% 容差后匹配，需进一步核对 IO 版图库、参考 CDL 及电阻提取口径。
- **ERC** 仍需人工复核。四类按层级 / 展开数分别为 `mnpg` 4 / 832、`floating.nxwell_float` 1 / 72、`floating.psub_float` 1 / 1、`npvss49` 1 / 72。应按坐标检查井、衬底、保护环及相关供电连接。仅凭规则名称无法确定修复方式。
- **签核范围** 仍缺最终填充 GDS 的独立 PEX、基于该提取结果的全角 STA 和必要的门级复验、静态与动态 IR drop、EM、ESD 与闩锁审查、DFT 和工艺方签核。课内脚本通过与签核结论分开记录。

## 6. 版图及可追溯文件

| 主配置驱动调整后 | 解压组增加延迟缓冲后 |
|---|---|
| ![主配置布局](fixed/default/placement.png) | ![解压组布局](fixed/decode/placement.png) |
| [电源网格](fixed/default/power.png) · [信号布线](fixed/default/routing.png) · [全层](fixed/default/layout.png) | [电源网格](fixed/decode/power.png) · [信号布线](fixed/decode/routing.png) · [全层](fixed/decode/layout.png) |
| ![主配置封环西南角](fixed/default/sealring.png) | ![解压组封环西南角](fixed/decode/sealring.png) |

布局、电源、布线和全层视图来自 Innovus 最终数据库。封环角视图直接取自 Lab 5 填充后 GDS。完整物理数据保存在课程节点私有目录 `~/chip-fullstack-2026/main_cf49408_20261216/wide/`。下表每行以相应子目录为根，校验码为最终 GDS 的 SHA-256 前 16 位。完整哈希在对应 Calibre 回执中。

| 归档子目录 | GDS 校验码前缀 | 阶段退出记录 | 布线检查点 | 独立复核 | 合成输入 |
|---|---:|---:|---:|---:|---:|
| default | 177776a3501ae04b | [stages](default/stages.json) | [checkpoints](default/checkpoints.json) | [review](default/review.json) | [synthesis](default/synthesis.json) |
| fixed/default | 8ebbce3f0104a208 | [stages](fixed/default/stages.json) | [checkpoints](fixed/default/checkpoints.json) | [review](fixed/default/review.json) | [synthesis](fixed/default/synthesis.json) |
| decode | bb3fd200eeb831e9 | [stages](decode/stages.json) | [checkpoints](decode/checkpoints.json) | [review](decode/review.json) | [synthesis](decode/synthesis.json) |
| fixed/decode | 4aa86dd1a12e99ea | [stages](fixed/decode/stages.json) | [checkpoints](fixed/decode/checkpoints.json) | [review](fixed/decode/review.json) | [synthesis](fixed/decode/synthesis.json) |

每份 `delivery/` 目录保存 `postDummy.gds`、`my_soc_top.cdl` 和 `final_inputs.sha256`。在该目录执行 `sha256sum -c final_inputs.sha256` 即可核对。每份 `final.tar.gz` 含最终 Innovus 检查点、GDS、网表、SDC、SPEF、SDF、DEF、LEF 与额外分角文件。`evidence.tar.gz` 包含本轮原始检查、日志和仿真回执。本次获准公开的两份修订版完整 GDSII 已收入 [layout](layout/README.md)。初版 GDS、独立工艺库、网表、CDL 和原始日志仍保存在课程节点。
