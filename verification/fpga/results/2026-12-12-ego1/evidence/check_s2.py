"""Exercise the six-row split using a directed projection/conv/add block, no trained weights."""
import json,sys,hashlib
from pathlib import Path
import numpy as np
sys.path[:0]=[str(Path.cwd()),str(Path.cwd()/'software/host')]
from software.compiler import GraphIR,TensorDesc,NodeIR,compile_graph_to_plan,oracle_reference
from software.compiler.resident import HybridRuntime,SramMock
from software.compiler.runtime import encode_tensor_np
from nocpu_jtag import Npu,Op,create_transport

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

class CountingNpu(Npu):
    def load_model(self,*args,**kwargs):
        info=super().load_model(*args,**kwargs)
        self.trace.append(dict(payload_bytes=info['payload_bytes'],rice=info['rice_used']))
        return info
    def run_resident(self,writes=(),reads=(),timeout=10):
        self.trace[-1].update(write_bytes=sum(len(b) for _,b in writes),read_bytes=sum(n for _,n in reads))
        return super().run_resident(writes,reads,timeout)

def check():
    plan,frames=fixture()
    hw='--board' in sys.argv
    if hw:
        from pyftdi.ftdi import Ftdi
        Ftdi.PRODUCT_IDS={0x0403:{'232h':0x6014}}
        device,close=create_transport('mpsse',ftdi_url='ftdi://ftdi:232h:210512180081/1',tck_khz=1000,fast=True,sys_clk_mhz=50)
    else:
        device,close=SramMock(rice=True),lambda:None
    try:
        npu=CountingNpu(device)
        if hw: npu.command(Op.RESET)
        assert npu.features()&3==3
        result=dict(backend='ft232h_mpsse' if hw else 'sram_mock',seed=61212,rows=[])
        for rice in (False,'auto'):
            for split in (False,True):
                rt=HybridRuntime(npu,plan,mock=None if hw else device,rice=rice,split_downsample=split)
                names=[j.name for j in rt.jobs]
                assert ('s2_b0.ds.first' in names)==split and ('s2_b0.ds.rest' in names)==split
                for index,x in enumerate(frames):
                    npu.trace=[]
                    ref=oracle_reference(plan.graph,x)[plan.graph.output]
                    y,_=rt.run(x)
                    np.testing.assert_array_equal(y,ref)
                    packed=encode_tensor_np(y.ravel(),'u4')
                    assert len(packed)==4096 and np.any(y[5]) and np.any(y[6])
                    totals={k:sum(row[k] for row in npu.trace) for k in ('read_bytes','write_bytes','payload_bytes')}
                    assert (totals['write_bytes'],totals['read_bytes'])==((8192,4096) if split else (12288,8192))
                    print(rice,split,index,totals,'PASS',flush=True)
                    result['rows'].append(dict(rice=rice,split=split,frame=index,exact=True,checked_bytes=len(packed),
                        sha256=hashlib.sha256(packed).hexdigest(),jobs=names,trace=npu.trace,**totals))
        result['passed']=True
        Path(__file__).with_name('s2_'+result['backend']+'.json').write_text(json.dumps(result,indent=2)+'\n')
    finally: close()
if __name__=='__main__': check()
