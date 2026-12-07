#!/usr/bin/env python3
"""Keep Innovus power extraction serial while allowing independent simulations."""
import sys
from pathlib import Path


def main():
    path = Path(sys.argv[1])
    source = path.read_text()
    old = '''    import fcntl

    lock_path = args.candidate.resolve().parents[2] / "power-stage.lock"
    with lock_path.open("a") as lock:
        print(f"Waiting for shared xrun/power stage: {lock_path}", flush=True)
        fcntl.flock(lock, fcntl.LOCK_EX)
        measure(args)
'''
    run = "        log = run(['innovus','-no_gui','-files',inv/'power.tcl'],inv,'console.log')"
    if source.count(old) != 1 or source.count(run) != 1:
        raise RuntimeError('Power driver changed since it was audited')
    updated = source.replace(old, '    measure(args)\n')
    updated = updated.replace(run, '''        import fcntl

        lock_path = cand.parents[2] / 'power-stage.lock'
        with lock_path.open('a') as lock:
            print(f'Waiting for Innovus power extraction: {lock_path}', flush=True)
            fcntl.flock(lock, fcntl.LOCK_EX)
    ''' + run)
    compile(updated, str(path), 'exec')
    path.write_text(updated)


if __name__ == '__main__':
    main()
