"""Package source, saved evidence and report; never bundle local extraction duplicates."""
import argparse
import hashlib
from pathlib import Path
import zipfile

ROOT=Path(__file__).resolve().parent.parent

def include(path, target):
    rel=path.relative_to(ROOT)
    if rel.parts[0] in ('build','项目作业','项目作业 2','.report-venv') or rel.parts[:2] in [('data','site'),('reproduction','clean')]:
        return False
    if any(part in ('__pycache__','.DS_Store','.lock') for part in rel.parts):
        return False
    # Keep source archives under data/reproduction; exclude older root delivery archives.
    if len(rel.parts)==1 and (path.suffix=='.zip' or path.name.endswith('.zip.sha256')):
        return False
    return path.is_file() and path!=target

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out',type=Path,default=ROOT/'项目作业_Markdown版.zip')
    target=parser.parse_args().out.resolve()
    target.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(target,'x',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as z:
        for path in sorted(p for p in ROOT.rglob('*') if include(p,target)):
            z.write(path,'项目作业/'+path.relative_to(ROOT).as_posix())
    with zipfile.ZipFile(target) as z:
        assert z.testzip() is None
    sha=hashlib.sha256(target.read_bytes()).hexdigest()
    target.with_suffix('.zip.sha256').write_text(sha+'  '+target.name+'\n')
    print(target)
    print(f'{target.stat().st_size/1024**2:.2f} MiB; SHA-256 {sha}')

if __name__=='__main__':
    main()
