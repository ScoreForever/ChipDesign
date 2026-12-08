"""Run the existing physical-pin Fast-Stream test on a physical SDF export."""
import fcntl
import gzip
import json
from pathlib import Path
import re
import sys

source, candidate, lock_path, corner = map(str, sys.argv[1:])
source, candidate, lock_path = map(lambda p: Path(p).resolve(), (source, candidate, lock_path))
optimize = source / 'hardware/asic/optimize'
sys.path.insert(0, str(optimize))
import flow
import postlayout

export, control = {'tt25': ('my_soc_top.sdf.gz', 'TYPICAL'),
                   'ss125': ('my_soc_top_ss125_max.sdf.gz', 'MAXIMUM'),
                   'ffm40': ('my_soc_top_ffm40_min.sdf.gz', 'MINIMUM')}[corner]
artifacts = candidate/'lab4_exports'
sdf_source = artifacts/export
netlist = candidate/'outputs/simulation.v'
original_bench = source/'hardware/npu/tb/tb_jtag_stream.sv'
bench_text = original_bench.read_text()
old_tick = '#40; tck = 0; #100; q = tdo; tck = 1; #60;'
new_tick = '#250; tck = 0; #500; q = tdo; tck = 1; #250;'
if bench_text.count(old_tick) != 1:
    raise RuntimeError('Expected one original JTAG testbench period')
bench_text = bench_text.replace(old_tick, new_tick)
bench_text = bench_text.replace('5 MHz TCK (200 ns period, 10x slower than 50 MHz core -> realistic FT232H speed)', '1 MHz TCK, matching the ASIC timing case')
bench_text = bench_text.replace('endmodule', '    initial begin #100000000; $fatal(1, "Fast-Stream timeout"); end\nendmodule')
bench_text = bench_text.replace('module tb_jtag_stream;', 'module tb_fullchip;')
bench_text = bench_text.replace('if (rx[71])', "if (rx[71:70] === 2'b10)")
bench_text = bench_text.replace('if (st[5])', "if (st[5] !== 1'b0)")
bench_text = bench_text.replace('if (st[4:0] != 0)', "if (st[4:0] !== 5'd0)")
bench = Path('tb_jtag_stream.sv')
bench.write_text(bench_text)
models = [Path(flow.libraries()[key]) for key in ('std_verilog','io_verilog','macro_verilog')]
with gzip.open(sdf_source, 'rt') as fh:
    fixed, normalized = postlayout.sram_clk_q_noedge(fh.read(), models[-1].read_text(errors='replace'))
Path('faststream.sdf').write_text(fixed)
del fixed
paths = postlayout.cdc_capture_paths(netlist.read_text())
Path('cdc.tfile').write_text(''.join(f'PATH tb_fullchip.dut.{name}  -tcheck\n' for name in paths))
Path('sdf.cmd').write_text(f'SDF_FILE = "faststream.sdf",\nSCOPE = tb_fullchip.dut,\nLOG_FILE = "sdf_annotation.log",\nMTM_CONTROL = "{control}";\n')
command = ['xrun','-64bit','-sv','-timescale','1ns/1ps','-access','+rwc','-top','tb_fullchip',
           '-sdf_cmd_file','sdf.cmd','-tfile','cdc.tfile','+define+NTC','+define+RECREM','+neg_tchk',
           '-ignr_warnmax','SDFNEP','-ignr_warnmax','SDFNET','-ignr_warnmax','SDFNDP',
           '-sdfstats','sdf_stats.log', *models, netlist, bench, '-l','simulation.log']
marker = 'PASS JTAG STREAM_WRITE (IR=15h) & STREAM_READ (IR=16h):'
with lock_path.open('a') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    result = flow.launch(command, Path.cwd(), marker, timeout=1800)
result, pad_conflicts = postlayout.accept_time0_pad_conflicts(result)
sim = Path('simulation.log').read_text(errors='replace')
ann = re.search(r'Annotation completed with (\d+) Errors and (\d+) Warnings', sim)
stats = {}
for field,label in (('path_delays','Pathdelays'), ('timing_checks','Tchecks')):
    ans = re.search(r'No\. of ' + label + r'\s*=\s*(\d+)\s+No\. of Disabled ' + label +
                    r'\s*=\s*(\d+)\s+Annotated\s*=\s*([\d.]+)%\s*\((\d+)/(\d+)\)', sim)
    if ans:
        stats[field] = dict(disabled=int(ans[2]), annotated=int(ans[4]), enabled=int(ans[5]), percent=float(ans[3]))
good_annotation = len(stats) == 2 and all(v['annotated'] > 0 for v in stats.values())
annotation = Path('sdf_annotation.log').read_text(errors='replace')
good_scope = bool(re.search(r'Backannotation scope:\s*tb_fullchip\.dut\s*$', annotation, re.M) and
                  re.search(r'MTM control:\s*' + control + r'\s*$', annotation, re.M))

ifnone = postlayout.ifnone_arcs('\n'.join(path.read_text(errors='replace') for path in models))
sram_ok = postlayout.sram_period_ok(models[-1].read_text(errors='replace'))
classifications = [postlayout.classify(Path(log).read_text(errors='replace'), ifnone, sram_ok)
                   for log in ('sdf_annotation.log', 'simulation.log', 'console.log')]
clean = all(ok for ok, _ in classifications)
data = {
    'candidate': candidate.name, 'corner': corner, 'mtm_control': control, 'tck_mhz': 1,
    'sdf_sha256': flow.digest(sdf_source), 'netlist_sha256': flow.digest(netlist),
    'testbench_sha256': flow.digest(bench), 'normalized_sram_clock_to_q_arcs': normalized,
    'disabled_cdc_paths': len(paths), 'accepted_time0_pad_conflicts': pad_conflicts,
    'annotation_errors': int(ann[1]) if ann else None, 'positive_annotation': good_annotation,
    'annotation_statistics': stats, 'verified_scope_and_mtm': good_scope,
    'diagnostics_clean': clean,
    'passed': clean and good_scope and good_annotation and result['status'] == 'complete' and marker + ' 64/64 words' in sim and bool(ann and int(ann[1]) == 0),
}
Path('result.json').write_text(json.dumps(data, indent=2)+'\n')
raise SystemExit(0 if data['passed'] else 1)
