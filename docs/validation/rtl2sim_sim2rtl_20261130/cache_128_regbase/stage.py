from pathlib import Path
import json,shutil,sys,difflib
sys.path.insert(0,'hardware/npu/scripts')
from rtl2sim_features import replace_once
root=Path.cwd();out=root/'build/rtl2sim_retime/cache_128_regbase';out.mkdir(parents=True)
prior=root/'build/rtl2sim_sim2rtl_pilots_v1/cache_128'
shutil.copyfile(prior/'npu_activation_store.sv',out/'npu_activation_store.sv')
shutil.copytree(prior/'npu_cycles',out/'npu_cycles',ignore=shutil.ignore_patterns('__pycache__'))
original=(root/'hardware/npu/rtl/npu_model_store.sv').read_text()
shared=original.replace('`ifdef CHIPDESIGN_FPGA_MEM','`ifdef NPU_RTL2SIM_REGISTER_BASE',1)
shared='`define NPU_RTL2SIM_REGISTER_BASE\n`define NPU_RTL2SIM_BASE_DEBUG\n'+shared
counter='''
 // Counts configuration settling, independent of workload traffic.
 reg [31:0] rtl2sim_base_updates;
 always @(posedge clk) begin
  if(rst)rtl2sim_base_updates<=0;
  else if(!base_ready)rtl2sim_base_updates<=rtl2sim_base_updates+1'b1;
 end
'''
pos=shared.rfind('endmodule');shared=shared[:pos]+counter+shared[pos:]
(out/'npu_model_store.sv').write_text(shared)
(out/'shared.patch').write_text(''.join(difflib.unified_diff(original.splitlines(True),shared.splitlines(True),fromfile='baseline',tofile='registered_base')))
p=out/'npu_cycles/memory.py';s=p.read_text()
s=replace_once(s,'self.model_bytes_q = self.model_base_q = 0','self.model_bytes_q = self.model_base_q = 0\n        self.base_updates=0')
s=replace_once(s,'base_ready = (self.base_valid and self.model_bytes_q == i.model_bytes) if fpga else True','base_ready = self.base_valid and self.model_bytes_q == i.model_bytes')
s=replace_once(s,'base = self.model_base_q if fpga else ((16384-i.model_bytes) << 1) & 65535','base = self.model_base_q')
s=replace_once(s,'self.model_dirty=self.base_valid=self.model_response=False','self.model_dirty=self.base_valid=self.model_response=False\n            self.base_updates=0')
s=replace_once(s,'if i.model_write and core[\'write_ready\'] and base_ready:','self.base_updates+=int(not base_ready)\n            if i.model_write and core[\'write_ready\'] and base_ready:')
p.write_text(s)
p=out/'npu_cycles/core.py';s=p.read_text()
s=replace_once(s,'core.memory.store.cache_stats)),performance=','core.memory.store.cache_stats),base_updates=core.memory.base_updates),performance=')
p.write_text(s)
(out/'decision.json').write_text(json.dumps(dict(status='KEEP',parent='cache_128',repair_budget=1,
 reason='original frequency-adjusted throughput loses 1.65%; test registered model base on the reported model_bytes-to-response path',
 production_rtl_changed=False),indent=2)+'\n')
print(out)
