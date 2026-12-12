"""Compare all published model golden vectors with raw and Rice-auto loading."""
import sys, json, hashlib, time
from pathlib import Path
from pyftdi.ftdi import Ftdi
Ftdi.PRODUCT_IDS={0x0403:{'232h':0x6014}}
sys.path.insert(0,str(Path.cwd()/'software/host'))
from run_fpga_final_bench import MODELS,load_zoo_model,create_transport,Npu,Op
out=Path(__file__).resolve().parent
transport,close=create_transport('mpsse',ftdi_url='ftdi://ftdi:232h:210512180081/1',tck_khz=1000,fast=True,sys_clk_mhz=50)
try:
    npu=Npu(transport)
    npu.command(Op.RESET)
    rows=[]
    result=dict(tck_hz=transport.frequency,core_hz=transport.sys_clk_hz,features=npu.features(),rows=rows,passed=False)
    assert result['features'] & 3 == 3
    for i,name in enumerate(MODELS):
        pkg,_,gold=load_zoo_model(name)
        assert len(gold['frames'])==16
        for rice in ([False,'auto'] if i%2==0 else ['auto',False]):
            t=time.perf_counter()
            load=npu.load_model(pkg,rice=rice)
            load_ms=1e3*(time.perf_counter()-t)
            frames=[]
            for f in gold['frames']:
                actual=npu.infer_values(f['input'])
                assert list(actual)==list(f['output']), (name,rice,f['index'],actual)
                frames.append(dict(index=f['index'],exact=True))
            rows.append(dict(model=name,rice=rice,load_ms=load_ms,**load,frames=frames))
            print(name,rice,load['rice_used'],load['payload_bytes'],len(frames),flush=True)
    result['passed']=True
finally:
    close()
    if 'result' in locals():
        (out/'rice_matrix.json').write_text(json.dumps(result,indent=2)+'\n')
