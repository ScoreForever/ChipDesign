from pathlib import Path
import re,json
rtl=Path('input/rtl/hardware/npu/rtl/npu_program_core.sv').read_text()
depths=re.findall(r'\blocalparam\s+LQ\s*=\s*(\d+)\s*;',rtl)
assert len(depths)==1 and 1<=int(depths[0])<=3
p=Path('candidate/core.py');source=p.read_text()
changed,count=re.subn(r'self\.lout\+self\.lqueue<\d+\b','self.lout+self.lqueue<'+depths[0],source)
assert count==1
p.write_text(changed)
print(json.dumps({'change':'request-credit depth','LQ':int(depths[0])}))
