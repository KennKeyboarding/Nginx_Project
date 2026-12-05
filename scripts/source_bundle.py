"""Package the reproducible source inputs, excluding cached binaries and old runs."""
import argparse
import hashlib
import json
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parent.parent

def bundle(target):
    plan = json.loads((ROOT / 'plan.json').read_text(encoding='utf-8'))
    files = [ROOT / name for name in ('run.sh', 'plan.json')]
    for directory in ('conf', 'scripts', 'tests'):
        if (ROOT / directory).exists():
            files += [p for p in (ROOT / directory).rglob('*') if p.is_file() and '__pycache__' not in p.parts]
    files += [ROOT / 'data' / plan[k]['file'] for k in ('nginx', 'python_docs')]
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, 'x', compression=zipfile.ZIP_DEFLATED) as output:
        for source in sorted(files):
            output.write(source, '项目作业/' + source.relative_to(ROOT).as_posix())
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    print(json.dumps({'archive':str(target.resolve()),'sha256':digest,'files':len(files)},ensure_ascii=False,indent=2))

if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    bundle(args.output)
