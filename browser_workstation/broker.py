"""Single local coordinator. It never starts at login or enrolls a profile itself."""
from __future__ import annotations
import argparse
import json
import signal
import threading
import os
import sqlite3
from pathlib import Path

from . import __version__
from .backend import GoogleBackend
from .core import Controller
from .ipc import PipeServer
from .build_info import source_identity, build_status, release_status
from .feedback import FeedbackService

ROOT = Path(__file__).resolve().parents[1]

def load_config(path: Path) -> dict:
    config = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(config, dict):
        raise ValueError('Configuration must be an object')
    mode = config.get('mode', 'test')
    if mode not in ('test','enrolled'):
        raise ValueError('Configuration mode must be test or enrolled')
    if mode == 'enrolled':
        enrollment = config.get('enrollment_path')
        if not isinstance(enrollment,str) or not Path(enrollment).is_absolute():
            raise ValueError('Live mode requires an absolute reviewed enrollment receipt path')
    config['project_root'] = str(ROOT)
    for key in ('state_dir',):
        value = Path(config.get(key, 'state/test-broker' if mode == 'test' else 'state/enrolled-broker'))
        config[key] = str(value if value.is_absolute() else ROOT / value)
    config['allowed_file_roots'] = [str(Path(p) if Path(p).is_absolute() else ROOT / p)
                                    for p in config.get('allowed_file_roots', ['fixtures'])]
    return config

def main():
    parser = argparse.ArgumentParser(description='Browser Control Workstation local broker')
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--pipe')
    args = parser.parse_args()
    config = load_config(args.config)
    startup_identity = source_identity(ROOT)
    backend = GoogleBackend(config)
    controller = Controller(backend, config['state_dir'])
    try:
        feedback = FeedbackService(config['state_dir'],
            desktop_incidents=ROOT/'state'/'desktop-recovery'/'incidents.jsonl',
            source_sha256=startup_identity)
    except (OSError, sqlite3.Error):
        feedback = None  # Reporting outage must not disable unrelated browser work.
    stopped = threading.Event()
    def handler(method, params, client_id):
        if method in ('feedback_report', 'feedback_list', 'feedback_update'):
            if feedback is None:
                return {'ok': False, 'error': {'code': 'FEEDBACK_UNAVAILABLE',
                    'message': 'Local feedback storage is unavailable; continue independent authorized work.'}}
            return feedback.dispatch(method, params, client_id)
        result = controller.dispatch(method, params, client_id)
        if feedback is not None:
            feedback.record_result(method, result, client_id)
        if method == 'status' and result.get('ok'):
            result['connection_mode'] = 'isolated-test' if config.get('mode','test') == 'test' else 'enrolled'
            result['profile_connection_authorized'] = config.get('mode') == 'enrolled'
            result['model_calls'] = 0
            result['broker_pid'] = os.getpid()
            result['build'] = build_status(ROOT, startup_identity)
            result['product'] = release_status(ROOT, startup_identity, __version__, result['build'])
            result['feedback'] = {'state': 'available' if feedback is not None else 'unavailable',
                'automatic_browser_failures': feedback is not None,
                'logging_failures': feedback.logging_failures if feedback is not None else None,
                'notes_path': str(ROOT/'IMPROVEMENTS.md'), 'automatic_fixes': False,
                'model_calls': 0}
            result['client_id'] = client_id
            if hasattr(backend,'connection_status'):
                result['browser_connection'] = backend.connection_status()
        return result
    server = PipeServer(handler, pipe_name=args.pipe,
                        identity_path=Path(config['state_dir'])/'pipe-identities.sqlite',
                        recovery_handler=controller.recover_client)
    def stop(*_): stopped.set()
    for name in ('SIGINT', 'SIGTERM'):
        if hasattr(signal, name): signal.signal(getattr(signal, name), stop)
    try:
        server.start()
        while not stopped.wait(.5):
            if server.stopped_event.is_set():
                raise RuntimeError('Local listener stopped; coordinator is closing to release ownership')
    finally:
        server.close()
        close = getattr(controller, 'close', None)
        if close: close()
        if feedback is not None: feedback.close()

if __name__ == '__main__': main()
