# 在课程节点复跑双 SRAM 实验

RTL 和综合输入固定在 `cf49408e833609691372d5b9f81697e11c8a0284`。以下命令从包含本报告的仓库根目录开始，用同一个 Bash 会话顺序执行。两组均使用 8×8 阵列、两颗 2,048×32 位 RA1SHD、时钟门控及 20 ns 核心周期。两组同时改变了 TCK 和输入解码配置，不能把组间差异全部归因于解码器。

| 配置目录 | TCK 周期 | 输入解码 | 新功能向量 |
|---|---:|---|---|
| `default` | 1,000 ns | 关闭 | `full.trace` |
| `decode` | 132 ns | `--act-decode`，仅解码 | `decode.trace` |

需要课程 180 nm 工艺及 SRAM、IO、标准单元库，已配置许可的 Genus、Innovus、Xcelium、PrimeTime、Formality 和 Calibre。版图截图还使用 `xvfb-run`、`gdspy` 和 Matplotlib。以下命令使用节点本地临时盘。先确认空间足够，避免把仿真和物理验证数据库写入配额有限的家目录。16 GiB 内存节点建议两组串行运行，节点重启前将关键产物归档到持久存储。

## 1. 冻结输入并生成测试向量

原始源码按本次 Git 导出时的换行配置解包。只向解包目录覆盖三个后端文件，复用本次的物理时钟设置、布局密度、检查点、去耦填充命令、分组时序查询和结果检查。保留 `flow/` 目录，同时把启动脚本复制到运行根目录，脚本根据自身所在路径定位输入。向量生成器在仓库里调用，以便导入当前版本的主机参考模型。

```bash
set -euo pipefail
repo=$(git rev-parse --show-toplevel)
cd "$repo"
base=cf49408e833609691372d5b9f81697e11c8a0284
report="$repo/docs/validation/main_cf49408_eda"
week=hardware/asic/week3
git cat-file -e "$base^{commit}"
df -h /tmp
run=$(mktemp -d /tmp/main-cf49408.XXXXXXXX)
echo "$run"
mkdir "$run"/{source,default,decode,vectors,tests}
git -c core.autocrlf=true archive --format=tar.gz "$base" \
    hardware/asic hardware/npu hardware/soc software | tar -xz -C "$run/source"
cp "$week"/{run_mmmc_tapeout_1980.py,tapeout_1980_pnr.tcl,audit_dual.py} "$run/source/$week/"
cp -a "$report"/{flow,replay} "$run/"
cp "$run"/flow/*.sh "$run/"
python3 -B hardware/npu/scripts/test_command_sequencer.py \
    --generate-only --rice both --output "$run/vectors"
python3 -B "$report/replay/generate.py" "$run/replay/full.trace"
python3 -B "$report/replay/generate.py" "$run/replay/decode.trace" --act-decode
cd "$run"
```

这里使用[完整引脚回放](replay/README.md)，未加 `--short`。两个新功能向量分别含 939 和 962 条普通命令，各有 812 次突发扫描和 24 个预期作业。另有独立的定序器回归，含 413 条命令和 1,119 个 Fast-Stream 数据字。

本次保留导出的 `chipdesign_nocpu.f` 原始换行。若另一环境的 Xcelium 将回车字符当成路径的一部分，可在新的运行目录里把 `first.sh` 读取文件列表的 `sed "s|^|$src/|"` 换成 `sed -e 's/\r$//' -e "s|^|$src/|"`。这样仅在构造命令时移除行尾回车，源码校验值保持不变。

## 2. 前仿、综合与映射网表

[first.sh](flow/first.sh) 依次执行定序器 RTL 回放、Genus 综合、定序器映射网表回放。下方另外运行新功能的 RTL 与映射网表回放，保留 `mapped_new` 状态和面积分组供后续脚本核对。此处直接执行 [implement.sh](flow/implement.sh) 中的映射回放，跳过已因拥塞中止的原电源网格布局布线。

```bash
cd "$run"
for prof in default decode; do
    if [[ $prof == default ]]; then
        trace=full
        tck=1000
    else
        trace=decode
        tck=132
    fi
    mkdir "$prof"/{analysis,stages}
    ln -s ../source "$prof/source"
    python3 replay/run.py "replay/$trace.trace" "tests/$trace/rtl" \
        --source "$run/source" --tck-ns "$tck"
    bash first.sh "$prof"
    (
        cd "$prof"
        python3 ../flow/areas.py mapped
        echo "started=$(date -Is)" > stages/mapped_new.status
        rc=0
        python3 ../replay/run.py "../replay/$trace.trace" "$PWD/new_mapped" \
            --source "$run/source" --tck-ns "$tck" --mapped "$PWD/synthesis/mapped.v" \
            > stages/mapped_new.log 2>&1 || rc=$?
        echo "finished=$(date -Is)" >> stages/mapped_new.status
        echo "exit=$rc" >> stages/mapped_new.status
        exit "$rc"
    )
done
```

两种功能回放对零互连网表关闭模型时序检查。下阶段的 SDF 回放启用时序检查。每次复跑使用新目录，避免读到旧向量或旧网表的回执。

## 3. 重新布局布线、提取和后仿

[wide.sh](flow/wide.sh) 第一次启动时建立 `wide/`，复制脚本及源码。在该副本的 `hardware/asic/optimize/power_place.tcl` 中，核心区 M4 纵向电源条带组间距从 20 增至 40 µm，M5 横向从 30 增至 60 µm。这个调整为信号走线腾出空间，电源压降和电迁移仍需独立评估。请勿在启动前自行创建 `wide/`。

```bash
cd "$run"
bash wide.sh default
bash wide.sh decode
```

脚本沿用同一配置的映射网表与约束，重新核对源码、网表哈希、SRAM 数量和前仿状态。布线使用四线程，封环目标边长为 1,980 µm。每组的 `wide/<配置>/pnr` 链接到 `candidates/base`。保留此目录层级，Formality 通过候选目录上两级的 `synthesis/mapped.v` 定位参考网表。

导出完成后 [post.sh](flow/post.sh) 自动执行以下检查，不需要再次启动。

- 用 [audit_dual.py](../../../hardware/asic/week3/audit_dual.py) 复核八项导出哈希、裸片尺寸、物理检查、多视图时序、电气规则、两颗 SRAM 和 CDC 路径。
- 用 PrimeTime 和 Formality 做独立时序及等价性复核。另跑 Lab 5 封环、填充、Calibre 检查和版图截图。
- 新功能在 SS125 MAX、TT25 TYP、FFM40 MIN 回放，定序器在 TT25 回放。两者使用该组 TCK 和 `outputs/routed.sdf.gz`。旧接口双角测试使用独立的 1 MHz 测试台，优先读取 `lab4_exports/` 中的分角 SDF。

## 4. 汇总与核验

后台各项独立记录退出码。总脚本可以在个别检查失败后继续收集证据。请查看每组 `*.status`、`stages/*.status` 以及相应日志，结合 JSON 的 `passed` 和逐项检查结果判定。

```bash
cd "$run/wide"
for prof in default decode; do
    grep -H '^exit=' "$prof"/*.status "$prof"/stages/*.status
    python3 flow/physical.py "$prof"
    if [[ -f "$prof/lab5/delivery/final_inputs.sha256" ]]; then
        (cd "$prof/lab5/delivery" && sha256sum -c final_inputs.sha256)
    fi
done
python3 flow/collect.py
for prof in default decode; do
    cp "$prof/analysis/checkpoints.json" "publish/$prof/"
done
```

[physical.py](flow/physical.py) 复核物理时钟、填充前后检查、布线输入和封环外框。[collect.py](flow/collect.py) 只复制实际存在的回执及截图，默认输出到 `wide/publish/`。若 Lab 5 未通过，查看 `lab5_diagnostics.json` 和 `lab5/work/` 的原始报告。即使已生成 `postDummy.gds`，也需分别核对 DRC、天线、键合、LVS、ERC 和尺寸结果。本次获准发布的两份修订版完整 GDSII 见[下载与校验](layout/README.md)。网表、独立工艺库与 CDL 留在授权环境中。

## 5. 从检查点复跑物理修改

保留 `wide/default` 和 `wide/decode`。两组 ECO 分别从各自填充前的 `pnr/routed.enc.dat` 开始，使用同一综合交接文件和完整时钟设置。默认版的[驱动选择](flow/drivers.py)由本轮超限报告决定。对照组的[缓冲脚本](flow/hold.tcl)会先核对接收引脚和网络名称。网表或路径改变后须先确认仍是同一问题。

```bash
cd "$run/wide"
cp flow/{refine,hold,recheck}.sh .
bash refine.sh default
bash recheck.sh default
bash hold.sh
bash recheck.sh decode
```

[recheck.sh](flow/recheck.sh) 把通过原生物理检查的数据库复制到 `wide/fixed/<配置>/`，从这里重新填充、提取、导出和评估。时钟树和布线优化前的记录沿用同源初版，`routed` 检查取自修改后，`final` 及其后的检查全部重跑。脚本允许保留 DRV 超限的候选继续做门级验证，完整审计会保留失败状态。三角回放用 `POST_PARALLEL=1` 错开启动。脚本的内存等待条件适用于该节点的 cgroup v2。

## 6. 收集并核对完整回执

下面的命令只整理摘要。若需在课程节点保存完整设计，可在每个运行根目录使用 `bash flow/finish.sh <配置> <新的私有归档目录>`，它会等待阶段结束并调用[归档脚本](flow/archive.sh)核验交付件和压缩包。建议每版预留至少 400 MiB 持久空间。暂存文件仍留在临时盘。课程库、原始网表、初版版图及日志不随仓库发布。

```bash
for root in "$run/wide" "$run/wide/fixed"; do
    cd "$root"
    for prof in default decode; do
        if [[ ! -s "$prof/analysis/calibre.json" ]]; then
            python3 flow/physical.py "$prof"
        fi
    done
    python3 flow/collect.py
    python3 flow/review.py default decode
    for prof in default decode; do
        cp "$prof/analysis/checkpoints.json" "publish/$prof/"
    done
done
```

## 7. 核对运行期间的 main 更新

这一步比较两份代码在技术映射前的全芯片电路和约束，并重跑新版 RTL。对比时保留 `source/` 和已有的综合配置。脚本需要前面两组的 `publish/`、映射输入清单及前仿回执。

```bash
cd "$repo"
new=36e502641ccf08d75252071b06abbe486182175a
git diff --name-only "$base" "$new" -- hardware/asic hardware/npu hardware/soc software
mkdir -p "$run/head/source"
git -c core.autocrlf=true archive --format=tar.gz "$new" \
    hardware/asic hardware/npu hardware/soc software | tar -xz -C "$run/head/source"
cd "$run"
bash compare_head.sh
python3.12 flow/check_head.py
```

[比较脚本](flow/compare_head.sh)截取两份 `synth.tcl` 中 `syn_generic` 之前的部分，用同一组库和时钟参数导出展开网表及 SDC。[核对程序](flow/check_head.py)只对两行生成时间及 56 个指定实例的行号做归一化，并要求其余字节相同。两组 `main_check.json` 写入 `wide/publish/` 的对应目录。

检查 `publish/` 内容后，分别以本报告的根目录和 `fixed/` 为相对位置组织初版和修改版摘要。若只需复核已附结果，在含两个源提交的 Git 仓库执行以下命令。结果一致性检查允许已如实记录的时序或电气失败，并会打印未关闭的项目。

```bash
cd "$report"
python3 -B flow/verify.py default fixed/default decode fixed/decode --sdf-report SDF.md
python3 -B flow/area_report.py default fixed/default decode fixed/decode --out AREA.md
```
