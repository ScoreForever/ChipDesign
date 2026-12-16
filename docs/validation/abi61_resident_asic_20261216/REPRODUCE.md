# 复现七宏实验

在已配置 Genus、Innovus、Xcelium、PrimeTime、Formality、Calibre 和课程 180 nm 库的 Linux 环境运行。S2 用例还需要 NumPy。从本仓库根目录开始，保留 LF 换行，并使用新的工作目录。以下命令以 Bash 为例。先确认临时盘可用空间，按需设置 `EDA_SCRATCH`。仿真数据库和物理验证中间文件会占用数 GiB，节点重启前应将最终版图、网表、报告及校验值归档到持久存储。

## 生成三组驻留链测试并综合

```bash
set -eu
repo=$PWD
scratch=${EDA_SCRATCH:-/tmp}
df -h "$scratch"
run=$(mktemp -d "$scratch/resident-run.XXXXXXXX")
week=$repo/hardware/asic/week3
opt=$repo/hardware/asic/optimize
report=$repo/docs/validation/abi61_resident_asic_20261216
macro=$(python3 -c 'import sys; sys.path.insert(0,"hardware/asic/optimize"); import flow; print(flow.libraries()["macro_verilog"])')
test_py=hardware/npu/scripts/test_resident_asic.py
python3 "$test_py" --macro-model "$macro" --output "$run/quick"
python3 "$test_py" --macro-model "$macro" --output "$run/full_library" --full-library
python3 "$test_py" --macro-model "$macro" --output "$run/directed_s2" --directed-s2
python3 "$opt/flow.py" synth --output "$run" --cols 8 --clock-gating --asic-resident
```

## 放置、时钟树、布线和提取

```bash
pnr=$run/candidates/resident
inputs=(--netlist "$run/synthesis/mapped.v" --sdc "$run/synthesis/mapped.sdc")
python3 "$week/run_mmmc_tapeout_1980.py" --out-dir "$pnr" \
    --asic-resident --target-sealed-um 2880 --threads 8 "${inputs[@]}"
```

原脚本调用可选的去耦填充时传入了 21.16 不支持的参数组合。当前脚本已改正，执行失败会中止。重放本次修复时使用 `routed.enc.dat`，该检查点位于两轮 setup 和 hold 优化后、填充之前。若工具版本、布局随机性或并行数改变了实例名及布线，请先查看 `timing_setup/*tran.gz`。仅当目标与本次归档一致时执行下面这段局部调整。

```bash
mkdir "$run/eco"
(
    cd "$run/eco"
    export SLEW_INPUT="$pnr/routed.enc.dat" SLEW_TARGETS="$report/targets.txt"
    innovus -no_gui -files "$report/size.tcl" > console.log
    grep -qx SRAM_SLEW_NATIVE_SAVED console.log
)
repaired=$run/candidates/repaired
mkdir "$repaired"
cp -a "$run/eco/slew_native.enc.dat" "$repaired/routed.enc.dat"
cp "$pnr"/{prects_cells.json,prects_cells.tsv,wirebond_keepouts.tsv,macro_pins.tsv} "$repaired/"
pnr=$repaired
TAPEOUT_RESUME_ROUTED=1 python3 "$week/run_mmmc_tapeout_1980.py" --out-dir "$pnr" \
    --asic-resident --target-sealed-um 2880 --threads 6 "${inputs[@]}"
```

[目标表](targets.txt) 中每行依次为实例、原单元、新单元和网名。[局部修复脚本](size.tcl) 会核对主单元和连接，检查其他实例没有移动，再做连通、放置、信号及供电 DRC 和天线检查。它对未填充版的通过标志只能用于决定是否继续填充。

## 后仿、独立等价性和物理检查

```bash
replay() {
    python3 "$week/run_resident_sdf.py" "$pnr" --case "$1" --corner "$2" \
        --trace "$run/$1/sequencer.trace" --front-receipt "$report/resident_front.json" \
        --out-dir "$run/gates/$1"
}
for corner in ss125 tt25 ffm40; do replay quick "$corner"; done
replay full_library tt25
replay directed_s2 tt25
python3 "$week/run_mmmc_tapeout_1980.py" --only-dual-sdf --out-dir "$pnr" "${inputs[@]}"
python3 "$opt/signoff.py" --candidate "$pnr" --checks sta lec
```

回放脚本先用归档的前仿记录确认用例身份。若测试向量有改动，必须另行生成相应的前仿基准。三元组 SDF 来自同一次布线，记录中的输入哈希须与 `artifact_sha256.json` 一致。综合和候选版之间保持上述两级目录关系，供等价性工具定位真实的综合网表。

以下两项各自独立运行。审计脚本输出 JSON 后仍会因尺寸超限返回 1。Lab 5 仅使用实验尺寸，出现阻塞规则时需分别检查 `lab5/work` 中各项原始结果。

```bash
python3 "$week/run_lab5_signoff.py" --candidate "$pnr" --out-dir "$run/lab5" \
    --threads 4 --experimental-resident --fixed-sealed-die-um 2880
```

```bash
python3 "$week/audit_resident.py" "$pnr" --out "$run/postroute.json"
```
