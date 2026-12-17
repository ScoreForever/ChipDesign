# 双 SRAM 版图下载与校验

| 修订版 | 可公开的 GDSII 展示图 | 完整工艺版图回执 |
|---|---|---|
| 主配置，TCK 1 MHz | [default-display.gds.gz](default-display.gds.gz) | [postDummy.gds 校验码及 Calibre 结果](../fixed/default/calibre.json) |
| 开启激活解压，TCK 132 ns | [decode-display.gds.gz](decode-display.gds.gz) | [postDummy.gds 校验码及 Calibre 结果](../fixed/decode/calibre.json) |

**展示图只用于查看布局和布线分布，不能用来制造、提取寄生参数或做 DRC / LVS。** 在 GitHub 文件页面下载原始二进制文件。可用 KLayout 打开，若查看器不支持 gzip，先解压得到 `.gds`。加载 [display.lyp](display.lyp) 可以按配色查看图层。完整报告和截图见[本次 EDA 报告](../README.md)。

## 图层与精度

展示图由[生成脚本](../flow/display_gds.py)在课程环境独立绘制。输入为对应修订版的布线结果及填充后版图边界。网名、网表、工艺图层、通孔、标准单元、SRAM 和 IO 的内部几何均不进入展示图。每份 GDSII 仅含一个顶层和无标注矩形。图层编号为展示专用编号。

| 图层 | 内容 |
|---|---|
| 101–106 | 六层普通信号走线的匿名占用图。每格 1 µm × 1 µm，线条留白用于分辨上下层，原始线宽、连通性和精确间距均未保留 |
| 110 | 电源环和主电源条带占用 |
| 120、121 | 两个 SRAM 的外框 |
| 130 | 35 个 IO 位置框 |
| 140、141 | 裸片外框 1,949.36 × 1,949.92 µm 和封环外框 1,980 × 1,980 µm |

[展示文件清单](display.json)记录压缩前后哈希、原版图哈希和矩形数。在本目录运行 `python3 ../flow/check_display.py .` 即可核对两个文件。检查包括单顶层、图层白名单、坐标边界和矩形总数。

## 在授权课程节点查看完整 GDSII

含工艺库和 SRAM 宏的原始文件按[项目交付范围](../../../VALIDATION_FLOW.md)存放在课程账号下。登录保存本轮归档的节点，在仓库的本目录运行以下命令即可核对原始文件大小和 SHA-256，并输出绝对路径。

```bash
python3 locate_final.py default
python3 locate_final.py decode
```

主配置文件位于 `~/chip-fullstack-2026/main_cf49408_20261216/wide/fixed/default/delivery/postDummy.gds`。解压版将 `default` 换成 `decode`。每个 `delivery/` 下也有同源 CDL 与 `final_inputs.sha256`。检查脚本只读本地归档，无需下载或改动设计数据库。
