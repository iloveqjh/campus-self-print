"""Package an explicitly selected candidate source tree without local user data."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import zipfile

ROOT=Path(__file__).resolve().parents[1]
VERSION='1.0.0-rc.3'
ROOT_FILES=('README.md','VERSION','THIRD_PARTY_NOTICES.txt','.env.example','.gitignore','.gitattributes',
            '首次安装.cmd','启动演示.cmd','停止候选版.cmd','手机扫码演示.cmd','运行检查.cmd','启动学校试印.cmd')
SKIP_DIRS={'node_modules','.venv','.git','__pycache__','.pytest_cache','data','.state','.state-school-trial','runtime',
           'backups','restored-data','.vscode'}


def allowed(relative):
    parts=relative.parts
    suffix=relative.suffix
    top=parts[0]
    if top=='backend':
        return ((len(parts)==2 and relative.name in {'__init__.py','API_CONTRACT.md','requirements.txt','requirements-dev.txt'})
                or (len(parts)>=3 and parts[1] in {'app','tests'} and suffix=='.py'))
    if top=='agent':
        return suffix=='.py' and (len(parts)==2 or parts[1]=='tests')
    if top=='frontend':
        return ((len(parts)==2 and relative.name in {'index.html','package.json','package-lock.json','tsconfig.json','vite.config.ts'})
                or (len(parts)>=3 and parts[1]=='src' and suffix in {'.vue','.ts','.css'})
                or (len(parts)>=3 and parts[1]=='dist')
                or relative.as_posix()=='frontend/public/demo-3-pages.pdf')
    if top=='scripts':
        return len(parts)==2 and suffix in {'.py','.ps1'}
    if top=='docs':
        return (len(parts)==2 and suffix in {'.md','.txt'}) or relative.as_posix()=='docs/baseline-v0.1/acceptance.md'
    return relative.as_posix()=='samples/demo-3-pages.pdf'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=ROOT.parent/'交付候选版')
    args=parser.parse_args()
    entries={name:(ROOT/name).read_bytes() for name in ROOT_FILES}
    for directory in ('backend','agent','frontend','scripts','docs','samples'):
        for file in (ROOT/directory).rglob('*'):
            relative=file.relative_to(ROOT)
            if not file.is_file() or any(p in SKIP_DIRS for p in relative.parts) or not allowed(relative):
                continue
            if file.suffix in {'.pyc','.pyo','.log','.sqlite3','.db','.tsbuildinfo'}:
                continue
            if file.name in {'.env','.local.env'} or file.is_symlink():
                continue
            entries[relative.as_posix()]=file.read_bytes()
    assert 'frontend/dist/index.html' in entries,'Build the web interface first.'
    entries['00_先读我.txt']=(ROOT/'docs/teacher-start.txt').read_bytes()
    # Exact private credentials are checked without printing or packaging them.
    private=ROOT/'.local.env'
    if private.exists():
        for line in private.read_text(encoding='utf-8-sig').splitlines():
            if line.startswith(('ADMIN_TOKEN=', 'AGENT_TOKEN=', 'PRINT_TRIAL_AGENT_TOKEN=',
                                'PRINT_HOST_BRIDGE_TOKEN=', 'PRINT_MINI_WECHAT_APP_SECRET=')):
                secret=line.split('=',1)[1].strip().encode()
                if len(secret)>=16:
                    assert not any(secret in data for data in entries.values()),'Private value found in release.'
    entries['SHA256SUMS.txt']=''.join(f'{digest(data)}  {name}\n' for name,data in sorted(entries.items())).encode('utf-8')
    args.output.mkdir(parents=True,exist_ok=True)
    archive=args.output/f'校园自助打印_{VERSION}_候选包.zip'
    prefix=f'campus-print-{VERSION}/'
    with zipfile.ZipFile(archive,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=9) as package:
        for name,data in sorted(entries.items()):
            package.writestr(prefix+name,data)
    with zipfile.ZipFile(archive) as package:
        assert package.testzip() is None,'ZIP validation failed.'
        assert len(package.namelist())==len(entries)
        for name,data in entries.items():
            assert digest(package.read(prefix+name))==digest(data),name
    archive_hash=digest(archive.read_bytes())
    releases=sorted(args.output.glob('*.zip'),key=lambda path:path.name)
    (args.output/'SHA256SUMS.txt').write_text(''.join(f'{digest(path.read_bytes())}  {path.name}\n' for path in releases),encoding='utf-8')
    print(f'Package verified: {len(entries)} files, {archive.stat().st_size} bytes')
    print(archive)
    print(f'SHA256 {archive_hash}')


if __name__=='__main__':
    main()
