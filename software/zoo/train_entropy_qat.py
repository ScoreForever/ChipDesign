#!/usr/bin/env python3
"""Entropy-aware (Rice-rate) QAT for INT4 ResNet-20 / CIFAR-10 -- weight-compression plan, phase B.

Fine-tunes the hardware-exact INT4/U4 QAT network of ``train_resnet.py`` with an extra rate term

    loss = 0.5*CE + 0.5*KL(teacher) + lambda * mean_bits

where mean_bits is the Rice code length per weight that the on-chip decoder (feature bit 1,
``software/host/rice_codec.py``) would actually receive. Per layer, k is chosen every epoch from
the hard INT4 weights with the exact cost; the code length (zz(v) >> k) + 1 + k is replaced by
the piecewise-linear surrogate zz(w)/2^k + 1 + k on the continuous w/s, so gradients reach both
the weights and the LSQ scales (a larger scale = smaller integers = fewer bits, more error).

For every lambda (lambda = 0 is the equally fine-tuned control) the run exports the network with
the existing pipeline and reports, without estimates:
  * full CIFAR-10 test accuracy of the exact integer graph (eval_graph_integer_gpu),
  * exact Rice weight bits from the exported integer weights,
  * exact link bytes: every compiled program image Rice-encoded (and decoded back for checking),
  * oracle == tiled reference bit-exactness on a few test frames.

Usage (GPU server, same environment as train_resnet.py):
  python software/zoo/train_entropy_qat.py \\
      --data-dir data/cifar10 --out-dir build/entropy_qat \\
      --fp32 build/resnet20/resnet20_fp32.pt --qat-init build/resnet20/resnet20_int4_qat.pt \\
      --lambdas 0 0.02 0.05 0.1 0.2 --epochs 30
Smoke test of the whole pipeline on CPU with random data (no dataset, no checkpoints):
  python software/zoo/train_entropy_qat.py --smoke --out-dir build/entropy_qat_smoke
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT, ROOT / 'software/host'):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import numpy as np  # noqa: E402
import torch  # noqa: E402
import torch.nn.functional as F  # noqa: E402
from torch.utils.data import DataLoader, Subset  # noqa: E402
from torchvision import datasets, transforms  # noqa: E402

import npu_program as abi  # noqa: E402
from nocpu_jtag import Npu  # noqa: E402
import rice_codec  # noqa: E402
from software.compiler import compile_graph_to_plan, oracle_reference, verify_plan  # noqa: E402
from software.compiler.resident import HybridRuntime, SramMock  # noqa: E402
from software.compiler.runtime import NpuBackend, TiledRuntime  # noqa: E402
from software.compiler.tiler import ProgramGroup  # noqa: E402
from software.zoo.train_resnet import (  # noqa: E402
    QConv2d, QLinear, QResNet, ResNet20FP32, _build_qat_optimizer, eval_graph_integer_gpu,
    eval_torch, export_qresnet_to_graph_and_onnx,
)

MODES = (0, 1, 2, 3, 4)            # 0 = RAW (4 bits), 1..4 = Rice k = 0..3, as in the encoder
HEADER_BITS = rice_codec.HEADER_BITS
# Exact code length per INT4 value (index v+8) and mode.
CODE_LEN = np.array([[rice_codec.code_length(v, m) for v in range(-8, 8)] for m in MODES], dtype=np.int64)


# ----------------------------------------------------------------------------- rate

def quant_layers(qnet):
    return [(n, m) for n, m in qnet.named_modules() if isinstance(m, (QConv2d, QLinear))]


def _scale(m) -> torch.Tensor:
    s = m.w_scale.abs().clamp(min=1e-6)
    return s.view(-1, 1, 1, 1) if isinstance(m, QConv2d) else s


@torch.no_grad()
def hard_ints(m) -> np.ndarray:
    """The INT4 weights the exporter writes (same rounding and clamp as the forward pass)."""
    return torch.clamp(torch.round(m.weight / _scale(m)), -8, 7).to(torch.int64).flatten().cpu().numpy()


def exact_bits(ints: np.ndarray, rice_only: bool = False) -> tuple[int, int]:
    """(best mode, bits without header) for one layer's INT4 weights. Reports use the encoder's
    choice (RAW included); the training surrogate needs the best Rice k even where RAW wins now."""
    hist = np.bincount(ints + 8, minlength=16)
    costs = CODE_LEN @ hist
    if rice_only:
        costs[0] = np.iinfo(np.int64).max
    i = int(np.argmin(costs))
    return MODES[i], int(costs[i])


def surrogate_bits(m, k: int, eps: float = 1e-3) -> torch.Tensor:
    """Differentiable stand-in for sum((zz(v) >> k) + 1 + k) over the layer."""
    w = torch.clamp(m.weight / _scale(m), -8.0, 7.0)
    mag = torch.sqrt(w * w + eps)
    zz = 2.0 * mag - (w < 0).to(w.dtype)          # zigzag: 2v (v>=0), 2|v|-1 (v<0)
    return (zz.clamp(min=0.0) / float(1 << k) + 1.0 + k).sum()


@torch.no_grad()
def rate_report(qnet) -> dict:
    layers, total_bits, total_w = [], 0, 0
    for name, m in quant_layers(qnet):
        ints = hard_ints(m)
        mode, bits = exact_bits(ints)
        hist = np.bincount(ints + 8, minlength=16) / ints.size
        ent = float(-(hist[hist > 0] * np.log2(hist[hist > 0])).sum())
        layers.append(dict(layer=name, n=int(ints.size), mode='raw' if mode == 0 else f'rice_k{mode - 1}', bits_per_weight=bits / ints.size,
                           entropy=ent, zero_frac=float((ints == 0).mean())))
        total_bits += bits + HEADER_BITS; total_w += ints.size
    return dict(weights=total_w, rice_bits=total_bits, raw_bits=4 * total_w,
                bits_per_weight=total_bits / total_w, ratio=4 * total_w / total_bits, layers=layers)


# ----------------------------------------------------------------------------- data / models

CIFAR_MEAN, CIFAR_STD = (0.4914, 0.4822, 0.4465), (0.2470, 0.2435, 0.2616)


def loaders(args):
    tf_train = transforms.Compose([transforms.RandomCrop(32, padding=4), transforms.RandomHorizontalFlip(),
                                   transforms.ToTensor(), transforms.Normalize(CIFAR_MEAN, CIFAR_STD)])
    tf_val = transforms.Compose([transforms.ToTensor(), transforms.Normalize(CIFAR_MEAN, CIFAR_STD)])
    if args.smoke:
        train_ds = datasets.FakeData(512, (3, 32, 32), 10, transform=tf_val)
        val_ds = datasets.FakeData(128, (3, 32, 32), 10, transform=tf_val, random_offset=1)
    else:
        train_ds = datasets.CIFAR10(str(args.data_dir), train=True, download=False, transform=tf_train)
        val_ds = datasets.CIFAR10(str(args.data_dir), train=False, download=False, transform=tf_val)
    nw = 0 if args.smoke else args.workers
    return (train_ds, val_ds,
            DataLoader(train_ds, batch_size=args.batch, shuffle=True, num_workers=nw, pin_memory=not args.smoke, drop_last=True),
            DataLoader(val_ds, batch_size=512, shuffle=False, num_workers=nw, pin_memory=not args.smoke))


def build(args, device, val_loader):
    fp = ResNet20FP32(num_classes=10)
    if args.fp32:
        fp.load_state_dict(torch.load(args.fp32, map_location='cpu'))
    elif not args.smoke:
        raise SystemExit('--fp32 teacher checkpoint required (train_resnet.py resnet20 writes resnet20_fp32.pt)')
    fp.eval()
    qnet = QResNet(copy.deepcopy(fp), has_maxpool=False)
    if args.qat_init:
        qnet.load_state_dict(torch.load(args.qat_init, map_location='cpu'))
    else:
        if not args.smoke:
            raise SystemExit('--qat-init checkpoint required (train_resnet.py resnet20 writes resnet20_int4_qat.pt)')
        with torch.no_grad():                  # calibrate activation scales once, as train_resnet does
            qnet.eval(); qnet(next(iter(val_loader))[0])
    return fp.to(device), qnet.to(device)


# ----------------------------------------------------------------------------- one lambda

def train_one(lam: float, args, device, data) -> dict:
    train_ds, val_ds, train_loader, val_loader = data
    out = args.out_dir / f'lambda_{lam:g}'
    out.mkdir(parents=True, exist_ok=True)
    torch.manual_seed(args.seed)
    teacher, qnet = build(args, device, val_loader)
    start = dict(fakequant_acc=eval_torch(qnet, val_loader, device)['top1_acc'], **rate_report(qnet))
    print(f'[lambda={lam:g}] start fakequant={start["fakequant_acc"]*100:.2f}% '
          f'bits/w={start["bits_per_weight"]:.3f}', flush=True)
    opt = _build_qat_optimizer(qnet, lr_weights=args.lr, lr_scales=args.lr / 10, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=args.epochs)
    layers = quant_layers(qnet)
    n_total = sum(m.weight.numel() for _, m in layers)
    history = []
    for epoch in range(1, args.epochs + 1):
        ks = {name: exact_bits(hard_ints(m), rice_only=True)[0] - 1 for name, m in layers}   # k fixed for this epoch
        qnet.train()
        seen = 0
        for imgs, labels in train_loader:
            imgs, labels = imgs.to(device, non_blocking=True), labels.to(device, non_blocking=True)
            opt.zero_grad(set_to_none=True)
            q_logits = qnet(imgs)
            with torch.no_grad():
                t_logits = teacher(imgs)
            T = 2.0
            kl = F.kl_div(F.log_softmax(q_logits / T, 1), F.softmax(t_logits / T, 1), reduction='batchmean') * T * T
            task = 0.5 * F.cross_entropy(q_logits, labels) + 0.5 * kl
            loss = task
            if lam > 0:
                rate = sum(surrogate_bits(m, ks[name]) for name, m in layers) / n_total
                loss = task + lam * rate
            loss.backward()
            torch.nn.utils.clip_grad_norm_(qnet.parameters(), 1.0)
            opt.step()
            seen += 1
            if args.max_steps and seen >= args.max_steps:
                break
        sched.step()
        if epoch % args.eval_every == 0 or epoch == args.epochs:
            rr = rate_report(qnet)
            acc = eval_torch(qnet, val_loader, device)['top1_acc']
            history.append(dict(epoch=epoch, fakequant_acc=acc, bits_per_weight=rr['bits_per_weight']))
            print(f'[lambda={lam:g}] epoch {epoch}/{args.epochs} fakequant={acc*100:.2f}% '
                  f'bits/w={rr["bits_per_weight"]:.3f} ratio={rr["ratio"]:.3f}x', flush=True)
    qnet.eval()
    torch.save(qnet.state_dict(), out / 'resnet20_int4_entropy_qat.pt')
    return evaluate_export(lam, qnet, out, device, val_ds, val_loader, start, history)


def _traffic_dict(stats: dict) -> dict:
    return dict(
        model_bytes=int(stats['model_bytes']),
        host_write_bytes=int(stats['host_write_bytes']),
        host_read_bytes=int(stats['host_read_bytes']),
        total_bytes=int(stats['model_bytes'] + stats['host_write_bytes'] + stats['host_read_bytes']),
        model_loads=int(stats['model_loads']),
        rice_model_loads=int(stats['rice_model_loads']),
        starts=int(stats['starts']),
        commands=int(stats['commands']),
    )


def measure_four_quadrants(graph, plan, val_ds, out: Path, n_golden: int = 10, n_quad: int = 2) -> dict:
    """Measure exact per-frame host traffic across (S0 baseline / S1 resident) x (Rice off / auto)
    through SramMock + Npu, verify 0-bit exactness vs oracle_reference, and save golden frames."""
    n = min(n_golden, len(val_ds))
    nq = min(n_quad, n)
    frames = []
    golden = []
    for idx in range(n):
        img, label = val_ds[idx]
        x_q = np.clip(np.rint(img.numpy().transpose(1, 2, 0) / graph.input.scale), -8, 7).astype(np.int64)
        ref = oracle_reference(graph, x_q)
        logits = np.asarray(ref[graph.output]).reshape(-1)
        frames.append(x_q)
        golden.append(dict(index=idx, label=int(label), pred=int(np.argmax(logits)), logits=[int(v) for v in logits]))
    np.savez_compressed(out / 'test_samples_10.npz', inputs=np.stack(frames, axis=0))
    (out / 'golden_frames.json').write_text(json.dumps(golden, indent=2) + '\n')

    quadrants = {}
    for rice_flag in (False, 'auto'):
        for mode in ('baseline', 'resident'):
            mock = SramMock(rice=bool(rice_flag))
            npu = Npu(mock)
            if mode == 'baseline':
                for s in plan.steps:
                    if isinstance(s, ProgramGroup):
                        mock.register_package(s.sub_model, s.package)
                rt = TiledRuntime(NpuBackend(npu, read_cycles=False, rice=rice_flag))
                run_fn = lambda f, _rt=rt: _rt.run(plan, f)[0]
            else:
                hy = HybridRuntime(npu, plan, stage='s2', mock=mock, rice=rice_flag)
                run_fn = lambda f, _hy=hy: _hy.run(f)[0]
            per_frame = []
            exact = 0
            for g, f in zip(golden[:nq], frames[:nq]):
                before = dict(mock.stats)
                got = np.asarray(run_fn(f)).reshape(-1)
                after = mock.stats
                per_frame.append({k: after[k] - before[k] for k in after})
                exact += int(got.tolist() == g['logits'])
            key = f'{"s1_resident" if mode == "resident" else "s0_baseline"}_{"rice" if rice_flag else "raw"}'
            quadrants[key] = dict(mode=mode, rice='auto' if rice_flag else 'off',
                                  frames=nq, bit_exact=exact, **_traffic_dict(per_frame[0]))
            if exact != nq:
                raise RuntimeError(f'Four-quadrant bit-exact mismatch in {key}: {exact}/{nq}')
    return quadrants


def evaluate_export(lam, qnet, out, device, val_ds, val_loader, start, history) -> dict:
    graph, _ = export_qresnet_to_graph_and_onnx(qnet, (32, 32, 3), out, 'resnet20')
    # exact Rice weight bits from the exported integer weights (what the chip receives)
    w_bits = w_n = 0
    for node in graph.nodes:
        if node.op in ('Conv', 'FC') and len(node.attrs.get('weights', [])) > 2:
            ints = np.asarray(node.attrs['weights'], dtype=np.int64)
            w_bits += exact_bits(ints)[1] + HEADER_BITS; w_n += ints.size
    plan = compile_graph_to_plan(graph, enable_fusion=True)
    plan.save(out / 'tiled_plan')
    raw = coded = 0
    for prog in sorted((out / 'tiled_plan' / 'programs').iterdir()):
        pkg = abi.Package.load(prog)
        words, st = rice_codec.encode_image(pkg.image, pkg.manifest['op_count'])
        if rice_codec.decode_stream(words, len(pkg.image)) != pkg.image:
            raise RuntimeError(f'Rice round trip failed for {prog.name}')
        raw += st['raw_bytes']; coded += st['stream_bytes']
    int_eval = eval_graph_integer_gpu(graph, val_loader, graph.input.scale, device)
    exact = []
    for idx in range(3):
        img, _ = val_ds[idx]
        x_q = np.clip(np.rint(img.numpy().transpose(1, 2, 0) / graph.input.scale), -8, 7).astype(np.int64)
        exact.append(bool(verify_plan(graph, plan, x_q)['oracle_vs_tiled_ref_exact']))
    quadrants = measure_four_quadrants(graph, plan, val_ds, out, n_golden=10, n_quad=1)
    s0_raw = quadrants['s0_baseline_raw']['total_bytes']
    s1_rice = quadrants['s1_resident_rice']['total_bytes']
    s1_raw = quadrants['s1_resident_raw']['total_bytes']
    four_quad_exact = all(q['bit_exact'] == q['frames'] for q in quadrants.values())
    rr = rate_report(qnet)
    summary = dict(
        lam=lam, integer_top1_acc=int_eval['top1_acc'], eval_samples=int_eval['samples'],
        fakequant_start_acc=start['fakequant_acc'], bits_per_weight_start=start['bits_per_weight'],
        weights=w_n, weight_rice_bits=w_bits, weight_bits_per_weight=w_bits / w_n, weight_ratio=4 * w_n / w_bits,
        image_raw_bytes=raw, image_rice_bytes=coded, image_ratio=raw / coded,
        s0_raw_frame_bytes=s0_raw, s1_raw_frame_bytes=s1_raw, s1_rice_frame_bytes=s1_rice,
        s1_rice_vs_s0_raw_ratio=s0_raw / s1_rice, s1_rice_vs_s1_raw_ratio=s1_raw / s1_rice,
        four_quadrants=quadrants, four_quad_exact=four_quad_exact,
        bit_exact_frames=exact, layers=rr['layers'], history=history,
    )
    (out / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(f'[lambda={lam:g}] INTEGER top1={int_eval["top1_acc"]*100:.2f}% ({int_eval["samples"]} imgs)  '
          f'weights {w_bits/w_n:.3f} bit/w ({4*w_n/w_bits:.3f}x)  images {raw} -> {coded} B ({raw/coded:.3f}x)  '
          f'S0->S1+Rice {s0_raw:,} -> {s1_rice:,} B ({s0_raw/s1_rice:.3f}x)  4-quad={four_quad_exact}', flush=True)
    return summary


def write_pareto(results: list[dict], out_dir: Path, smoke: bool) -> None:
    by_lam = {r['lam']: r for r in results}
    rows = sorted(by_lam.values(), key=lambda r: r['lam'])
    (out_dir / 'pareto.json').write_text(json.dumps(
        [{k: v for k, v in r.items() if k not in ('layers', 'history')} for r in rows], indent=2) + '\n')
    base = next((r for r in rows if r['lam'] == 0), None)
    lines = ['# Entropy-aware QAT Pareto (ResNet-20 INT4, CIFAR-10)', '',
             '> SMOKE RUN on random data: numbers are meaningless, only the pipeline is checked.' if smoke else
             f'Integer-exact accuracy on {rows[0]["eval_samples"]} test images; bytes are exact Rice streams and SramMock S0/S1 frame totals.',
             '',
             '| lambda | integer top-1 | Δ vs λ=0 | weight bit/w | weight ratio | image bytes (raw → Rice) | image ratio | S0→S1+Rice frame bytes | S0/S1+Rice | 4-quad exact |',
             '|---:|---:|---:|---:|---:|---|---:|---|---:|---|']
    for r in rows:
        d = f'{(r["integer_top1_acc"] - base["integer_top1_acc"]) * 100:+.2f} pp' if base else '—'
        s0_b = r.get('s0_raw_frame_bytes')
        s1_b = r.get('s1_rice_frame_bytes')
        s_str = f'{s0_b:,} → {s1_b:,}' if s0_b and s1_b else '—'
        s_rat = f'{r["s1_rice_vs_s0_raw_ratio"]:.3f}×' if r.get('s1_rice_vs_s0_raw_ratio') else '—'
        q_ok = bool(r.get('four_quad_exact', all(r['bit_exact_frames'])))
        lines.append(f'| {r["lam"]:g} | {r["integer_top1_acc"]*100:.2f}% | {d} | {r["weight_bits_per_weight"]:.3f} | '
                     f'{r["weight_ratio"]:.3f}× | {r["image_raw_bytes"]:,} → {r["image_rice_bytes"]:,} | '
                     f'{r["image_ratio"]:.3f}× | {s_str} | {s_rat} | {q_ok} |')
    (out_dir / 'PARETO.md').write_text('\n'.join(lines) + '\n')
    print('\n'.join(lines), flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--data-dir', type=Path)
    ap.add_argument('--out-dir', type=Path, required=True)
    ap.add_argument('--fp32', type=Path, help='FP32 teacher state_dict (resnet20_fp32.pt)')
    ap.add_argument('--qat-init', type=Path, help='INT4 QAT state_dict to fine-tune (resnet20_int4_qat.pt)')
    ap.add_argument('--lambdas', type=float, nargs='+', default=[0.0, 0.02, 0.05, 0.1, 0.2])
    ap.add_argument('--epochs', type=int, default=30)
    ap.add_argument('--eval-every', type=int, default=5)
    ap.add_argument('--lr', type=float, default=1e-4)
    ap.add_argument('--batch', type=int, default=256)
    ap.add_argument('--workers', type=int, default=4)
    ap.add_argument('--seed', type=int, default=0)
    ap.add_argument('--max-steps', type=int, default=0, help='cap steps per epoch (debug)')
    ap.add_argument('--resume', action='store_true', help='skip lambdas with existing summary.json and merge all into PARETO.md')
    ap.add_argument('--smoke', action='store_true', help='random data, random init, 1 epoch, 2 lambdas, CPU ok')
    args = ap.parse_args()
    if args.smoke:
        args.lambdas = [0.0, 0.5]; args.epochs = 1; args.eval_every = 1; args.max_steps = args.max_steps or 4; args.batch = 64
    elif not args.data_dir:
        ap.error('--data-dir is required (CIFAR-10 in torchvision layout)')
    args.out_dir = args.out_dir.resolve(); args.out_dir.mkdir(parents=True, exist_ok=True)
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    t0 = time.time()
    data = loaders(args)
    results = []
    if args.resume:
        for sp in sorted(args.out_dir.glob('lambda_*/summary.json')):
            results.append(json.loads(sp.read_text()))
    done_lams = {r['lam'] for r in results}
    for lam in args.lambdas:
        if args.resume and lam in done_lams:
            print(f'[lambda={lam:g}] resuming: using existing summary.json', flush=True)
            continue
        results.append(train_one(lam, args, device, data))
        write_pareto(results, args.out_dir, args.smoke)    # partial table survives an interrupted sweep
    if results:
        write_pareto(results, args.out_dir, args.smoke)
    print(f'done in {time.time() - t0:.0f} s', flush=True)


if __name__ == '__main__':
    main()
