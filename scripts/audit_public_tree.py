"""Check every tracked revision for obvious private artifacts; never prints matches.

This is a bounded publication check, not a claim that arbitrary secrets can all be
detected automatically. Source and documentation still require human/code review.
"""
from pathlib import Path, PurePosixPath
import argparse
import json
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
BLOCKED_PARTS = {'.venv', 'node_modules', 'state', '__pycache__', '.git', 'work', 'dist', 'test-results'}
BLOCKED_SUFFIXES = {'.db', '.sqlite', '.sqlite3', '.pyc', '.log', '.zip', '.pfx', '.p12'}
PATTERNS = {
    'personal_email': re.compile(rb'(?i)[A-Z0-9._%+-]+@(?:gmail|outlook|hotmail|yahoo)\.com'),
    'github_credential': re.compile(rb'(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})'),
    'api_credential': re.compile(rb'sk-(?:proj-)?[A-Za-z0-9_-]{35,}'),
    'private_key': re.compile(rb'-----BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY-----'),
}

def git(*args):
    return subprocess.check_output(['git', '-C', str(ROOT), *args])


def path_issue(name, mode='100644'):
    """Reject generated/private paths and files unsafe in a Windows source ZIP."""
    path = PurePosixPath(name)
    lowered = [part.lower() for part in path.parts]
    if (path.is_absolute() or '..' in path.parts or not path.parts
            or any(character in name for character in ('\\', ':', '\0', '\r', '\n', '\t'))):
        return 'unsafe_path'
    if mode not in ('100644', '100755'):
        return 'nonregular_entry'
    if (any(part in BLOCKED_PARTS or part == '.env' or part.startswith('.env.') for part in lowered)
            or path.suffix.lower() in BLOCKED_SUFFIXES
            or re.search(r'(?i)\.(?:db|sqlite[0-9]*)(?:-wal|-shm|-journal)$', path.name)):
        return 'private_or_generated_artifact'
    return None


def tree_entries(revision):
    # NUL delimiters preserve Git names exactly instead of parsing quoted names.
    for line in git('ls-tree', '-r', '-z', revision).split(b'\0'):
        if not line:
            continue
        metadata, raw_name = line.split(b'\t', 1)
        mode, kind, oid = metadata.decode('ascii').split()
        yield mode, kind, oid, raw_name.decode('utf-8')


def audit(history=False, private_literals=(), revisions=None):
    head = git('rev-parse', 'HEAD').decode().strip()
    if revisions is None:
        revisions = git('rev-list', '--all').decode().splitlines() if history else [head]
    violations = []; unique = set(); count = 0
    for revision in revisions:
        for mode, kind, oid, name in tree_entries(revision):
            count += 1
            issue = path_issue(name, mode)
            if issue:
                violations.append({'revision': revision[:12], 'path': name, 'kind': issue})
            if kind != 'blob':
                continue
            if oid in unique:
                continue
            unique.add(oid)
            content = git('cat-file', 'blob', oid)
            for label, pattern in PATTERNS.items():
                if pattern.search(content):
                    violations.append({'revision': revision[:12], 'path': name, 'kind': label})
            for value in private_literals:
                if value.encode().lower() in content.lower():
                    violations.append({'revision': revision[:12], 'path': name, 'kind': 'private_literal'})
    return {'checked_head': head, 'revision_ids': list(revisions),
            'revisions': len(revisions), 'file_revisions': count,
            'unique_blobs': len(unique), 'violations': violations,
            'passed': not violations, 'scope': 'tracked Git history; heuristic scan plus manual review required'}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--history', action='store_true')
    parser.add_argument('--private-literal', action='append', default=[], help='Extra private string to detect; results never print its value')
    args = parser.parse_args()
    result = audit(args.history, args.private_literal)
    print(json.dumps(result, indent=2))
    return 0 if result['passed'] else 1

if __name__ == '__main__':
    raise SystemExit(main())
