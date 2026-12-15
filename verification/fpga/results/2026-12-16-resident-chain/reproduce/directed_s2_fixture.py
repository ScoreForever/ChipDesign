"""Exercise the six-row split using a directed projection/conv/add block, no trained weights."""
import numpy as np
from software.compiler import GraphIR,TensorDesc,NodeIR,compile_graph_to_plan,oracle_reference

def fixture():
    rng=np.random.default_rng(61212)
    nodes=[]
    def requant(name,shift,signed):
        nodes.append(NodeIR('Requant',[name+'_i32'],name,
            dict(multiplier=[24576]*32,shift=[shift]*32,clamp=[-8,7] if signed else [0,15],
                 dtype='i4' if signed else 'u4')))
    def conv(name,src,cin,k,stride,shift,signed):
        w=rng.integers(-2,3,32*k*k*cin).tolist()
        nodes.append(NodeIR('Conv',[src],name+'_i32',dict(channels=32,kernel=[k,k],
            stride=[stride]*2,pads=[k//2]*4,groups=1,weights=w,bias=rng.integers(-16,17,32).tolist()),name=name))
        requant(name,shift,signed)
    conv('s2_b0_ds','x',16,1,2,-3,True)
    conv('s2_b0_c1','x',16,3,2,-5,False)
    conv('s2_b0_c2','s2_b0_c1',32,3,1,-5,True)
    nodes.append(NodeIR('Add',['s2_b0_ds','s2_b0_c2'],'s2_b0_add_i32',dict(weights=[1,1]),name='s2_b0_add'))
    nodes.append(NodeIR('Requant',['s2_b0_add_i32'],'s2_b0_out',
                        dict(multiplier=[16384],shift=[1],clamp=[0,15],dtype='u4')))
    graph=GraphIR(TensorDesc('x',(32,32,16),'u4'),nodes,'s2_b0_out')
    boundary=np.zeros(graph.input.shape,dtype=np.int64)
    boundary[[10,11,12,13,14,30]]=rng.integers(1,16,(6,32,16))
    frames=[rng.integers(0,16,graph.input.shape),boundary,np.indices(graph.input.shape)[0]%16]
    return compile_graph_to_plan(graph),frames
