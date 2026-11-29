"""Create a source-only release from a clean tracked Git tree, with SHA-256 manifest."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
import zipfile
import audit_public_tree

ROOT = Path(__file__).resolve().parents[1]
def git(*args):
    return subprocess.check_output(['git', '-C', str(ROOT), *args])


def atomic_bytes(target, content):
    """Replace only the intended artifact after a complete successful write."""
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix='.xyflow-package-', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT/'dist')
    args=parser.parse_args()
    if git('status','--porcelain','--untracked-files=no').strip():
        raise SystemExit('Commit the reviewed tracked changes before packaging')
    commit = git('rev-parse', 'HEAD').decode().strip()
    # Package the immutable commit, never mutable working-tree paths or symlinks.
    audit_public_tree.ROOT = ROOT
    audit = audit_public_tree.audit(revisions=[commit])
    if not audit['passed']:
        raise SystemExit('Publication audit rejected tracked content: ' + json.dumps(audit['violations']))
    version=json.loads(git('show', commit + ':package.json'))['version']
    if not isinstance(version, str) or not re.fullmatch(r'[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}', version):
        raise SystemExit('Release version must be numeric major.minor.patch')
    files={}
    for mode, kind, oid, name in audit_public_tree.tree_entries(commit):
        issue = audit_public_tree.path_issue(name, mode)
        if issue or kind != 'blob':
            raise SystemExit('Forbidden tracked release entry: '+name)
        if name.casefold() == 'source-manifest.json':
            raise SystemExit('SOURCE-MANIFEST.json is generated; it must not be tracked')
        files[name]=git('cat-file', 'blob', oid)
    manifest={'product':'XyFlow Browser','version':version,
              'git_commit':commit,
              'kind':'windows_source_distribution',
              'files':{name:hashlib.sha256(data).hexdigest() for name,data in sorted(files.items())}}
    files['SOURCE-MANIFEST.json']=(json.dumps(manifest,indent=2)+'\n').encode()
    args.output = args.output.resolve()
    args.output.mkdir(parents=True,exist_ok=True)
    name=f'xyflow-browser-{version}-windows-source.zip'
    target=args.output/name
    with tempfile.NamedTemporaryFile(dir=args.output, prefix='.xyflow-package-', delete=False) as stream:
        temporary = Path(stream.name)
    try:
        with zipfile.ZipFile(temporary,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=9) as archive:
            for relative,data in sorted(files.items()):
                entry=zipfile.ZipInfo(f'xyflow-browser-{version}/{relative}',date_time=(2026,11,29,0,0,0))
                entry.compress_type=zipfile.ZIP_DEFLATED
                entry.external_attr=0o100644<<16
                archive.writestr(entry,data)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    digest=hashlib.sha256(target.read_bytes()).hexdigest()
    atomic_bytes(args.output/'SHA256SUMS.txt', f'{digest}  {name}\n'.encode('utf-8'))
    print(json.dumps({'archive':str(target),'sha256':digest,'source_files':len(files),'bytes':target.stat().st_size,'commit':manifest['git_commit']}))

if __name__=='__main__': main()
