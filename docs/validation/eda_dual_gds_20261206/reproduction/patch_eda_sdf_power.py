#!/usr/bin/env python3
"""Apply EDA harness-only compatibility updates to either pinned course snapshot."""
from pathlib import Path
import sys


def replace_once(path, old, new):
    source = path.read_text()
    if source.count(old) != 1:
        raise RuntimeError(f'Expected one patch anchor in {path}: {old!r}')
    path.write_text(source.replace(old, new, 1), encoding='utf-8')


def main(root):
    opt = root / 'hardware/asic/optimize'
    week = root / 'hardware/asic/week3'
    for bench in (opt / 'tb_fullchip.sv', week / 'tb_fullchip_power.sv'):
        replace_once(bench, ' reg [4:0] expected_error;',
                     ' reg [4:0] expected_error;\n reg [31:0] expected_abi;')
        replace_once(bench, ' if(!$value$plusargs("TRACE=%s",trace_path))$fatal(1,"TRACE required");',
                     ' if(!$value$plusargs("TRACE=%s",trace_path))$fatal(1,"TRACE required");\n'
                     ' if(!$value$plusargs("ABI=%h",expected_abi))$fatal(1,"Expected wire ABI required");')
        replace_once(bench, '// Physical reset must restore the ABI 5.0 version register and clear IRQ.',
                     '// Physical reset must restore the wire ABI version register and clear IRQ.')
        replace_once(bench, ' if(value!==32\'h00050000 || irq!==0)$fatal(1,"Reset recovery failed");',
                     ' if(value!==expected_abi || irq!==0)\n'
                     '   $fatal(1,"Reset recovery failed: ABI=%h expected=%h IRQ=%b",value,expected_abi,irq);')
    replace_once(opt / 'tb_fullchip.sv', " else if(op=='hf2);",
                 " else if(op=='hf2)$display(\"PNR_OPT_CHECKPOINT stage=%0d commands=%0d bursts=%0d\",data,commands,bursts);")

    tracegen = opt / 'make_trace.py'
    replace_once(tracegen, 'from nocpu_jtag import Npu\n', '''from nocpu_jtag import Npu
from test_abi6_early_exit import cmd_line, write_load_model, write_run_input

def mixed_precision_exit_rows():
    model = {
        'input': {'name': 'x', 'shape': [1, 1, 8], 'dtype': 'i4'},
        'nodes': [
            {'op': 'FC', 'input': 'x', 'output': 'early', 'channels': 4, 'weight_dtype': 't2',
             'weights': [[int(j // 2 == i) for j in range(8)] for i in range(4)], 'bias': [0] * 4},
            {'op': 'Exit', 'input': 'early', 'output': 'checked', 'mode': 'margin', 'threshold': 8, 'exit_id': 1},
            {'op': 'FC', 'input': 'x', 'output': 'out', 'channels': 4, 'weight_dtype': 's2',
             'weights': [[2 if i == j else -1 for j in range(8)] for i in range(4)], 'bias': [1, -2, 3, -4]},
        ],
    }
    package = compile_model(model)
    lines = [cmd_line(1, 0x0c, mask=0xff, value=0xff)]
    write_load_model(lines, package)
    lines.append(cmd_line(4))
    for frame, taken in (([5, 5, 0, 0, 0, 0, 0, 0], True), ([2, 1, 2, 0, 0, 0, 0, 0], False)):
        ref = reference(model, frame)
        assert ref['__exit__']['taken'] is taken
        write_run_input(lines, package, frame, ref['out'], ref['__exit__'])
    return [line.strip() for line in lines]

def rice_resident_rows():
    from test_resident_activations import ChainRecorder

    input_shape = [1, 1, 8]
    frame = [-3, 2, 6, -1, 0, 4, 3, -6]
    first = {'input': {'name': 'x', 'shape': input_shape, 'dtype': 'i4'},
             'nodes': [{'op': 'ReLU', 'input': 'x', 'output': 'resident'}]}
    weights = [[1 if j // 2 == i else 0 for j in range(8)] for i in range(4)]
    second = {'input': {'name': 'resident', 'shape': input_shape, 'dtype': 'i4'},
              'nodes': [{'op': 'FC', 'input': 'resident', 'output': 'out', 'channels': 4,
                         'weight_dtype': 't2', 'weights': weights, 'bias': [1, -2, 3, -4]}]}
    packages = [compile_model(first, placement={'x': 0, 'resident': 128}, scratch_base=512),
                compile_model(second, placement={'resident': 128, 'out': 256}, scratch_base=512)]
    rec = ChainRecorder()
    host = Npu(rec)
    assert host.features() & 3 == 3
    assert host.load_model(packages[0], rice=True)['rice_used']
    host.run_resident(writes=[(0, encoded(frame, 'i4'))])
    assert host.load_model(packages[1], rice=True)['rice_used']
    output = encoded(reference(second, reference(first, frame)['resident'])['out'], 'i32')
    rec.memory.update({256 + at: byte for at, byte in enumerate(output)})
    assert host.run_resident(reads=[(256, len(output))]) == [output]
    return rec.rows
''')
    replace_once(tracegen, '    host.load_model(package)\n',
                 "    if hasattr(host, 'features'):\n        host.load_model(package,rice=False)\n    else:\n        host.load_model(package)\n")
    replace_once(tracegen, "    recorder.rows+=['09 0 0 0 0 0',f'01 0 0 0 ffffffff {ABI:08x}']\n",
                 "    recorder.rows.extend(['f2 0 1 0 0 0', '09 0 0 0 0 0'])\n"
                 '    if cols == 8:\n'
                 '        recorder.rows.extend(mixed_precision_exit_rows())\n'
                 "        recorder.rows.append('f2 0 2 0 0 0')\n"
                 "        if hasattr(Npu, 'run_resident'):\n"
                 "            recorder.rows.append('09 0 0 0 0 0')\n"
                 '            recorder.rows.extend(rice_resident_rows())\n'
                 "            recorder.rows.append('f2 0 3 0 0 0')\n"
                 "    recorder.rows+=['09 0 0 0 0 0',f'01 0 0 0 ffffffff {ABI:08x}']\n")

    runner = week / 'run_mmmc_tapeout_1980.py'
    replace_once(runner, 'import postlayout  # noqa: E402\n',
                 'import postlayout  # noqa: E402\n'
                 'sys.path.insert(0, str(HERE.parents[2] / "software/host"))\n'
                 'from npu_program import ABI  # noqa: E402\n')
    replace_once(runner, 'def run_dual_corner_sdf(pnr_dir: Path, libs: dict, *, array_cols: int = 8) -> dict:',
                 'def run_dual_corner_sdf(pnr_dir: Path, libs: dict, *, array_cols: int = 8, extra_trace: Path | None = None) -> dict:')
    replace_once(runner, "    results = {}\n    for label, sdf_gz, mtm in corners:\n        if not sdf_gz.is_file():\n            sdf_gz = pnr_dir / 'outputs' / 'routed.sdf.gz'\n",
                 "    for label, sdf_gz, _ in corners:\n"
                 "        if not sdf_gz.is_file():\n"
                 "            raise FileNotFoundError(f'Missing exact {label} SDF: {sdf_gz}')\n"
                 "    results = {}\n    for label, sdf_gz, mtm in corners:\n")
    replace_once(runner, "        (out / 'cdc.tfile').write_text(",
                 "        if extra_trace is not None:\n"
                 "            rows = extra_trace.read_text().splitlines()\n"
                 "            if not rows or any(not re.fullmatch(r'[0-9a-fA-F]+(?:\\s+[0-9a-fA-F]+){5}', row.strip()) for row in rows):\n"
                 "                raise ValueError(f'Malformed extra trace: {extra_trace}')\n"
                 "            with (out / 'commands.txt').open('a') as handle:\n"
                 "                handle.write('\\n'.join(rows) + '\\n')\n"
                 "        (out / 'cdc.tfile').write_text(")
    replace_once(runner, "            f'+SDF={sdf_path}', f'+TRACE={out / \"commands.txt\"}', '-l', 'simulation.log',\n",
                 "            f'+SDF={sdf_path}', f'+TRACE={out / \"commands.txt\"}', f'+ABI={ABI:08x}', '-l', 'simulation.log',\n")
    replace_once(runner, '        sdf_path.write_text(rewritten_sdf)\n',
                 '        sdf_path.write_text(rewritten_sdf)\n        del rewritten_sdf\n')
    replace_once(runner, '            mtm_control=mtm,\n',
                 '            mtm_control=mtm,\n'
                 '            sdf_source=str(sdf_gz.relative_to(pnr_dir)),\n'
                 '            sdf_source_sha256=flow.digest(sdf_gz),\n'
                 '            trace_sha256=flow.digest(out / "commands.txt"),\n'
                 '            extra_trace_sha256=flow.digest(extra_trace) if extra_trace is not None else None,\n'
                 '            wire_abi=f"0x{ABI:08x}",\n')
    replace_once(runner, '            jtag_commands=int(jtag[1]) if jtag else None,\n',
                 '            jtag_commands=int(jtag[1]) if jtag else None,\n'
                 '            completed_checkpoints=sorted(set(map(int, re.findall(r"PNR_OPT_CHECKPOINT stage=(\\d+)", logs)))),\n')
    replace_once(runner, "        if not corner_res['passed']:\n            raise RuntimeError(f'Dual-corner SDF failed at {label}')\n",
                 '')
    replace_once(runner, "    flow.save(pnr_dir / 'dual_sdf_summary.json', summary)\n    return summary\n",
                 "    flow.save(pnr_dir / 'dual_sdf_summary.json', summary)\n"
                 "    if not summary['passed']:\n"
                 "        raise RuntimeError(f'Dual-corner SDF failed: {pnr_dir / \"dual_sdf_summary.json\"}')\n"
                 "    return summary\n")
    replace_once(runner, "    ap.add_argument('--run-dual-sdf', action='store_true')\n",
                 "    ap.add_argument('--run-dual-sdf', action='store_true')\n"
                 "    ap.add_argument('--extra-trace', type=Path, help='Append a six-column hardware trace after the standard cases')\n")
    replace_once(runner, '        run_dual_corner_sdf(pnr_dir, libs)\n',
                 '        import fcntl\n\n'
                 '        lock_path = pnr_dir.parents[2] / "power-stage.lock"\n'
                 '        with lock_path.open("a") as lock:\n'
                 '            print(f"Waiting for shared xrun/power stage: {lock_path}", flush=True)\n'
                 '            fcntl.flock(lock, fcntl.LOCK_EX)\n'
                 '            run_dual_corner_sdf(pnr_dir, libs, extra_trace=args.extra_trace)\n')

    power = week / 'measure_power.py'
    replace_once(power, 'import csv\n', 'import csv\nimport gzip\n')
    replace_once(power, 'from flow import libraries, tcl\n',
                 'from flow import libraries, tcl\nfrom postlayout import cdc_capture_paths, sram_clk_q_noedge\n')
    replace_once(power, '    host.load_model(package)\n',
                 "    if hasattr(host, 'features'):\n        host.load_model(package,rice=False)\n    else:\n        host.load_model(package)\n")
    replace_once(power, "    if json.loads((cand/'sdf/result.json').read_text()).get('passed') is not True:\n"
                 "        raise RuntimeError('Accepted SDF run required')\n",
                 "    dual = json.loads((cand/'dual_sdf_summary.json').read_text())\n"
                 "    if dual.get('passed') is not True:\n"
                 "        raise RuntimeError('Accepted dual-corner SDF run required')\n")
    replace_once(power, "        (out/'sdf_power.cmd').write_text(f'SDF_FILE = \"{cand}/sdf/routed.sdf\",\\nSCOPE = tb_fullchip_power.dut,\\nLOG_FILE = \"sdf_annotation.log\",\\nMTM_CONTROL = \"MAXIMUM\";\\n')\n"
                 "        (out/'cdc_power.tfile').write_text((cand/'sdf/cdc.tfile').read_text().replace('tb_fullchip.', 'tb_fullchip_power.'))\n"
                 "        libs = libraries()\n",
                 "        libs = libraries()\n"
                 "        source_sdf = cand/'outputs/routed.sdf.gz'\n"
                 "        power_sdf = out/'tt25_typ.sdf'\n"
                 "        with gzip.open(source_sdf, 'rt') as source:\n"
                 "            sdf, rewritten = sram_clk_q_noedge(source.read(), Path(libs['macro_verilog']).read_text(errors='replace'))\n"
                 "        power_sdf.write_text(sdf)\n"
                 "        del sdf\n"
                 "        (out/'sdf_inputs.json').write_text(json.dumps(dict(view=args.view, mtm_control='TYPICAL',\n"
                 "            source_sdf_sha256=sha256_file(source_sdf), power_sdf_sha256=sha256_file(power_sdf),\n"
                 "            sram_clk_q_iopaths_unqualified=rewritten, wire_abi=f'0x{ABI:08x}'), indent=2)+'\\n')\n"
                 "        (out/'sdf_power.cmd').write_text(f'SDF_FILE = \"{power_sdf}\",\\nSCOPE = tb_fullchip_power.dut,\\nLOG_FILE = \"sdf_annotation.log\",\\nMTM_CONTROL = \"TYPICAL\";\\n')\n"
                 "        (out/'cdc_power.tfile').write_text(''.join(f'PATH tb_fullchip_power.dut.{name}  -tcheck\\n' for name in cdc_capture_paths(netlist)))\n")
    replace_once(power, "                       f'+SDF={cand}/sdf/routed.sdf',f'+TRACE={directory}/commands.txt'],directory,'simulation.log')",
                 "                       f'+SDF={power_sdf}',f'+TRACE={directory}/commands.txt',f'+ABI={ABI:08x}'],directory,'simulation.log')")
    replace_once(power, "    ap.add_argument('--view', default='func_tt_io')",
                 "    ap.add_argument('--view', choices=('view_tt25',), default='view_tt25')")
    replace_once(power, '    args = ap.parse_args()\n    cand, out = args.candidate.resolve(), args.out_dir.resolve()\n',
                 '    args = ap.parse_args()\n'
                 '    import fcntl\n\n'
                 '    lock_path = args.candidate.resolve().parents[2] / "power-stage.lock"\n'
                 '    with lock_path.open("a") as lock:\n'
                 '        print(f"Waiting for shared xrun/power stage: {lock_path}", flush=True)\n'
                 '        fcntl.flock(lock, fcntl.LOCK_EX)\n'
                 '        measure(args)\n\n\n'
                 'def measure(args):\n'
                 '    cand, out = args.candidate.resolve(), args.out_dir.resolve()\n')


if __name__ == '__main__':
    main(Path(sys.argv[1]).resolve())
