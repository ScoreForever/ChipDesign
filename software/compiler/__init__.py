"""Generic ONNX Frontend + Weight-Stationary 3D Tiling Compiler for ABI 5.0 INT4 NPU."""
from .ir import GraphIR, NodeIR, TensorDesc, infer_tensors, oracle_reference, requant_np, wrap32_np
try:
    from .onnx_frontend import float_scale_to_q15, load_onnx_to_ir
except ImportError as _onnx_error:  # running compiled plans does not need onnx
    def _missing_onnx(*_args, _error=_onnx_error, **_kwargs):
        raise ImportError(f'ONNX frontend unavailable: {_error}')
    float_scale_to_q15 = load_onnx_to_ir = _missing_onnx
from .tiler import HostPostOp, ProgramGroup, TileCall, TiledPlan, compile_graph_to_plan
from .runtime import NpuBackend, ReferenceBackend, RtlBackend, TiledRuntime
from .verify import verify_plan

__all__ = [
    'TensorDesc',
    'NodeIR',
    'GraphIR',
    'infer_tensors',
    'oracle_reference',
    'requant_np',
    'wrap32_np',
    'float_scale_to_q15',
    'load_onnx_to_ir',
    'TileCall',
    'ProgramGroup',
    'HostPostOp',
    'TiledPlan',
    'compile_graph_to_plan',
    'ReferenceBackend',
    'NpuBackend',
    'RtlBackend',
    'TiledRuntime',
    'verify_plan',
]
