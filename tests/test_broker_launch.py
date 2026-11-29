"""Owned pythonw lifecycle tests; status never starts or connects Chrome."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('broker_launcher_under_test', ROOT/'run_broker.py')
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class DiagnosticTests(unittest.TestCase):
    def test_failure_records_type_location_without_secret_message(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'diagnostic.json'
            with patch('browser_workstation.broker.main', side_effect=RuntimeError('SECRET_VALUE_must_not_be_logged')):
                code = launcher.main(['--startup-diagnostic-path', str(path)])
            data = path.read_text(encoding='utf-8')
            record = json.loads(data)
            self.assertEqual(code, 1)
            self.assertEqual(record['phase'], 'failed')
            self.assertEqual(record['exception_type'], 'RuntimeError')
            self.assertTrue(record['locations'])
            self.assertNotIn('SECRET_VALUE', data)
            self.assertTrue(path.with_name('diagnostic-failure.json').exists())
            self.assertLess(len(data), 4096)

    def test_none_standard_handles_are_supported_and_restored(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'diagnostic.json'
            observed=[]
            def fake_main():
                observed.append((sys.stdin is not None, sys.stdout is not None, sys.stderr is not None))
                sys.stderr.write('this output is discarded')
            with patch.object(sys, 'stdin', None), patch.object(sys, 'stdout', None), patch.object(sys, 'stderr', None):
                with patch('browser_workstation.broker.main', side_effect=fake_main):
                    code=launcher.main(['--startup-diagnostic-path', str(path)])
                self.assertIsNone(sys.stdin)
                self.assertIsNone(sys.stdout)
                self.assertIsNone(sys.stderr)
            self.assertEqual(code, 0)
            self.assertEqual(observed, [(True, True, True)])
            self.assertEqual(json.loads(path.read_text())['phase'], 'stopped')


@unittest.skipUnless(os.name == 'nt', 'Windows pythonw lifecycle')
class PythonwLaunchTests(unittest.TestCase):
    def setUp(self):
        from browser_workstation.ipc import PipeClient
        self.PipeClient=PipeClient
        self.folder=Path(tempfile.mkdtemp(prefix='pythonw-test-',dir=ROOT/'state')).resolve()
        self.assertIn((ROOT/'state').resolve(),self.folder.parents)
        self.config=self.folder/'config.json'
        self.config.write_text(json.dumps({'mode':'test','state_dir':str(self.folder/'broker'),
            'allowed_origins':[],'allowed_file_roots':[]}))
        self.pipe=r'\\.\pipe\xyflow-browser-pythonw-test-'+uuid.uuid4().hex
        self.processes=[]
        self.clients=[]
        self.actual_processes=[]

    def tearDown(self):
        import win32api, win32con, win32event
        for client in self.clients:
            client.close()
        # These handles were opened only for PIDs returned by this test's unique
        # private pipe, which used a newly created isolated state directory.
        for handle in self.actual_processes:
            try:
                if win32event.WaitForSingleObject(handle,0) != win32event.WAIT_OBJECT_0:
                    win32api.TerminateProcess(handle,0)
                    win32event.WaitForSingleObject(handle,5000)
            finally:
                handle.Close()
        for process in self.processes:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=5)
        # Windows may defer removing file objects briefly after process exit.
        # The exact resolved target is verified above to be inside project state.
        deadline=time.monotonic()+3
        while True:
            try:
                shutil.rmtree(self.folder)
                break
            except PermissionError:
                if time.monotonic()>=deadline:
                    raise
                time.sleep(.05)

    def launch(self, suffix='first', config=None):
        diagnostic=self.folder/(suffix+'.json')
        process=subprocess.Popen([str(ROOT/'.venv/Scripts/pythonw.exe'),str(ROOT/'run_broker.py'),
            '--config',str(config or self.config),'--pipe',self.pipe,
            '--startup-diagnostic-path',str(diagnostic)],cwd=str(self.folder),
            creationflags=subprocess.CREATE_NO_WINDOW)
        self.processes.append(process)
        return process,diagnostic

    def connect_status(self):
        import win32api,win32con
        client=self.PipeClient(self.pipe,timeout=.2)
        self.clients.append(client)
        deadline=time.monotonic()+8
        while time.monotonic()<deadline:
            result=client.call('status')
            if result.get('ok'):
                handle=win32api.OpenProcess(win32con.SYNCHRONIZE|win32con.PROCESS_TERMINATE,False,result['broker_pid'])
                self.actual_processes.append(handle)
                return result
            time.sleep(.05)
        self.fail('Owned pythonw broker did not answer status')

    def test_actual_pythonw_status_from_foreign_directory_without_browser(self):
        process,diagnostic=self.launch()
        result=self.connect_status()
        self.assertTrue(result['ok'])
        self.assertEqual(result['connection_mode'],'isolated-test')
        self.assertFalse(result['profile_connection_authorized'])
        self.assertEqual(result['model_calls'],0)
        record=json.loads(diagnostic.read_text())
        self.assertEqual(record['pid'],result['broker_pid'])
        self.assertEqual(record['phase'],'initializing')
        self.assertFalse(any((self.folder/'broker').glob('owned-test-profile-*')))

    def test_competing_pythonw_reports_state_lock_location_and_preserves_first(self):
        self.launch()
        first=self.connect_status()
        second,diagnostic=self.launch('second')
        self.assertEqual(second.wait(timeout=8),1)
        record=json.loads(diagnostic.read_text())
        self.assertEqual(record['exception_type'],'CoreError')
        self.assertTrue(any(p['function']=='_claim_state_directory' for p in record['locations']))
        self.assertNotIn('message',record)
        self.assertEqual(self.clients[0].call('status')['broker_pid'],first['broker_pid'])

    def test_invalid_config_pythonw_records_safe_failure(self):
        bad=self.folder/'bad.json'
        bad.write_text('{not json SECRET_CONFIG_CONTENT')
        process,diagnostic=self.launch(config=bad)
        self.assertEqual(process.wait(timeout=8),1)
        data=diagnostic.read_text()
        self.assertNotIn('SECRET_CONFIG_CONTENT',data)
        self.assertEqual(json.loads(data)['exception_type'],'JSONDecodeError')

    def test_new_pythonw_broker_starts_after_exact_old_process_and_lock_exit(self):
        import msvcrt,win32api,win32event
        process,_=self.launch()
        first=self.connect_status()
        self.clients[0].close()
        handle=self.actual_processes[-1]
        win32api.TerminateProcess(handle,0)
        self.assertEqual(win32event.WaitForSingleObject(handle,5000),win32event.WAIT_OBJECT_0)
        process.wait(timeout=5)
        deadline=time.monotonic()+3
        while True:
            with (self.folder/'broker'/'controller.lock').open('r+b') as lock:
                try:
                    msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
                except OSError:
                    if time.monotonic()>=deadline:
                        raise
                else:
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(),msvcrt.LK_UNLCK,1)
                    break
            time.sleep(.025)
        _,diagnostic=self.launch('replacement')
        second=self.connect_status()
        self.assertNotEqual(second['broker_pid'],first['broker_pid'])
        self.assertEqual(json.loads(diagnostic.read_text())['pid'],second['broker_pid'])
        self.assertFalse(any((self.folder/'broker').glob('owned-test-profile-*')))


if __name__=='__main__':
    unittest.main()
