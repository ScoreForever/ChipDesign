from pathlib import Path
import sys,json,hashlib
sys.path.insert(0,'hardware/npu/scripts')
import run_program_regression as r
root=Path.cwd();source=root/'build/rtl2sim_full_regbase';out=root/'build/rtl2sim_retime_protocol';out.mkdir()
record=json.loads((source/'receipt.json').read_text());assert record['status']=='pass'
tops={'tb_npu_memories','tb_npu_shared_stress','tb_npu_forward_priority','tb_npu_activation_pressure'}
images=set();commands=[];hashes={}
for row in record['commands']:
 command=row['command'];selected=False
 if command[0]=='iverilog' and command[command.index('-s')+1] in tops:
  images.add(command[command.index('-o')+1]);selected=True
  command=[command[0],'-DNPU_USE_RA1SHD_MODEL','-DNPU_USE_RA1SHD_ACTIVATION',*[v for v in command[1:] if v!='-DCHIPDESIGN_FPGA_MEM'],'hardware/npu/tb/ra1shd_functional_model.sv']
 elif command[0]=='vvp' and command[1] in images:selected=True
 if not selected:continue
 command=[v.replace(str(source),str(out)) for v in command]
 log=Path(row['log'].replace(str(source),str(out)))
 for part in command:
  if part.endswith('.sv'):hashes[part]=hashlib.sha256((root/part).read_bytes()).hexdigest()
 r.run(command,log);commands.append(dict(command=command,log=str(log)))
negative=r.negative_tests(out,root/'build/rtl2sim_retime/cache_128_regbase/train/program.vvp')
assert hashes=={p:hashlib.sha256((root/p).read_bytes()).hexdigest() for p in hashes}
(out/'summary.json').write_text(json.dumps(dict(status='pass',memory='ra1shd',negative_tests=negative,commands=commands,sources_sha256=hashes),indent=2)+'\n')
print('ASIC_PROTOCOL_PASS',len(negative),flush=True)
