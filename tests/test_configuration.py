from pathlib import Path
import json
import tempfile
import unittest
from browser_workstation.broker import load_config
from browser_workstation.backend import GoogleBackend
from browser_workstation.enrollment import prepare_plan,authorize_plan

class ConfigurationTests(unittest.TestCase):
    def test_prepare_does_not_enroll_or_create_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            target=Path(temporary)/'not-created'
            plan=prepare_plan(['https://example.com'],directory=target)
            self.assertFalse(plan['enabled'])
            self.assertFalse(target.exists())

    def test_explicit_approval_is_required(self):
        with tempfile.TemporaryDirectory() as temporary:
            plan=prepare_plan(['https://example.com'],directory=temporary)
            with self.assertRaises(ValueError):authorize_plan(plan)
            self.assertFalse(Path(plan['receipt_path']).exists())

    def test_authorized_plan_is_loadable_without_connecting(self):
        with tempfile.TemporaryDirectory() as temporary:
            plan=prepare_plan(['https://example.com'],directory=temporary)
            result=authorize_plan(plan,approved=True)
            self.assertFalse(result['chrome_connected'])
            backend=GoogleBackend(load_config(Path(plan['config_path'])))
            try:
                self.assertIsNone(backend._rpc)
                self.assertIsNone(backend._browser)
                self.assertEqual(backend.connection_status()['transport'],'not_started')
                self.assertEqual(backend.allowed_origins,{'https://example.com:443'})
            finally:backend.close()

    def test_existing_enrollment_cannot_be_silently_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            plan=prepare_plan(['https://example.com'],directory=temporary)
            authorize_plan(plan,approved=True)
            before=Path(plan['receipt_path']).read_bytes()
            with self.assertRaises(ValueError):authorize_plan(plan,approved=True)
            self.assertEqual(before,Path(plan['receipt_path']).read_bytes())

    def test_mode_and_missing_receipt_fail_before_browser_start(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/'config.json'
            for data in ({'mode':'other'},{'mode':'enrolled'}, {'mode':'enrolled','enrollment_path':'relative.json'}):
                path.write_text(json.dumps(data))
                with self.assertRaises(ValueError):load_config(path)

    def test_upload_roots_must_exist_and_be_absolute(self):
        with self.assertRaises(ValueError):prepare_plan(['https://example.com'],['missing-relative'])
        with self.assertRaises(Exception):prepare_plan(['file:///C:/'])
        with self.assertRaises(ValueError):prepare_plan([])

    def test_all_web_plan_is_explicit_and_still_not_connected(self):
        with tempfile.TemporaryDirectory() as temporary:
            plan=prepare_plan(directory=temporary,all_web=True)
            self.assertEqual(plan['web_scope'],'all_http_https')
            authorize_plan(plan,approved=True)
            backend=GoogleBackend(load_config(Path(plan['config_path'])))
            try:
                self.assertEqual(backend.web_scope,'all_http_https')
                self.assertIsNone(backend._rpc)
            finally:backend.close()

    def test_path_does_not_silently_broaden_to_origin(self):
        with self.assertRaises(ValueError):prepare_plan(['https://example.com/private'])

if __name__=='__main__':unittest.main()
