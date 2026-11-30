"""Run #876 on original town saves pinned in the Cemetery catalogue."""
import argparse
import gzip
import json
from pathlib import Path
import subprocess
from urllib.request import urlopen

from pilot import PINS, build_environment, digest, read_json, run_visit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('arm', choices=PINS)
    for name in ('source','out'):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    source, output = args.source.resolve(), args.out.resolve()
    output.mkdir()
    cohort = read_json(Path(__file__).with_name('cemetery-cohort.json'))
    pin = subprocess.check_output(['git','rev-parse','HEAD'],cwd=source,text=True).strip()
    if pin != PINS[args.arm]:
        raise ValueError('wrong source checkout')
    env = build_environment(source, output)
    with (output/'cells.jsonl').open('x') as out:
        for case in cohort['cases']:
            if case['depth'] != 0:
                raise ValueError('expected a native town save')
            root = output/case['id']
            root.mkdir()
            saved = root/'original.save'
            url = f'https://raw.githubusercontent.com/diegoami/borg-cemetery/{cohort["cemetery_commit"]}/{case["file"]}'
            with urlopen(url, timeout=30) as reply:
                saved.write_bytes(gzip.decompress(reply.read()))
            if digest(saved) != case['save_sha256']:
                raise ValueError(f'wrong native bytes for {case["id"]}')
            row = run_visit(args.arm,source,root,saved,case,env)
            row['case'] = case
            out.write(json.dumps(row)+'\n')
            out.flush()
            print(json.dumps({key:row[key] for key in ('case','first_state','first_departure','phase_reads','terminal')}),flush=True)


if __name__ == '__main__':
    main()
