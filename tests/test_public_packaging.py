"""Publication checks use disposable Git repositories, never the active broker."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import audit_public_tree
import package_release


class PublicPackagingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='xyflow package test ')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'repo'
        self.root.mkdir()
        self.git('init', '-q')
        self.git('config', 'user.name', 'Fixture Author')
        self.git('config', 'user.email', 'fixture@example.test')
        self.git('config', 'core.autocrlf', 'false')
        self.git('config', 'core.symlinks', 'false')
        (self.root / 'package.json').write_text('{"version":"0.4.1"}\n')
        (self.root / 'README.md').write_text('Reviewed source\n')
        self.commit()
        self.addCleanup(patch.stopall)
        patch.object(package_release, 'ROOT', self.root).start()
        patch.object(audit_public_tree, 'ROOT', self.root).start()

    def git(self, *args, input=None):
        return subprocess.run(['git', '-C', str(self.root), *args], input=input,
                              check=True, capture_output=True).stdout

    def commit(self):
        self.git('add', '--all')
        self.git('commit', '-q', '-m', 'Fixture snapshot')

    def package(self):
        with patch.object(sys, 'argv', ['package_release', '--output', str(self.root / 'dist')]):
            with contextlib.redirect_stdout(io.StringIO()):
                package_release.main()
        return self.root / 'dist' / 'xyflow-browser-0.4.1-windows-source.zip'

    def test_clean_package_has_matching_manifest_and_reproducible_bytes(self):
        target = self.package()
        first = target.read_bytes()
        with zipfile.ZipFile(target) as archive:
            prefix = 'xyflow-browser-0.4.1/'
            manifest = json.loads(archive.read(prefix + 'SOURCE-MANIFEST.json'))
            self.assertEqual(manifest['git_commit'], self.git('rev-parse', 'HEAD').decode().strip())
            for name, digest in manifest['files'].items():
                self.assertEqual(hashlib.sha256(archive.read(prefix + name)).hexdigest(), digest)
            self.assertEqual(set(manifest['files']), {'package.json', 'README.md'})
        self.assertEqual(self.package().read_bytes(), first)
        self.assertIn(hashlib.sha256(first).hexdigest(), (self.root / 'dist' / 'SHA256SUMS.txt').read_text())

    def test_untracked_local_state_never_enters_archive(self):
        (self.root / 'state').mkdir()
        (self.root / 'state' / 'session.json').write_text('SYNTHETIC_PRIVATE_STATE')
        (self.root / '.env').write_text('SYNTHETIC_PRIVATE_CONFIGURATION')
        with zipfile.ZipFile(self.package()) as archive:
            self.assertFalse(any('/state/' in name or name.endswith('/.env') for name in archive.namelist()))
            self.assertNotIn(b'SYNTHETIC_PRIVATE', b''.join(archive.read(name) for name in archive.namelist()))

    def test_dirty_tracked_source_requires_reviewed_commit(self):
        (self.root / 'README.md').write_text('Changed source')
        with self.assertRaisesRegex(SystemExit, 'Commit the reviewed'):
            self.package()
        self.assertFalse((self.root / 'dist').exists())

    def test_worktree_race_cannot_change_packaged_commit(self):
        reviewed = self.git('show', 'HEAD:README.md')
        original_git = package_release.git
        def race(*args):
            answer = original_git(*args)
            if args and args[0] == 'status':
                (self.root / 'README.md').write_text('SYNTHETIC_UNREVIEWED_DRIFT')
            return answer
        with patch.object(package_release, 'git', side_effect=race):
            with zipfile.ZipFile(self.package()) as archive:
                self.assertEqual(archive.read('xyflow-browser-0.4.1/README.md'), reviewed)

    def test_failed_archive_write_preserves_previous_completed_artifact(self):
        target = self.package()
        previous = target.read_bytes()
        with patch.object(zipfile.ZipFile, 'writestr', side_effect=RuntimeError('fixture write failure')):
            with self.assertRaisesRegex(RuntimeError, 'fixture write failure'):
                self.package()
        self.assertEqual(target.read_bytes(), previous)
        self.assertFalse(list((self.root / 'dist').glob('.xyflow-package-*')))

    def test_tracked_environment_file_is_rejected(self):
        (self.root / '.ENV.production').write_text('SYNTHETIC_CONFIGURATION')
        self.commit()
        with self.assertRaisesRegex(SystemExit, 'Publication audit rejected'):
            self.package()

    def test_tracked_symlink_is_rejected_without_reading_target(self):
        # core.symlinks=false makes the worktree representation a plain path file
        # on Windows, but the committed Git mode is still an actual symlink.
        target = b'../SYNTHETIC_OUTSIDE_TARGET'
        oid = self.git('hash-object', '-w', '--stdin', input=target).decode().strip()
        (self.root / 'outside.txt').write_bytes(target)
        self.git('update-index', '--add', '--cacheinfo', f'120000,{oid},outside.txt')
        self.git('commit', '-q', '-m', 'Synthetic symlink')
        self.assertFalse(self.git('status', '--porcelain', '--untracked-files=no').strip())
        with self.assertRaisesRegex(SystemExit, 'Publication audit rejected'):
            self.package()

    def test_tracked_manifest_cannot_be_silently_replaced(self):
        (self.root / 'SOURCE-MANIFEST.json').write_text('{}')
        self.commit()
        with self.assertRaisesRegex(SystemExit, 'generated; it must not be tracked'):
            self.package()

    def test_version_cannot_control_output_path(self):
        (self.root / 'package.json').write_text('{"version":"../../outside"}')
        self.commit()
        with self.assertRaisesRegex(SystemExit, 'numeric major.minor.patch'):
            self.package()
        self.assertFalse((self.root / 'dist').exists())

    def test_audit_reports_commit_ids_not_mutable_head_label(self):
        result = audit_public_tree.audit()
        self.assertTrue(result['passed'])
        self.assertEqual(result['checked_head'], self.git('rev-parse', 'HEAD').decode().strip())
        self.assertEqual(result['revision_ids'], [result['checked_head']])

    def test_audit_never_outputs_detected_private_value(self):
        private = 'SYNTHETIC_REPORT_LITERAL'
        (self.root / 'notes.txt').write_text(private)
        self.commit()
        result = audit_public_tree.audit(private_literals=[private])
        self.assertFalse(result['passed'])
        self.assertNotIn(private, json.dumps(result))
        self.assertEqual(result['violations'][0]['kind'], 'private_literal')

    def test_path_policy_covers_case_dotenv_and_sqlite_sidecars(self):
        for name in ['STATE/session.json', '.ENV', '.env.production', 'TEST-RESULTS/raw.json',
                     'db.SQLITE-wal', 'db.sqlite-shm', 'node_modules/module.js',
                     '../outside', 'C:/outside', 'dir\\outside', 'tab\tname', 'line\nname']:
            with self.subTest(name=name):
                self.assertIsNotNone(audit_public_tree.path_issue(name))
        self.assertEqual(audit_public_tree.path_issue('source.py', '160000'), 'nonregular_entry')
        self.assertIsNone(audit_public_tree.path_issue('docs/evidence-summary.json'))

    def test_quoted_unicode_git_names_are_decoded_exactly(self):
        (self.root / 'caf\u00e9.md').write_text('fixture')
        self.commit()
        entries = list(audit_public_tree.tree_entries('HEAD'))
        self.assertIn('caf\u00e9.md', [entry[3] for entry in entries])
        self.assertTrue(audit_public_tree.audit()['passed'])


if __name__ == '__main__':
    unittest.main()
