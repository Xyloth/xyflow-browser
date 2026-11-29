"""Windowless-safe broker entry point with bounded, content-free diagnostics.

Diagnostics contain lifecycle phase, process ID, exception class and source
locations only. They never include argv, config, exception messages, page data,
request bodies or credentials. Starting this wrapper does not retry or replace
another broker that already owns its state directory.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import uuid

ROOT = Path(__file__).resolve().parent


def _locations(exc):
    locations = []
    frame = exc.__traceback__
    while frame is not None:
        code = frame.tb_frame.f_code
        locations.append({'file': Path(code.co_filename).name[:100],
                          'function': code.co_name[:100], 'line': frame.tb_lineno})
        frame = frame.tb_next
    return locations[-8:]


def _write_diagnostic(path, record):
    """Atomic bounded replacement; a logging failure never hides the real exit."""
    temporary = None
    try:
        encoded = json.dumps(record, ensure_ascii=True, separators=(',', ':'))
        if len(encoded.encode('utf-8')) > 4096:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
        with temporary.open('x', encoding='utf-8') as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError:
        pass
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def main(argv=None):
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--startup-diagnostic-path', type=Path,
                        default=ROOT/'state'/'diagnostics'/'broker-startup.json')
    options, broker_args = parser.parse_known_args(sys.argv[1:] if argv is None else argv)
    diagnostic = options.startup_diagnostic_path.resolve()
    record = {'schema': 1, 'pid': os.getpid(), 'phase': 'initializing',
              'started_at': datetime.now(timezone.utc).isoformat()}
    owned_streams = []
    original_streams = (sys.stdin, sys.stdout, sys.stderr)
    original_argv = sys.argv
    try:
        # pythonw can have None standard streams. Keep third-party imports and
        # argparse functional without opening a console or logging raw output.
        for name, mode in (('stdin', 'r'), ('stdout', 'w'), ('stderr', 'w')):
            if getattr(sys, name) is None:
                stream = open(os.devnull, mode, encoding='utf-8')
                owned_streams.append(stream)
                setattr(sys, name, stream)
        _write_diagnostic(diagnostic, record)
        sys.argv = [str(Path(__file__).resolve()), *broker_args]
        from browser_workstation.broker import main as broker_main
        broker_main()
        record['phase'] = 'stopped'
        code = 0
    except KeyboardInterrupt:
        record['phase'] = 'stopped'
        code = 0
    except BaseException as exc:
        record.update(phase='failed', exception_type=type(exc).__name__, locations=_locations(exc))
        code = exc.code if isinstance(exc, SystemExit) and type(exc.code) is int else 1
        if code == 0:
            record['phase'] = 'stopped'
    finally:
        record['updated_at'] = datetime.now(timezone.utc).isoformat()
        _write_diagnostic(diagnostic, record)
        if record['phase'] == 'failed':
            _write_diagnostic(diagnostic.with_name(diagnostic.stem+'-failure'+diagnostic.suffix), record)
        sys.argv = original_argv
        sys.stdin, sys.stdout, sys.stderr = original_streams
        for stream in owned_streams:
            stream.close()
    return code


if __name__ == '__main__':
    raise SystemExit(main())
