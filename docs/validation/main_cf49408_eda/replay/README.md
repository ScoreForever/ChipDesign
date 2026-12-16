# 双 SRAM 芯片引脚回放

从仓库根目录生成输入向量。生成端直接调用 [稀疏及环形输入用例](../../../../hardware/npu/scripts/test_delta_ring.py) 与 [两段式早退用例](../../../../hardware/npu/scripts/test_two_stage.py)，通过主机编译器和整数参考模型生成 JTAG 事务、预期错误码和 SRAM 读回值。无需训练数据。保存每份 `.trace` 和同名 `.json`，以二进制方式一并传至仿真节点。

```bash
replay=docs/validation/main_cf49408_eda/replay
python3 -B "$replay/generate.py" vectors/full.trace
python3 -B "$replay/generate.py" vectors/default.trace --short
python3 -B "$replay/generate.py" vectors/decode.trace --act-decode
```

正式测试使用 `full.trace` 和 `decode.trace`。短向量 `default.trace` 用于快速检查测试台，未计入正式测试。

| 用例 | 短向量 | 完整向量 |
|---|---|---|
| 8×8 视频 | 首帧和两处差分补丁 | 另测单字差分和不变帧 |
| 八列音频窗口 | 初始窗口和第一次滑动 | 初始窗口和十次滑动，覆盖首尾环绕 |
| 两段式 | 一次早退、一次继续执行深段并恢复浅段，核对浅段镜像首尾字 | 六次决策，含三次深段，核对全部浅段镜像及非法访问 |
| 异常输入 | 未纳入环形及差分错误用例 | 核对错位、越界、截断及混用错误 |

`--act-decode` 还在音频模型空闲时执行独立的输入解码检查。先核对只解码配置签名，验证缺少数据时拒绝提交，将七个压缩字写入解码窗口，逐字读回解压后的八个 SRAM 字。再核对禁用输出压缩时的原始数据回退和不可用的压缩输出窗口。此项覆盖输入解码及存储，不计作一次额外推理。

在已配置课程库和 Xcelium 的 Linux 环境下，设置 `work`、`mapped`、`pnr` 分别指向测试工作目录、综合映射网表文件和 Innovus 候选目录。输出目录须尚不存在。示例使用默认配置，改跑解码配置时请配对使用 `decode.trace`、132 ns 和该配置的网表与布线结果。

```bash
replay=docs/validation/main_cf49408_eda/replay
trace=vectors/full.trace
opts=(--source "$PWD" --tck-ns 1000)
python3 "$replay/run.py" "$trace" "$work/rtl" "${opts[@]}"
python3 "$replay/run.py" "$trace" "$work/mapped" "${opts[@]}" --mapped "$mapped"
for corner in ss125 tt25 ffm40; do
    python3 "$replay/run.py" "$trace" "$work/$corner" "${opts[@]}" --candidate "$pnr" --corner "$corner"
done
```

回放复用 [tb_fullchip](../../../../hardware/asic/optimize/tb_fullchip.sv)，只从外部引脚操作芯片。核心周期 20 ns，TCK 保持 50% 占空比。各用例间包含控制器软复位，结束时另做物理复位并核对 ABI、IRQ。普通命令数不含隐式轮询及最终物理复位自检。突发扫描单独统计。仅当仿真成功，`stimulus.total.completed_jobs` 中的预期 IRQ 等待次数才代表实际完成作业数。

RTL 与映射网表仅做功能回放。带延时后仿使用 `outputs/routed.sdf.gz` 的 MAX、TYP、MIN 三元组并校验源文件哈希，按 [现有流程](../../../../hardware/asic/optimize/postlayout.py) 适配两个 SRAM 的时钟输出弧和跨域同步器。回执 `receipt.json` 记录输入哈希、检查结果、覆盖率、未回标项及负延时计数。三个角的命令展示可选用法，实际运行范围以报告和对应回执为准。
