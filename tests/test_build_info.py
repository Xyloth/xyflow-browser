from pathlib import Path
import tempfile
import unittest
from browser_workstation.build_info import source_identity,build_status


class BuildIdentityTests(unittest.TestCase):
    def test_source_change_is_reported_without_restarting_anything(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); package=root/'browser_workstation';package.mkdir()
            for path in (package/'core.py',package/'backend-entry.mjs',root/'run_broker.py',root/'run_mcp.py'):
                path.write_text('first',encoding='utf-8')
            original=source_identity(root)
            self.assertTrue(build_status(root,original)['source_matches_startup'])
            (package/'core.py').write_text('second',encoding='utf-8')
            status=build_status(root,original)
            self.assertTrue(status['restart_required'])
            self.assertEqual(status['startup_source_sha256'],original)

    def test_missing_required_source_is_explicit(self):
        with tempfile.TemporaryDirectory() as directory:
            status=build_status(directory,'previous')
            self.assertIsNone(status['current_source_sha256'])
            self.assertTrue(status['restart_required'])
