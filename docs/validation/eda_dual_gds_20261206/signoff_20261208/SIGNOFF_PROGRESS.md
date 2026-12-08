# ABI 6.1 流片签核推进

设计为 `my_soc_top`，核心时钟 50 MHz，JTAG TCK 1 MHz。上一份封环版图 `1980_electrical_local_12` 作为对照。GitHub `main` 的 `2d10caa` 与实际综合输入所在的 `e0d09ec` 含相同的 `hardware/` Git 树。

本轮把原始分析范围内的时序和电气违规清零，把扩展范围内的最大电容违规清零，并将最差 slew 超限从 1,455 ps 压到 64 ps。最差扩展 setup 与 hold 均为正。没有观察到需要 RTL 重构才能通过现有门级测试的证据。正式流片仍需要合格的封环后提取、电源完整性分析及工艺方认可。

## 电气违规和时序

| 填充后的 6 个 setup 和 6 个 hold 视图 | 最大电容违规网 | 最大转换时间违规网 / 引脚 | 最差转换余量 | 最差 setup / hold |
|---|---:|---:|---:|---:|
| 原交付版 | 4 | 77 / 401 | −1.455 ns | +0.033 / +0.011 ns |
| 四条电容网、SRAM A4 和四颗同宽驱动 | 0 | 68 / 333 | −1.455 ns | +0.033 / +0.011 ns |
| 再修 SRAM 的三个相邻驱动和 `psum[14][123]` | 0 | 63 / 323 | −1.310 ns | +0.033 / +0.011 ns |
| 再对 12 条网限定范围优化 | 0 | 52 / 281 | −1.310 ns | +0.034 / +0.012 ns |
| 再对 `psum[10][124]` 的远端支路分载 | 0 | 51 / 278 | −1.310 ns | +0.034 / +0.012 ns |
| 再对 24 条网限定范围优化 | 0 | 33 / 227 | −1.310 ns | +0.034 / +0.012 ns |
| 再隔离 `ret2_reduced[108]` 的远端支路 | 0 | 32 / 224 | −0.364 ns | +0.034 / +0.012 ns |
| 再对 22 条网做限定范围优化 | 1 | 22 / 158 | −0.354 ns | +0.034 / +0.012 ns |
| 再隔离 `psum[5][123]` 的远端支路 | 1 | 21 / 155 | −0.064 ns | +0.034 / +0.012 ns |
| 再修 `n_16514`，最终选中 I | **0** | **20 / 137** | **−0.064 ns** | **+0.034 / +0.012 ns** |

表内各视图 TNS 和违规端点均为零。最大的电容违规网 `n_16521` 原有 17 个负载，用两级反相器分载。其余三条电容网采用局部缓冲。激活 SRAM 的 A4 只有一个负载，但走线接近 1 mm。在原 M4 长线中段加缓冲，先在同源未填充检查点验证宏引脚最差上升时间从原填充版的 4.594 ns 降至 0.559 ns。合并后仍通过几何与连通检查。

`psum[14][123]` 的触发器升档后，在 M1 上的时钟引脚接入点移位。先替换相邻去耦单元释放 0.56 µm，再重接 `CTS_92` 的旧终端，并消除 M2 的局部短路。`psum[10][124]` 和 `ret2_reduced[108]` 则将负载的远端支路拉到两级反相器之后。后者保留触发器原有 Q→D 反馈与本地时钟布线。

从原本已通过 LVS 的检查点逐项复跑。原位替换、缓冲分载和选网优化均以实际重布、制造规则、天线、信号与供电连通、合法放置以及填充后多视图为验收依据。全芯片使用原来的裸片和封环尺寸。

最后一轮选网优化改善了 slew，但重新引入 `n_16514` 的 1 fF 最大电容违规。后续用两级反相器隔离长达约 386 µm 的 `psum[5][123]` 远端支路，把 worst slew 超限降到 64 ps。原有近端负载及窗口内 567 条时钟线段和过孔逐项保持。最后在 `n_16514` 串入两级反相器，由第二级承担原来的 17 个负载。两处局部 M2 短路经修复后归零，周围 343 条时钟线段和过孔逐项相同。I 版重填充后电容超限归零，转换时间违规再减少 18 个引脚。[部分和支路](evidence/psum5-native.json) · [全加器分载](evidence/n16514-native.json) · [最终扩展视图](evidence/stress-i.json)

I 剩余 20 条转换时间违规网中，有 19 条超限不超过 50 ps。最差网为激活 SRAM 的 `i_activation_i_store_side_word[4]`，标准单元驱动端实测 2.456 ns，上限为 2.392 ns，差 64 ps。该网的两个内部负载各超出 50 ps。[最终逐网清单](evidence/stress-i.json)

对同一个 I 填充数据库恢复课程原始分析范围，3 个 setup、5 个 hold 视图全部通过。最差 setup 为 +0.152 ns，最差 hold 为 +0.015 ns。最大电容、最大转换时间、最大扇出均无违规。和上表相比，扩展检查多包含 RC +20% 等压力条件。[原始视图结果](evidence/original-views-i.json)

两份正式 DEF 的实例比对记录了 11 个已有单元的型号或位置变化，以及 76 个新增的非普通填充单元。非普通填充单元的外框面积增加 693.6832 µm²，普通填充单元减少 98 个。裸片尺寸仍满足课程每边 1,950 µm 的限制。[逐实例对照](evidence/placement-diff-i.json)

## 正式签核仍需的工艺输入

### IO 库与 LVS

原厂 IO 发布说明 §3 列明 280a GDS、270a SPI 和 280a LPE 是该 kit 对应的发布组合。此前把 LVS 阻值偏差归因于库版本号不相同，证据不足。课程沿用的 Mixed Signal PDK LVS deck 与该 IO kit 发布说明列出的参考 LVS deck 有区别。0% 对照的 45 项原始 IO 电阻值仍相差约 3.47%。用 280a LPE 与原厂 HSPICE 电阻模型做了独立严格对照，Calibre LVS 的源解析在模型语法处停止，未形成有效版图对网表比对。正式签核仍需工艺方确认适用 deck 和容差。[IO 模型复核](evidence/io-model.json) · [Lab 5 课程验收范围](https://full-stack-ai-chip.tianyuj.com/lab-5/#14)

### ERC、IR 和 EM

课程阻塞性几何规则、天线和打线规则分别报告。ERC 中已定位到原库 ESD 结构和封环的标记，仍需适用于本版设计和工艺规则的正式认可。

对原交付版与最终 I 版使用相同的 TT25 SDF 功耗用例 `cnn_f1`，两者均在 518 个 NPU 周期内完成。以 busy→IRQ 窗口的门级 VCD 注入估算，原版为 30.559 mW，I 版为 30.567 mW。[原版功耗回执](evidence/power-baseline.csv) · [I 版功耗回执](evidence/power-i.csv)

对原交付版的电源分析可生成静态电流文件，但正式 `analyze_rail` 返回 `VOLTUS-1185` 和 `VOLTUS-1129`，当前环境缺适配此工艺的电源网格模型。压降和电迁移尚无合格的签核结果。

## RTL 和后仿证据

在此前已交付的 `1980_electrical_local_12` 上，从同版 SDF 和物理网表补跑 1 MHz 物理 JTAG 的 15h/16h 连续传输。TT25、SS125 和 FFM40 各逐位核对 64 个字，三角均通过且反标错误为零。6 个既有 CDC 例外与 5 项时间零输入焊盘模型诊断沿用原验证口径。[三角 Fast-Stream 回执](evidence/faststream-baseline.json)

候选 F 自己的三角标准门级后仿通过。SS125 MAX 和 FFM40 MIN 各执行 193 条命令和 365 次突发扫描。TT25 TYP 执行 292 条命令和 709 次突发扫描，另一个 Fast-Stream TT25 用例完成 64 个字连续读写比对。Formality 证明变更后的布线网表与综合网表等价。[双角实测](evidence/gate-counts-f.json) · [TT25 回执](evidence/sdf-tt25-f.json) · [Fast-Stream 回执](evidence/faststream-f.json) · [等价检查](evidence/sta-lec-f.json)

独立 OpenSTA 使用布线版自身的 SPEF 和两颗原厂 SRAM 时序模型。以前未被工具同等解释的 CDC 约束经逐对匹配后验证，原 payload setup 检查保留。已覆盖同一验证口径的四个 PVT 角。该分析的 SPEF 属于封环前的布线填充数据库。对原交付 GDS 另启的 Calibre xRC 已走完版图／源网表交叉关联，但当前提取流程的关联比较结果为 `INCORRECT`。同一 GDS、同一源网表在标准 Lab 5 LVS 下为 `CORRECT`。xRC 差异涉及 6 个标准时钟单元和 4 个 PAD 子单元，需要与工艺方核对设备识别及层次配置。授权提取 deck 也只定义了典型 RC，正式工艺要求的 RC 边界尚需确认。[候选 F 独立四角结果](evidence/opensta-f.json) · [xRC 进展及关联结果](evidence/pex-crossref.json)

## 已完成校验的候选 F

候选 F 的裸片尺寸为 1,949.36 × 1,949.92 µm，封环后 1,980 × 1,980 µm。Calibre 阻塞性 DRC、天线和 WireBond 都为零。LVS 在课程 3.48% 容差下为 `CORRECT`，两颗 SRAM 纳入比对。ERC 保留 7 个课程层次标记待确认。[Calibre 结果](evidence/lab5-f.json)

课程服务器交付目录为 `e0d09ec/candidates/1980_signoff_20261208_f/delivery/`，相对本实验根目录 `~/chip-fullstack-2026/eda_dual_20261206/`。`postDummy.gds` 的 SHA-256 为 `25dc9ab708eb80835aebccb7c3f05890c89be1ca7a1b6f555c74c9fba8fa7e3d`。GDSII、CDL、11 项 Lab 4 导出物和报告归档均通过独立完整性验证。[文件校验清单](evidence/delivery-f.json) · [独立归档验证](evidence/delivery-check-f.json) · [全片版图](images/f/5_all.png) · [封环](images/f/8_lab5_sealring_corner.png) · [填充](images/f/9_lab5_dummy_fill_zoom.png)

## 最终候选 I

候选 I 的同版 OpenSTA 四角均无时序违规。分析使用标准单元、IO 和 SRAM 时序模型，两颗 SRAM 的输入与输出均有实际时序路径报告。独立分析的四角 TNS 均为零。[独立四角结果](evidence/opensta-i.json) · [网表及寄生参数哈希核对](evidence/opensta-inputs-i.json)

封环后的 I 版在 Calibre 上完成 523 条几何规则检查、62 条天线规则和 64 条 WireBond 规则。课程阻塞性标记均为零。LVS 3.48% 档为 `CORRECT`，0% 档仍有 45 条 IO 电阻属性差异，两个 SRAM 实体均纳入核验。ERC 结果与旧版的标记几何逐字节相同，6 个层次标记位于 IO 保护结构，1 个位于封环，仍待评审。[封环后检查](evidence/lab5-i.json) · [最终版图总览](images/i/5_all.png)

候选 I 自身的 SS125 MAX、FFM40 MIN、TT25 TYP 三组门级后仿均通过。慢角和快角各执行 193 条命令、365 次突发扫描，典型角执行 292 条命令、709 次扫描。每角 98.33% 的路径延迟完成反标，全部 78,268 项启用时序检查完成反标，反标错误为零。Formality 也验证了 I 的网表等价性。I 还单独通过了 TT25 下 1 MHz JTAG Fast-Stream 的连续写入和 64 字逐位读回。[双角与实际测试计数](evidence/gate-counts-i.json) · [典型角结果](evidence/sdf-tt25-i.json) · [等价检查](evidence/sta-lec-i.json) · [Fast-Stream 回执](evidence/faststream-i.json)

正式 `postDummy.gds`、配套 CDL 和报告压缩包在课程服务器 `~/chip-fullstack-2026/eda_dual_20261206/e0d09ec/candidates/1980_signoff_20261208_i/delivery/`。GDSII 的 SHA-256 为 `c0a719c3f68c11486f5f5845cda41afe1eee9be363de2b26834ccb371a1096b7`。校验核对两份 SHA-256 清单和归档压缩完整性，并逐一核对归档内 GDS、CDL 及 11 项 Lab 4 导出物。公开仓库提供验证报告、脚本和视图，含授权工艺单元的文件在课程服务器。[最终交付清单](evidence/delivery-i.json) · [独立归档校验](evidence/delivery-check-i.json) · [封环近景](images/i/8_lab5_sealring_corner.png) · [填充近景](images/i/9_lab5_dummy_fill_zoom.png)
