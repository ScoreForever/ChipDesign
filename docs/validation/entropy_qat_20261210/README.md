# ABI 6.1 熵感知 QAT（Rice 权重压缩 + 激活驻留）Pareto 训练与验证归档

> **日期**：2026-12-10  
> **代码基线**：`origin/main` `2d10caa`（同源冻结 ABI 6.1 RTL，已合入 GDS 全验证与 50 MHz EGo1 实板验证）  
> **训练环境**：`PKUh100`（NVIDIA H100 PCIe 80 GB，PyTorch `2.15.0+cu132`）  
> **训练脚本**：[`software/zoo/train_entropy_qat.py`](../../../software/zoo/train_entropy_qat.py)（新增 S0/S1 激活驻留 × Rice 四象限逐位核对与 `--resume` 续扫）

---

## 1. 核心结论

在冻结 ABI 6.1（特征位 0 跨程序激活驻留 + 特征位 1 片上无码表 Rice 权重解压）基础上，对 ResNet-20（INT4，CIFAR-10）完成两阶段共 **10 个 $\lambda$ 点**（`0 → 1.6`）的熵感知 QAT 完整 Pareto 扫描，**全部 10 个点均通过完整 10,000 张测试集整数精确评测与 S0/S1 × Rice 四象限 `SramMock` 逐位核对（`max_abs_diff = 0`）**：

- **高准代表点（`λ = 0.4`）**：整数 Top-1 **90.79%**（相对 `λ = 0` 仅 **-0.43 pp**，优于 `≤ 0.5 pp` 门限），权重平均码长降至 **2.197 bit/w**（**1.821×** 无损压缩），编译后模型镜像总载荷 `143,080 → 80,856 B`（**1.770×**），叠加 Stage-2 激活驻留后单帧主机总流量 `533,040 → 398,888 B`（**1.336×**，每帧节省 **134,152 B**）。
- **高压缩代表点（`λ = 0.8`）**：整数 Top-1 **90.28%**（仅 **-0.94 pp**），成功突破 `< 2.0 bit/w` 与 `> 2.0×` 规划目标，达到 **1.985 bit/w**（**2.015×** 权重压缩），模型镜像 `143,080 → 73,844 B`（**1.938×**），叠加 Stage-2 激活驻留后单帧总流量 `533,040 → 391,048 B`（**1.363×**，每帧节省 **141,992 B**）。
- **高压缩边界（`λ = 1.6`）**：整数 Top-1 **89.16%**（`-2.06 pp`），权重压至 **1.770 bit/w**（**2.260×**），模型镜像 `143,080 → 66,492 B`（**2.152×**），单帧总流量降至 **382,728 B**（**1.393×**）。

![ABI 6.1 Entropy-Aware QAT Pareto Frontier](pareto_curve.svg)

---

## 2. 完整 10 点 Pareto 扫描结果（CIFAR-10 10,000 帧整数精确评测）

起点权重为 `train_resnet.py` 生成的 `resnet20_fp32.pt`（教师）与 `resnet20_int4_qat.pt`（初始 `91.18%`，`3.404 bit/w`）。每个 $\lambda$ 均固定训练 `30 epochs`（`lr=1e-4` Cosine、`batch=256`、`seed=0`），**严禁按测试集挑 epoch**，统一取第 30 轮导出 `GraphIR` 与 `TiledPlan`。

| $\lambda$ | 整数 Top-1 (10k) | $\Delta$ vs $\lambda=0$ | 权重码长 (bit/w) | 权重压缩比 | 镜像载荷 (raw → Rice, B) | 镜像压缩比 | 整帧总流量 (S0 → S1+Rice, B) | S0 / (S1+Rice) | 四象限 0-bit |
|---:|---:|---:|---:|---:|---|---:|---|---:|:---:|
| `0` | **91.22%** | +0.00 pp | 3.431 | 1.166× | 143,080 → 122,616 | 1.167× | 533,040 → 443,728 | 1.201× | PASS |
| `0.02` | 90.75% | -0.47 pp | 2.519 | 1.588× | 143,080 → 91,780 | 1.559× | 533,040 → 410,252 | 1.299× | PASS |
| `0.05` | 90.59% | -0.63 pp | 2.458 | 1.627× | 143,080 → 89,788 | 1.594× | 533,040 → 408,192 | 1.306× | PASS |
| `0.1` | 90.58% | -0.64 pp | 2.411 | 1.659× | 143,080 → 88,144 | 1.623× | 533,040 → 406,488 | 1.311× | PASS |
| `0.2` | 90.69% | -0.53 pp | 2.324 | 1.721× | 143,080 → 85,204 | 1.679× | 533,040 → 403,480 | 1.321× | PASS |
| **`0.4` ★** | **90.79%** | **-0.43 pp** | **2.197** | **1.821×** | **143,080 → 80,856** | **1.770×** | **533,040 → 398,888** | **1.336×** | **PASS** |
| `0.6` | 90.27% | -0.95 pp | 2.077 | 1.926× | 143,080 → 76,824 | 1.862× | 533,040 → 394,416 | 1.351× | PASS |
| **`0.8` ★** | **90.28%** | **-0.94 pp** | **1.985** | **2.015×** | **143,080 → 73,844** | **1.938×** | **533,040 → 391,048** | **1.363×** | **PASS** |
| `1.2` | 89.54% | -1.68 pp | 1.854 | 2.157× | 143,080 → 69,284 | 2.065× | 533,040 → 385,900 | 1.381× | PASS |
| `1.6` | 89.16% | -2.06 pp | 1.770 | 2.260× | 143,080 → 66,492 | 2.152× | 533,040 → 382,728 | 1.393× | PASS |

完整机器可读数据见 [`pareto.json`](pareto.json)、[`PARETO.md`](PARETO.md) 及各点逐层熵统计 [`evidence/summaries/`](evidence/summaries/)。

---

## 3. 代表点 10 帧四象限 `SramMock` 逐位验证（120 / 120 帧 0-bit 一致）

使用 [`software/host/run_resident_resnet.py`](../../../software/host/run_resident_resnet.py) 对 `λ = 0`、`λ = 0.4`、`λ = 0.8` 三个代表点执行完整 10 帧四象限（`baseline/resident × rice off/auto`）`SramMock` 验证，全部 **10/10 bit-exact**（合计 **120 / 120 帧** 零误差，回执见 [`evidence/verify_10f/`](evidence/verify_10f/)）：

| 代表点 | 象限 | 逐位核对 | 模型载荷 (B) | 主机写激活 (B) | 主机读激活 (B) | 单帧总流量 (B) | 相对 S0 Raw |
|---|---|---:|---:|---:|---:|---:|---:|
| `λ = 0`（基线） | S0 Baseline + Raw | 10/10 | 143,080 | 246,560 | 143,400 | 533,040 | 1.000× |
| `λ = 0`（基线） | S1 Resident + Raw | 10/10 | 158,056 | 197,408 | 110,632 | 466,096 | 1.144× |
| `λ = 0`（基线） | S0 Baseline + Rice | 10/10 | 122,616 | 246,560 | 143,400 | 512,576 | 1.040× |
| `λ = 0`（基线） | S1 Resident + Rice | 10/10 | 135,688 | 197,408 | 110,632 | 443,728 | 1.201× |
| **`λ = 0.4`（高准）** | S0 Baseline + Rice | 10/10 | 80,856 | 246,560 | 143,400 | 470,816 | 1.132× |
| **`λ = 0.4`（高准）** | **S1 Resident + Rice** | **10/10** | **90,848** | **197,408** | **110,632** | **398,888** | **1.336×** |
| **`λ = 0.8`（高压）** | S0 Baseline + Rice | 10/10 | 73,844 | 246,560 | 143,400 | 463,804 | 1.149× |
| **`λ = 0.8`（高压）** | **S1 Resident + Rice** | **10/10** | **83,008** | **197,408** | **110,632** | **391,048** | **1.363×** |

---

## 4. 复现命令与 50 MHz EGo1 实板接续验证

### 4.1 PKUh100 训练与四象限验证复现
```bash
# Stage 1 粗扫描
python -u software/zoo/train_entropy_qat.py \
  --data-dir /data/zzy/week4_resnet/datasets \
  --out-dir /data/zzy/abi61_entropy_qat/out_pareto \
  --fp32 /data/zzy/week4_resnet/out_resnet20/resnet20_fp32.pt \
  --qat-init /data/zzy/week4_resnet/out_resnet20/resnet20_int4_qat.pt \
  --lambdas 0 0.02 0.05 0.1 0.2 0.4 0.8 \
  --epochs 30 --eval-every 5 --lr 1e-4 --batch 256 --workers 4 --seed 0 --resume

# Stage 2 拐点加密扫描（自动合并）
python -u software/zoo/train_entropy_qat.py \
  --data-dir /data/zzy/week4_resnet/datasets \
  --out-dir /data/zzy/abi61_entropy_qat/out_pareto \
  --fp32 /data/zzy/week4_resnet/out_resnet20/resnet20_fp32.pt \
  --qat-init /data/zzy/week4_resnet/out_resnet20/resnet20_int4_qat.pt \
  --lambdas 0.6 1.2 1.6 \
  --epochs 30 --eval-every 5 --lr 1e-4 --batch 256 --workers 4 --seed 0 --resume

# 10 帧四象限 SramMock 验证
for L in 0 0.4 0.8; do
  python software/host/run_resident_resnet.py \
    --plan out_pareto/lambda_${L}/tiled_plan \
    --samples out_pareto/lambda_${L}/test_samples_10.npz \
    --golden out_pareto/lambda_${L}/golden_frames.json \
    --frames 10 --rice-matrix --output out_pareto/verify_10f_lambda_${L}
done
```

### 4.2 50 MHz EGo1 实板验证状态与接续入口
- 本次归档执行时本地未物理接入 EGo1 开发板与 FT232H（`usbipd list` 无 `0403:6014` 设备），故尚未跑实板墙钟时间；所有大体积权重（`.pt`）与编译后 `tiled_plan/` 保存在 `PKUh100:/data/zzy/abi61_entropy_qat/out_pareto/`，其 SHA-256 校验清单已归档于 [`evidence/CHECKSUMS.sha256`](evidence/CHECKSUMS.sha256)。
- 接入 EGo1 并烧录冻结 50 MHz ABI 6.1 位流（`verification/fpga/results/2026-12-07-abi61/evidence/vivado/fpga_top.bit`）后，从 `PKUh100` 拉取 `lambda_0`、`lambda_0.4`、`lambda_0.8` 的 `tiled_plan/` + `test_samples_10.npz` + `golden_frames.json`，即可直接复用 `NpuBackend(..., rice='auto')` 与 `HybridRuntime(..., stage='s2', rice='auto')` 实测端到端板级传输耗时。
