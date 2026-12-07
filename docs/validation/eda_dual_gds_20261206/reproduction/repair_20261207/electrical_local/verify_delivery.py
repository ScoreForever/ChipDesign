"""Independently verify the archive and official export inputs for a completed candidate."""
import hashlib
import json
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tarfile


LAB4_EXPORTS = {
    'my_soc_top.def',
    'my_soc_top.gds.gz',
    'my_soc_top.lef',
    'my_soc_top.sdc',
    'my_soc_top.sdf.gz',
    'my_soc_top.spef.gz',
    'my_soc_top_ffm40_min.sdf.gz',
    'my_soc_top_flat_lvs.v',
    'my_soc_top_hier_postpnr.v',
    'my_soc_top_path_adjust.tcl',
    'my_soc_top_ss125_max.sdf.gz',
}
ARCHIVE = 'design_and_reports.tar.gz'


def digest(stream):
    checksum = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b''):
        checksum.update(block)
    return checksum.hexdigest()


def read_checksums(delivery, name):
    entries = {}
    for line in (delivery / name).read_text().splitlines():
        checksum, filename = line.split(None, 1)
        filename = filename.lstrip('*')
        if PurePosixPath(filename).name != filename or filename in entries:
            raise ValueError(f'Unexpected checksum filename in {name}: {filename}')
        entries[filename] = checksum
    subprocess.run(['sha256sum', '-c', '--strict', name], cwd=delivery, check=True)
    return entries


def main(candidate):
    delivery = candidate / 'delivery'
    for stage in ('export', 'check_checkpoint', 'native_summary', 'stress_summary',
                  'hash_inputs', 'sta_lec', 'lab5', 'dual_sdf', 'tt25_sdf',
                  'verify_results', 'package'):
        status = (candidate / 'stages' / f'{stage}.status').read_text().splitlines()
        if status[-1] != 'exit=0':
            raise RuntimeError(f'Incomplete or failed stage: {stage}')

    checksums = read_checksums(delivery, 'SHA256SUMS')
    final_inputs = read_checksums(delivery, 'final_inputs.sha256')
    if set(checksums) != {ARCHIVE, 'final_inputs.sha256', 'postDummy.gds', 'my_soc_top.cdl'}:
        raise RuntimeError('Unexpected SHA256SUMS entries')
    if set(final_inputs) != {'postDummy.gds', 'my_soc_top.cdl'}:
        raise RuntimeError('Unexpected final_inputs.sha256 entries')
    if any(final_inputs[filename] != checksums[filename] for filename in final_inputs):
        raise RuntimeError('The two checksums files disagree on a final input')

    subprocess.run(['gzip', '-t', ARCHIVE], cwd=delivery, check=True)
    listing = subprocess.check_output(
        ['tar', '-tzf', ARCHIVE], cwd=delivery, universal_newlines=True,
    ).splitlines()
    names = set(listing)
    if len(names) != len(listing) or any(PurePosixPath(name).is_absolute()
                                       or '..' in PurePosixPath(name).parts for name in names):
        raise RuntimeError('Duplicate or unsafe archive path')
    archived_exports = {f'lab4_exports/{name}' for name in LAB4_EXPORTS}
    if {name for name in names if name.startswith('lab4_exports/')} != archived_exports:
        raise RuntimeError('The archive omits or changes the expected Lab 4 export inventory')
    reports = sorted(name for name in names if name.startswith('reports/'))
    required_inputs = {'postDummy.gds', 'my_soc_top.cdl', 'final_inputs.sha256'}
    if not required_inputs <= names or not reports:
        raise RuntimeError('The archive is missing course signoff inputs or reports')

    for name in archived_exports:
        with (candidate / name).open('rb') as source:
            checksums[name] = digest(source)
    wanted = required_inputs | archived_exports
    with tarfile.open(delivery / ARCHIVE, mode='r|gz') as archive:
        for entry in archive:
            if not entry.isfile():
                raise RuntimeError(f'Unexpected tar member type: {entry.name}')
            if entry.name not in wanted:
                continue
            with archive.extractfile(entry) as source:
                if digest(source) != checksums[entry.name]:
                    raise RuntimeError(f'Archived file differs from verified input: {entry.name}')
            wanted.remove(entry.name)
    if wanted:
        raise RuntimeError(f'Files not read from the archive: {sorted(wanted)}')

    receipt = {
        'passed': True,
        'checks': {
            'sha256sum_SHA256SUMS': True,
            'sha256sum_final_inputs': True,
            'gzip_integrity': True,
            'tar_listing': True,
            'archived_final_inputs_and_exports_match': True,
        },
        'source_files': {
            f'delivery/{name}': {'bytes': (delivery / name).stat().st_size, 'sha256': checksums[name]}
            for name in (ARCHIVE, 'postDummy.gds', 'my_soc_top.cdl', 'final_inputs.sha256')
        },
        'archive_entries': len(listing),
        'archive_report_entries': len(reports),
        'archived_lab4_exports': sorted(archived_exports),
    }
    destination = candidate / 'delivery_verification.json'
    temporary = destination.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(receipt, indent=2, sort_keys=True) + '\n')
    temporary.replace(destination)
    print(f'Archive verified: {len(listing)} files, including {len(archived_exports)} Lab 4 exports')


if __name__ == '__main__':
    main(Path(sys.argv[1]).resolve())
