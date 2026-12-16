"""Four-keyword two-stage INT4/W2 example, using the official Speech Commands v2 splits."""
import argparse
import io
import json
from pathlib import Path
import sys
import tarfile
import wave

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'software'), str(ROOT / 'software/host')]
from preprocess import extract_feature

LABELS = ('yes', 'no', 'up', 'down')


def features(audio):
    mel = extract_feature(audio).reshape(10, 2, 16).mean(axis=1)
    return np.clip(np.rint(3 * (mel - mel.mean()) / max(mel.std(), 1e-5)), -8, 7).astype(np.int8).ravel()


def prepare(archive, cache):
    # Stream the archive once without extracting any member to the filesystem.
    rows, splits = {}, {}
    with tarfile.open(archive, 'r|gz', bufsize=1 << 20) as tar:
        for item in tar:
            name = item.name.removeprefix('./')
            if name in ('validation_list.txt', 'testing_list.txt'):
                splits[name] = set(tar.extractfile(item).read().decode().split())
            word = name.split('/')[0]
            if word not in LABELS or not name.endswith('.wav'):
                continue
            with wave.open(io.BytesIO(tar.extractfile(item).read())) as w:
                if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
                    raise ValueError(name)
                audio = np.frombuffer(w.readframes(w.getnframes()), '<i2').astype(np.float32) / 32768
            rows[name] = features(audio), LABELS.index(word)
    names = sorted(rows)
    split = [1 if n in splits['validation_list.txt'] else 2 if n in splits['testing_list.txt'] else 0
             for n in names]
    x, y = zip(*(rows[n] for n in names))
    np.savez_compressed(cache, x=x, y=y, split=split, names=names)


def forward(x, params):
    a, b, c, d = [np.rint(p) for p in params]
    # Q15 multiplier 0.5 with shifts -2 and -3, round-half-up as in the RTL.
    h = np.clip(np.floor((x @ a + 4) / 8), 0, 15)
    z = np.clip(np.floor((h @ c + 8) / 16), 0, 15)
    return h, z, h @ b, z @ d


def gradient(scores, y, scale=32):
    probs = np.exp((scores - scores.max(axis=1, keepdims=True)) / scale)
    probs /= probs.sum(axis=1, keepdims=True)
    probs[np.arange(len(y)), y] -= 1
    return probs / (scale * len(y))


def train(x, y, val_x, val_y, epochs, target):
    rng = np.random.default_rng(61)
    params = [rng.normal(0, scale, shape).astype(np.float32) for scale, shape in
              [(0.55, (160, 80)), (1., (80, 4)), (1.3, (80, 128)), (1., (128, 4))]]
    m, v = ([np.zeros_like(p) for p in params] for _ in range(2))
    best_score, step = -1, 0
    for epoch in range(epochs):
        order = rng.permutation(len(y))
        for start in range(0, len(y), 128):
            idx = order[start:start + 128]
            batch = x[idx]
            h, z, early, deep = forward(batch, params)
            # Straight-through gradients through the rounded weights and activations.
            de, dd = 0.25 * gradient(early, y[idx], 12), gradient(deep, y[idx])
            dz = (dd @ np.rint(params[3]).T) * ((z > 0) & (z < 15)) / 16
            dh = (de @ np.rint(params[1]).T + dz @ np.rint(params[2]).T) * ((h > 0) & (h < 15)) / 8
            step += 1
            for i, grad in enumerate((batch.T @ dh, h.T @ de, h.T @ dz, z.T @ dd)):
                m[i] = 0.9 * m[i] + 0.1 * grad
                v[i] = 0.999 * v[i] + 0.001 * grad**2
                lr = (0.009 if i < 2 else 0.035) * (1 - 0.9 * epoch / epochs)
                params[i] -= lr * (m[i] / (1 - 0.9**step)) / (np.sqrt(v[i] / (1 - 0.999**step)) + 1e-8)
                limit = 1 if i < 2 else 7
                np.clip(params[i], -limit, limit, out=params[i])
        _, _, early, deep = forward(val_x, params)
        confident = margins(early) >= np.quantile(margins(early), 1 - target)
        routed = np.where(confident[:, None], early, deep)
        score = np.mean(routed.argmax(1) == val_y) + np.mean(deep.argmax(1) == val_y)
        if score > best_score:
            best_score, best = score, [np.rint(p).astype(np.int32) for p in params]
    return best


def models(params, threshold):
    def fc(src, dst, i):
        return dict(op='FC', input=src, output=dst, channels=params[i].shape[1],
                    weight_dtype='t2' if i < 2 else 'i4', weights=params[i].T.tolist())

    def rq(src, dst, shift):
        return dict(op='Requant', input=src, output=dst, dtype='u4', multiplier=16384, shift=shift)

    first = dict(input=dict(name='audio', shape=[1, 1, 160], dtype='i4'),
                 nodes=[fc('audio', 'stem', 0), rq('stem', 'hidden', -2), fc('hidden', 'head', 1),
                        dict(op='Exit', input='head', output='decision', mode='margin', threshold=threshold)])
    second = dict(input=dict(name='hidden', shape=[1, 1, 80], dtype='u4'),
                  nodes=[fc('hidden', 'deep', 2), rq('deep', 'refined', -3), fc('refined', 'logits', 3)])
    return first, second


def margins(scores):
    top = np.sort(scores, axis=1)
    return top[:, -1] - top[:, -2]


def evaluate(x, y, params, threshold):
    _, _, early, deep = forward(x, params)
    take = margins(early) >= threshold
    result = np.where(take[:, None], early, deep)
    return dict(samples=len(y), exits=int(take.sum()), exit_rate=float(take.mean()),
                early_accuracy=float((early.argmax(1) == y).mean()),
                deep_accuracy=float((deep.argmax(1) == y).mean()),
                routed_accuracy=float((result.argmax(1) == y).mean()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, default=ROOT / 'data/downloads/speech_commands_v0.02.tar.gz')
    parser.add_argument('--output', type=Path, default=ROOT / 'build/two_stage')
    parser.add_argument('--target', type=float, default=0.85)
    parser.add_argument('--epochs', type=int, default=35)
    args = parser.parse_args()
    if not 0 < args.target < 1 or args.epochs < 1:
        parser.error('target must be in (0, 1), epochs must be positive')
    out = args.output
    out.mkdir(parents=True, exist_ok=True)
    cache = out / 'features.npz'
    if not cache.exists():
        prepare(args.archive, cache)
    with np.load(cache) as data:
        x, y, split = data['x'].astype(np.float32), data['y'], data['split']
    (xt, yt), (xv, yv), (xe, ye) = [(x[split == i], y[split == i]) for i in range(3)]
    params = train(xt, yt, xv, yv, args.epochs, args.target)
    # Choose an integer threshold on validation only. Ties exit together.
    scores = margins(forward(xv, params)[2]).astype(int)
    threshold = min([0, *np.unique(scores + 1).tolist()], key=lambda t: abs((scores >= t).mean() - args.target))
    first, second = models(params, threshold)
    report = dict(labels=LABELS, train_samples=len(yt), target=args.target, threshold=threshold,
                  validation=evaluate(xv, yv, params, threshold), test=evaluate(xe, ye, params, threshold))
    from two_stage import compile_stages
    pair = compile_stages(first, second)
    pair.shallow.save(out / 'stage1')
    pair.deep.save(out / 'stage2')
    print(json.dumps(report, indent=2))
    for name, value in [('stage1', first), ('stage2', second), ('metrics', report)]:
        (out / (name + '.json')).write_text(json.dumps(value) + '\n')


if __name__ == '__main__':
    main()
