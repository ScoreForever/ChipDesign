from pathlib import Path
import sys,json,hashlib
sys.path.insert(0,'hardware/npu/scripts')
import run_program_regression as regression
root=Path.cwd();out=root/'build/rtl2sim_asic_memory_stress_v2';out.mkdir();reports=[]
tops={'tb_npu_memories','tb_npu_shared_stress','tb_npu_forward_priority','tb_npu_activation_pressure'}
for label in ('slot_reuse','cache_128','cache_256'):
 original=root/('build/rtl2sim_full_'+label);folder=out/label;folder.mkdir()
 receipt=json.loads((original/'receipt.json').read_text());assert receipt['status']=='pass'
 images=set();commands=[];paths={}
 for row in receipt['commands']:
  command=row['command'];selected=False
  if command[0]=='iverilog' and command[command.index('-s')+1] in tops:
   images.add(command[command.index('-o')+1]);selected=True
   command=[command[0],'-DNPU_USE_RA1SHD_MODEL','-DNPU_USE_RA1SHD_ACTIVATION',
       *[v for v in command[1:] if v!='-DCHIPDESIGN_FPGA_MEM'],'hardware/npu/tb/ra1shd_functional_model.sv']
  elif command[0]=='vvp' and command[1] in images:selected=True
  if not selected:continue
  command=[part.replace(str(original),str(folder)) for part in command]
  log=Path(row['log'].replace(str(original),str(folder)))
  for part in command:
   if part.endswith('.sv'):
    path=root/part;paths[str(path)]=hashlib.sha256(path.read_bytes()).hexdigest()
  regression.run(command,log);commands.append(dict(command=command,log=str(log)))
 assert len(images)==4
 assert paths=={p:hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in paths}
 report=dict(status='pass',feature=label,memory='ra1shd',source_sha256=paths,commands=commands)
 (folder/'summary.json').write_text(json.dumps(report,indent=2)+'\n');reports.append(report)
 print('ASIC_MEMORY_PASS',label,len(commands),flush=True)
(out/'summary.json').write_text(json.dumps(dict(status='pass',features=reports),indent=2)+'\n')
