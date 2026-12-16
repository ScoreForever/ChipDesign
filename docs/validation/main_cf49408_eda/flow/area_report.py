"""Render and reconcile the dual-SRAM area reports. Run from the report directory."""
import argparse
from decimal import Decimal
import json
from pathlib import Path


FIELDS = ("cells", "um2", "seq_cells", "seq_um2", "macros", "macro_um2", "buf_inv", "clock_gates")
STAGES = {"mapped": "综合映射", "prects": "时钟树前", "final": "最终布线"}
PROFILES = {"default": "默认版初次布线", "decode": "输入解码版初次布线",
            "fixed/default": "默认版驱动调整后", "fixed/decode": "输入解码版增加延迟缓冲后"}
GROUPS = {
    "NPU": ("NPU", {"array": "计算阵列", "lookup": "张量查询", "partial sums": "部分和",
                    "requant": "重量化", "gather": "激活收集", "other and optimized": "其他及优化逻辑"}),
    "control": ("控制", {"controller": "命令控制器", "sequencer": "命令定序器",
                        "working store": "工作存储控制", "codec": "输入解码",
                        "other and optimized": "其他及优化逻辑"}),
    "top": ("顶层", {"JTAG": "JTAG", "CTS": "时钟树标记", "other and optimized": "其他及优化逻辑"}),
    "SRAM": ("SRAM", {"working banks": "工作区"}),
    "physical": ("物理与 IO", {"DCAP": "去耦电容", "FILL": "填充", "TAPCELL": "阱接触",
                              "ANTENNA": "天线保护", "IO and other": "IO 及其他"}),
}


def add(rows):
    rows = list(rows)
    return {f: sum(r[f] for r in rows) for f in FIELDS}


def verify(rows, total, where):
    result = add(rows)
    for f in FIELDS:
        if result[f] != total[f]:
            raise ValueError(f"{where} {f}: {result[f]} != {total[f]}")


def load(path):
    data = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
    keys = {f"{g}/{k}" for g, (_, labels) in GROUPS.items() for k in labels}
    unknown = data.keys() - keys - {"active", "macro", "physical_or_io", "all"}
    if unknown:
        raise ValueError(f"{path} unclassified: {sorted(unknown)}")
    groups = {group: {label: data[f"{group}/{key}"] for key, label in labels.items()
                      if f"{group}/{key}" in data}
              for group, (_, labels) in GROUPS.items()}
    grouped = {name: add(rows.values()) for name, rows in groups.items()}
    physical = data.get("physical_or_io", add([]))
    verify([grouped["NPU"], grouped["control"], grouped["top"]], data["active"], f"{path} active")
    verify([grouped["SRAM"]], data["macro"], f"{path} macro")
    verify([grouped["physical"]], physical, f"{path} physical_or_io")
    base = add([data["active"], data["macro"]])
    verify([base, physical], data["all"], f"{path} all")
    if base["macros"] != 2 or data["macro"]["cells"] != 2 or base["um2"] <= 0:
        raise ValueError(f"{path} expected two SRAMs and positive area")
    return dict(groups=groups, active=data["active"], macro=data["macro"],
                physical=physical, base=base, total=data["all"])


def area(x):
    return f"{x:,.4f}" if x else "0"


def detail(stage):
    rows = [
        "| 分组 | 单元数（占比） | 面积 | 面积占比 | 组内占比 | 时序数 | 时序面积 | 宏数 | 宏面积 | 缓冲及反相 | 时钟门控 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]

    def line(label, item, parent=None, external=False):
        share = "—" if external else f"{item['um2'] / stage['base']['um2']:.2%}"
        local = f"{item['um2'] / parent['um2']:.2%}" if parent else "—"
        count = f"{item['cells']:,}"
        if not external:
            count += f"（{item['cells'] / stage['base']['cells']:.3%}）"
        rows.append(f"| {label} | {count} | {area(item['um2'])} | {share} | {local} | "
                    f"{item['seq_cells']:,} | {area(item['seq_um2'])} | {item['macros']:,} | "
                    f"{area(item['macro_um2'])} | {item['buf_inv']:,} | {item['clock_gates']:,} |")

    for key in ("NPU", "control", "top"):
        group = stage["groups"][key]
        subtotal = add(group.values())
        line(f"**{GROUPS[key][0]}小计**", subtotal)
        for label, row in group.items():
            line(f"↳ {label}", row, subtotal)
    line("**标准单元合计**", stage["active"])
    line("工作区 SRAM", stage["macro"])
    line("**标准单元与宏合计**", stage["base"])
    if stage["physical"]["cells"]:
        line("**物理与 IO 小计**", stage["physical"], external=True)
        for label, row in stage["groups"]["physical"].items():
            line(f"↳ {label}", row, stage["physical"], external=True)
        line("**全部实例**", stage["total"], external=True)
    return rows


def profile(name):
    runs = {s: load(Path(name) / f"{s}_groups.json") for s in STAGES}
    change = runs["final"]["active"]["um2"] - runs["mapped"]["active"]["um2"]
    rows = [
        f"## {PROFILES[name]}（`{name}`）", "",
        f"从综合到布线，标准单元面积变化 {change:+,.4f} µm²。三个阶段均保留两颗 SRAM。", "",
        "| 数据来源 | 标准单元数 | 标准单元面积 | 宏面积 | 标准单元与宏面积 | 物理与 IO 数量 | 物理与 IO 面积 | 全部实例数 | 全部实例面积 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for tag, stage in runs.items():
        active, physical, total = stage["active"], stage["physical"], stage["total"]
        overhead = f"{physical['cells']:,} | {area(physical['um2'])}" if tag != "mapped" else "— | —"
        rows.append(f"| [{STAGES[tag]}]({name}/{tag}_groups.json) | {active['cells']:,} | "
                    f"{area(active['um2'])} | {area(stage['macro']['um2'])} | {area(stage['base']['um2'])} | "
                    f"{overhead} | {total['cells']:,} | {area(total['um2'])} |")
    for tag in ("mapped", "final"):
        rows.extend(["", "### " + STAGES[tag], "", *detail(runs[tag])])
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profiles", nargs="+", choices=list(PROFILES))
    parser.add_argument("--out", type=Path, default=Path("AREA.md"))
    args = parser.parse_args()
    rows = [
        "# 双 SRAM 设计面积明细", "",
        "面积单位为 µm²。综合映射采用 Liberty 库面积，时钟树前与最终布线采用 Innovus 实例外框面积。"
        "数量和面积占比分别以同阶段标准单元与硬宏的合计数量、合计面积为分母，组内占比按所在组的面积计算。"
        "物理单元与 IO 单列，重叠外框仍会累加，全部实例面积不能用来推算裸片尺寸或核心利用率。", "",
        "按 [分组脚本](flow/areas.py) 与 [物理单元分类](../../../hardware/asic/optimize/cell_stats.tcl) 统计。"
        "同一实例只计入一个明细组。生成时逐项核对数量和面积，标准单元、宏及物理与 IO 三类之和等于全部实例。"
        "表内小计和合计请勿重复相加。", "",
        "- 先分出物理与 IO 及硬宏，再按实例名依次匹配 JTAG、NPU、控制和顶层。"
        "工作存储控制与 SRAM 分列。无法细分的逻辑保留在各层的其他及优化逻辑中。"
        "顶层时钟树仅含此前未归类且名称含 `CTS_` 的实例。",
        "- NPU 内按 `i_array`、`i_requant`、`i_tensor_lookup`、`psum`、`i_gather` 顺序匹配。"
        "扁平化后失去标记的实例无法单独识别。缺少独立分组不代表缺少功能。",
        "- 时序单元依 Liberty 的触发器与锁存器声明识别，排除名称含 `CKLN` 的单元。"
        "缓冲及反相按 `INV/BUF/CKB/CKN` 前缀计数，时钟门控按 `CKLN/CKLP` 前缀计数。"
        "这些属性列均已包含在单元总数内。",
    ]
    for name in args.profiles:
        rows.extend(["", *profile(name)])
    args.out.write_bytes(("\n".join(rows) + "\n").encode("utf-8"))


if __name__ == "__main__":
    main()
