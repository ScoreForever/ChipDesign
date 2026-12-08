# 复跑与证据

课程 EDA 实验根目录为 `~/chip-fullstack-2026/eda_dual_20261206/`。版本 `e0d09ec` 的 `hardware/` Git 树与 `main` 的 `2d10caa` 相同。初始数据库为 `repair_20261207/electrical_local/cap/combined_12/cap_fa_pair_flip.enc.dat`。新试验目录为 `signoff_20261208/`，保留了各阶段互相独立的输入和输出。

| 服务器试验位置 | 对应的改动 |
|---|---|
| `root/merge01` | 修复四根电容网，合入激活 SRAM A4 中继及四个同宽驱动替换 |
| `root/merge02` | 合入其他 SRAM 驱动和 `psum[14][123]` 触发器升档，重新接入该单元的时钟引脚 |
| `root/merge03` | 指定 12 根剩余违规网，对其做局部驱动和布线优化 |
| `root/merge04` | 保留 `psum[10][124]` 近端，隔离其长支路 |
| `root/merge05` | 再指定 24 根违规网做局部优化 |
| `root/merge06` | 保留 `ret2[108]` 原有的反馈与时钟，隔离远端逻辑负载 |
| `root/merge07` | 再指定 22 根违规网做局部优化 |
| `root/merge08` | 隔离 `psum[5][123]` 远端长支路 |
| `root/merge09` | `n_16514` 的原有 17 个负载改由两级反相器末级驱动 |

各阶段的 `console.log`、选择网清单和 `fill_candidate.enc.dat` 由相应目录分开存放。填充后用相同的扩展 setup 和 hold 视图，留存 `all_setup` 与 `all_hold` 报告。签核导出、Calibre 和三个 SDF 用例从同一个保存的版图数据库派生。规则文件、网表和合并版图由课程环境按项目授权管理。

`incremental_drv.tcl` 从 `DRV_INPUT` 恢复候选，在当前目录读取 `targets.txt`。`branch_inverter.tcl` 将目标端点分出，由两级等效反相器驱动，并检查保留端点。环境变量取自各试验目录的启动记录。`run_faststream.py` 接收设计源目录、候选路径、Xcelium 共享锁路径和角名（`ss125`、`ffm40` 或 `tt25`）。结果从对应候选的网表和 SDF 读取，程序核对范围、延迟角、注释统计与实际功能完成。
