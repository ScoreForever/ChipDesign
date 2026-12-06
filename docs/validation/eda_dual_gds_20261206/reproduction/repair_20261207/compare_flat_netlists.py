#!/usr/bin/env python3
"""Compare two Innovus flattened, named-pin physical exports."""
import argparse
import collections
import hashlib
import json
import re
from pathlib import Path


def signature(path):
    text = re.sub(r'/\*.*?\*/', '', path.read_text(), flags=re.S)
    text = re.sub(r'(?m)^\s*//[^\n]*', '', text)
    module = re.match(r'\s*module\s+(\w+)\s*\(([^)]*)\)\s*;', text)
    if not module or module[1] != 'my_soc_top':
        raise ValueError('Expected a single my_soc_top physical module')
    ports = sorted(name.strip() for name in module[2].split(','))
    tail = text[module.end():].strip()
    if not tail.endswith('endmodule') or 'endmodule' in tail[:-9]:
        raise ValueError('Expected a single flattened module')
    statements = collections.Counter(
        tuple(re.findall(r'\\[^\s]+|[\w\x24]+|[^\s]', stmt))
        for stmt in tail[:-9].split(';') if stmt.strip()
    )
    return ports, statements


def digest(signature_value):
    ports, statements = signature_value
    canonical = json.dumps([ports, sorted(statements.items())], separators=(',', ':')).encode()
    return hashlib.sha256(canonical).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('before', type=Path)
    parser.add_argument('after', type=Path)
    args = parser.parse_args()
    before_ports, before = signature(args.before)
    after_ports, after = signature(args.after)
    summary = {'port_set_equal': before_ports == after_ports,
               'before_statement_count': sum(before.values()),
               'after_statement_count': sum(after.values()),
               'only_before': sum((before - after).values()),
               'only_after': sum((after - before).values())}
    summary['same_named_connectivity'] = (
        summary['port_set_equal'] and not summary['only_before'] and not summary['only_after']
    )
    summary['before_canonical_sha256'] = digest((before_ports, before))
    summary['after_canonical_sha256'] = digest((after_ports, after))
    print(json.dumps(summary, indent=2))
    return 0 if summary['same_named_connectivity'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
