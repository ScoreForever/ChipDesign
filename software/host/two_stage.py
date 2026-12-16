"""Dual-SRAM margin exit. Only a miss sends the second program over JTAG."""
from __future__ import annotations

from dataclasses import dataclass

from npu_program import Package, analyze, compile_model, decode_tensor, wrap32

STAGE = 0x88
STAGE_SIGNATURE = 0x53540101
RESTORE = 1 << 31
SHARED_BYTES = 16384


@dataclass(frozen=True)
class StagePair:
    shallow: Package
    deep: Package
    threshold: int
    exit_id: int


def compile_stages(first, second):
    """The name of the second input identifies the feature to keep in the first graph."""
    if first.get('resident') or second.get('resident'):
        raise ValueError('the two-stage path requires one input per graph')
    tensors, nodes = analyze(first)
    deep_tensors, deep_nodes = analyze(second)
    decision = nodes[-1]
    if ([n['op'] for n in nodes + deep_nodes].count('Exit') != 1 or
            decision['op'] != 'Exit' or decision['exit_mode'] != 0 or decision['target_pc'] is not None):
        raise ValueError('require one terminal margin Exit in Stage-1')
    name = second['input']['name']
    if name not in {n['output'] for n in nodes[:-1]} or tensors[name] != deep_tensors[name]:
        raise ValueError('handoff must match a Stage-1 intermediate by name, shape and dtype')
    if tensors[name].dtype not in ('i4', 'u4') or name == decision['input']:
        raise ValueError('handoff must be a packed feature distinct from shallow logits')
    if tensors[decision['output']] != deep_tensors[deep_nodes[-1]['output']]:
        raise ValueError('stage classifiers must have the same shape and dtype')

    shallow = compile_model(first, placement={first['input']['name']: 0}, persist=[name])
    if name not in shallow.manifest['tensors']:
        raise ValueError('handoff was fused away; expose the feature at a group boundary')
    base = shallow.manifest['tensors'][name]['base']
    deep = compile_model(second, placement={name: base})
    # Both images live at the top during the miss. Validation writes scratch
    # BEFORE input commit, so it must fit too. Pinned input keeps scratch off it.
    limit = SHARED_BYTES - len(shallow.image) - len(deep.image)
    m = deep.manifest
    if max(m['activation_peak'], m['scratch_base'] + 4 * (m['op_count'] + 1)) > limit:
        raise ValueError('Stage-2 feature, scratch or activations overlap the two model images')
    return StagePair(shallow, deep, decision['threshold'], decision['exit_id'])


@dataclass(frozen=True)
class Decision:
    output: bytes
    early: bool
    margin: int
    model_payload_bytes: int


class TwoStage:
    """Exclusive Npu session. A failed transaction requires a fresh installation."""

    def __init__(self, npu, pair: StagePair):
        if npu.features() & 3 != 3 or npu.read(STAGE) != STAGE_SIGNATURE:
            raise RuntimeError('requires staged dual-SRAM RTL with resident activation and Rice support')
        if getattr(npu.transport, 'supports_pipeline_rpc', False) and not getattr(npu.transport, 'supports_image_addr', False):
            raise RuntimeError('transport cannot select the Rice window')
        self.npu, self.pair = npu, pair
        # Check and encode once, before any transaction. Keep only host-side
        # metadata and the coded deep image. No second on-chip directory.
        size = len(pair.shallow.image)
        self.restore_config = npu._model_config(pair.shallow) + [(STAGE, RESTORE | size)]
        self.deep_config = npu._model_config(pair.deep) + [(STAGE, size)]
        self.addr, self.words, _, _ = npu._model_stream(pair.deep, True, True)
        self.install = npu.load_model(pair.shallow)
        self.active = npu.manifest

    def infer(self, frame, timeout=10):
        npu = self.npu
        if self.active is None or self.active is not getattr(npu, 'manifest', None):
            raise RuntimeError('staged model invalidated; reinstall before inference')
        if len(frame) != self.active['input_bytes']:
            raise ValueError('wrong Stage-1 input length')
        self.active = None
        logits, status = npu.infer(frame, timeout, with_exit=True)
        # ACK preserves EXIT_STATUS until the next validation or run. On a
        # miss EXIT_MARGIN is not latched, so derive the diagnostic margin
        # from the terminal head and cross-check the hardware decision.
        m = self.pair.shallow.manifest
        scores = decode_tensor(logits, m['output_dtype'], m['output_elements'])
        best, runner_up = sorted(scores, reverse=True)[:2]
        margin = wrap32(best - runner_up)
        expected = (1 << 31 | self.pair.exit_id << 16 | (m['op_count'] - 1) << 8 |
                    scores.index(best)) if margin >= self.pair.threshold else 0
        if status != expected:
            raise RuntimeError('Stage-1 EXIT_STATUS disagrees with logits or compiled threshold')
        if status >> 31:
            self.active = npu.manifest
            return Decision(logits, True, margin, 0)

        deep = self.pair.deep.manifest
        npu._commit_image(deep, self.deep_config, self.addr, self.words)
        # Zero-length HOST_SPAN: no feature readback and no re-upload.
        output, = npu.run_resident(reads=[(deep['output_base'], deep['output_bytes'])],
                                   timeout=timeout, sequenced=getattr(npu.transport, 'fast', False))
        npu._commit_image(m, self.restore_config, 0x10000, ())
        self.active = npu.manifest
        return Decision(output, False, margin, 4 * len(self.words))
