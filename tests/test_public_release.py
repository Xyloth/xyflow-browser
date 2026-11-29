"""A source release must not claim that a recipient's browser was enrolled."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from browser_workstation.build_info import release_status, source_identity


class PublicReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        package = self.root / 'browser_workstation'
        package.mkdir()
        (package / '__init__.py').write_text('__version__ = "0.4.1"\n')
        for path in (package / 'core.py', package / 'backend-entry.mjs',
                     self.root / 'run_broker.py', self.root / 'run_mcp.py'):
            path.write_text('fixture')
        self.digest = source_identity(self.root)
        self.pointer = {
            'version': '0.4.1', 'production_source_sha256': self.digest,
            'release_evidence': 'evidence/RELEASE-0.4.1-20261129.json',
        }
        self.record = {
            'product': 'XyFlow Browser', 'version': '0.4.1',
            'production_source_sha256': self.digest,
            'status': 'source_release_verified',
        }
        (self.root / 'evidence').mkdir()

    def save(self):
        (self.root / 'CURRENT-RELEASE.json').write_text(json.dumps(self.pointer))
        (self.root / self.pointer['release_evidence']).write_text(json.dumps(self.record))

    def status(self):
        return release_status(self.root, self.digest, '0.4.1')['release']

    def test_public_source_is_verifiable_without_claiming_connection(self):
        self.save()
        status = self.status()
        self.assertTrue(status['latest_verified'])
        self.assertEqual(status['validation_scope'], 'source_release')
        self.assertEqual(status['integrity_basis'], 'local_sha256_consistency')
        self.assertFalse(status['connection_verified'])
        self.assertFalse(status['recorded_connection_verified'])

    def test_source_metadata_cannot_inject_live_connection_claim(self):
        self.record.update(connection_verified=True, validation_scope='live',
                           signature='PRIVATE-ARBITRARY-PAYLOAD')
        self.save()
        status = self.status()
        self.assertFalse(status['connection_verified'])
        self.assertFalse(status['recorded_connection_verified'])
        self.assertEqual(status['validation_scope'], 'source_release')
        self.assertNotIn('PRIVATE-ARBITRARY-PAYLOAD', json.dumps(status))

    def test_historical_installed_record_is_explicitly_historical(self):
        self.record['status'] = 'installed_connected_verified'
        self.save()
        status = self.status()
        self.assertTrue(status['latest_verified'])
        self.assertTrue(status['recorded_connection_verified'])
        self.assertFalse(status['connection_verified'])
        self.assertEqual(status['validation_scope'], 'historical_installed_connection')

    def test_unrecognized_or_prepared_source_status_stays_unverified(self):
        for value in ['prepared', 'source_packaged', 'verified', None, 1, False]:
            with self.subTest(value=value):
                self.record['status'] = value
                self.save()
                status = self.status()
                self.assertFalse(status['latest_verified'])
                self.assertEqual(status['validation_scope'], 'unverified')
                self.assertFalse(status['connection_verified'])

    def test_source_only_record_retains_exact_product_version_digest_checks(self):
        for key, value in [('product', 'Other'), ('version', '0.4.0'),
                           ('production_source_sha256', 'f' * 64)]:
            with self.subTest(key=key):
                original = self.record[key]
                self.record[key] = value
                self.save()
                self.assertFalse(self.status()['latest_verified'])
                self.record[key] = original

    def test_changed_source_cannot_claim_release_even_when_version_matches(self):
        self.save()
        (self.root / 'browser_workstation' / 'core.py').write_text('changed')
        status = self.status()
        self.assertFalse(status['latest_verified'])
        self.assertFalse(status['on_disk_source_matches_release'])
        self.assertFalse(status['connection_verified'])

    def test_wrong_startup_or_running_version_is_unverified(self):
        self.save()
        for digest, version in [('0' * 64, '0.4.1'), (self.digest, '0.4.0')]:
            status = release_status(self.root, digest, version)['release']
            self.assertFalse(status['latest_verified'])
            self.assertFalse(status['connection_verified'])

    def test_public_record_never_starts_a_process(self):
        self.save()
        with patch('subprocess.Popen', side_effect=AssertionError('must remain local/read-only')):
            self.assertTrue(self.status()['latest_verified'])


if __name__ == '__main__':
    unittest.main()
