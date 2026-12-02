"""Run the Python suite and emit a count-only, machine-independent result.

This runs local fixtures. --owned-chrome additionally starts disposable Chrome
profiles on loopback sites; it never connects to a recipient's normal profile.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from browser_workstation.build_info import source_identity


class CountedResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.passed = 0

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed += 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--owned-chrome', action='store_true')
    parser.add_argument('--report', default='test-results/python-validation.json')
    args = parser.parse_args()
    report_path = (ROOT / args.report).resolve()
    if not report_path.is_relative_to((ROOT / 'test-results').resolve()):
        parser.error('Report must be inside this checkout\'s test-results directory')
    (ROOT / 'state').mkdir(exist_ok=True)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    for name in ('WORKSTATION_OWNED_AUDIT', 'WORKSTATION_OWNED_EDITOR', 'XYFLOW_AVAILABILITY_OWNED'):
        os.environ[name] = '1' if args.owned_chrome else '0'
    started = time.monotonic()
    startup_source = source_identity(ROOT)
    suite = unittest.defaultTestLoader.discover(str(ROOT / 'tests'), pattern='test_*.py')
    result = unittest.TextTestRunner(verbosity=2, resultclass=CountedResult).run(suite)
    final_source = source_identity(ROOT)
    report = {
        'schema_version': 1,
        'kind': 'python_unittest_validation',
        'completed_at_utc': datetime.now(timezone.utc).isoformat(),
        'python': platform.python_version(),
        'platform': platform.system(),
        'owned_chrome_enabled': args.owned_chrome,
        'enrolled_profile_used': False,
        'model_api_calls': 0,
        'tests_run': result.testsRun,
        'passed': result.passed,
        'failures': len(result.failures),
        'errors': len(result.errors),
        'skipped': len(result.skipped),
        'expected_failures': len(result.expectedFailures),
        'unexpected_successes': len(result.unexpectedSuccesses),
        'source_sha256_at_start': startup_source,
        'source_sha256_at_end': final_source,
        'source_unchanged': startup_source == final_source,
        'successful': result.wasSuccessful() and startup_source == final_source,
        'duration_seconds': round(time.monotonic() - started, 3),
    }
    # Deliberately omit machine paths, process IDs, exception text, page data,
    # request contents and journal entries from the public result artifact.
    report_path.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report))
    return 0 if report['successful'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
