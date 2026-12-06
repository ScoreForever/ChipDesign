#!/usr/bin/env python3
"""Resolve the stable command-controller register in ABI 6.1 power simulation."""
import sys
from pathlib import Path


def main():
    path = Path(sys.argv[1])
    source = path.read_text()
    begin = source.index('def resolve_busy_probe(netlist):')
    end = source.index('\n\ndef workload(name):', begin)
    replacement = r'''def resolve_busy_probe(netlist):
    """Use the registered job ownership signal as the inference window start."""
    matches = re.findall(r'\bi_controller_job_active_reg\s*\(([^;]+)\);', netlist)
    if len(matches) != 1:
        raise RuntimeError('Expected one mapped job-active register')
    output = re.search(r'\.Q\(\s*([\w$]+)\s*\)', matches[0])
    if output is None:
        raise RuntimeError('Missing mapped job-active register Q net')
    return 'i_control.' + output[1]
'''
    updated = source[:begin] + replacement + source[end:]
    compile(updated, str(path), 'exec')
    path.write_text(updated)


if __name__ == '__main__':
    main()
