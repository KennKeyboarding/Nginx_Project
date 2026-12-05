"""Create a source-and-evidence delivery zip without generated site/build duplicates."""
import hashlib
from pathlib import Path
import zipfile
ROOT=Path(__file__).resolve().parent.parent
TARGET=ROOT/'项目作业_长窗口复核版.zip'
def include(path):
    rel=path.relative_to(ROOT)
    if rel.parts[0]=='build' or rel.parts[:2] in [('data','site'),('reproduction','clean')]:return False
    if any(part in ('__pycache__','.DS_Store','.lock') for part in rel.parts):return False
    if path==TARGET or path==TARGET.with_suffix('.zip.sha256'):return False
    return path.is_file()
with zipfile.ZipFile(TARGET,'x',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as z:
    for path in sorted(p for p in ROOT.rglob('*') if include(p)):
        z.write(path,'项目作业/'+path.relative_to(ROOT).as_posix())
with zipfile.ZipFile(TARGET) as z:
    assert z.testzip() is None
sha=hashlib.sha256(TARGET.read_bytes()).hexdigest()
TARGET.with_suffix('.zip.sha256').write_text(sha+'  '+TARGET.name+'\n')
print(str(TARGET))
print(f'{TARGET.stat().st_size/1024**2:.2f} MiB; SHA-256 {sha}')
