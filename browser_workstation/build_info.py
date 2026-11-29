"""Nonsecret source identity for diagnosing installed versus running builds."""
import hashlib
from pathlib import Path


def source_identity(root):
    root=Path(root)
    paths=sorted((root/'browser_workstation').glob('*.py'))
    paths += [root/'browser_workstation'/'backend-entry.mjs',root/'run_broker.py',root/'run_mcp.py']
    digest=hashlib.sha256()
    for path in sorted(paths):
        digest.update(path.relative_to(root).as_posix().encode('utf-8')+b'\0')
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def build_status(root, startup_identity):
    try:
        current=source_identity(root)
    except OSError:
        current=None
    return {'startup_source_sha256':startup_identity,'current_source_sha256':current,
            'source_matches_startup':current is not None and current==startup_identity,
            'restart_required':current is None or current!=startup_identity}
