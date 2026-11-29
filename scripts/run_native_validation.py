"""Run deterministic native-wrapper fixtures; no desktop input or model calls."""
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    node = shutil.which('node')
    if not node:
        raise SystemExit('Node.js is required for native fixture validation')
    result = subprocess.run(
        [node, '--test', '--test-reporter=tap', 'tests/test_desktop_recovery.mjs'],
        cwd=ROOT, text=True, capture_output=True, encoding='utf-8', errors='replace',
    )
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    counts = {}
    for key in ('tests', 'pass', 'fail', 'cancelled', 'skipped', 'todo'):
        matches = re.findall(r'^# ' + key + r' (\d+)\s*$', result.stdout, re.MULTILINE)
        counts[key] = int(matches[-1]) if matches else None
    complete = all(value is not None for value in counts.values())
    success = (result.returncode == 0 and complete and counts['tests'] > 0
               and counts['fail'] == 0 and counts['cancelled'] == 0)
    report = {
        'schema_version': 1,
        'kind': 'deterministic_native_runtime_fixtures',
        'completed_at_utc': datetime.now(timezone.utc).isoformat(),
        'node': subprocess.check_output([node, '--version'], text=True).strip(),
        'counts': counts,
        'successful': success,
        'actual_desktop_input': False,
        'model_api_calls': 0,
    }
    destination = ROOT / 'test-results' / 'native-validation.json'
    destination.parent.mkdir(exist_ok=True)
    destination.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report))
    return 0 if success else 1


if __name__ == '__main__':
    raise SystemExit(main())
