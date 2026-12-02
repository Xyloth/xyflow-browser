"""Release self-description must never mislabel source drift as installed currency."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from browser_workstation import __version__
from browser_workstation.build_info import build_status, release_status, source_identity
from browser_workstation.ipc import METHODS


class ReleaseStatusTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.package = self.root/'browser_workstation'
        self.package.mkdir()
        self.version_file = self.package/'__init__.py'
        self.version_file.write_text('__version__ = "0.3.1"\n')
        for path in (self.package/'core.py', self.package/'backend-entry.mjs',
                     self.root/'run_broker.py', self.root/'run_mcp.py'):
            path.write_text('fixture')
        (self.root/'evidence').mkdir()
        self.digest = source_identity(self.root)
        self.pointer = {'version':'0.3.1', 'production_source_sha256':self.digest,
                        'release_evidence':'evidence/RELEASE-0.3.1-20261127.json'}
        self.record = {'product':'XyFlow Browser', 'version':'0.3.1',
                       'production_source_sha256':self.digest,
                       'status':'installed_connected_verified'}

    def save(self):
        (self.root/'CURRENT-RELEASE.json').write_text(json.dumps(self.pointer))
        (self.root/'evidence/RELEASE-0.3.1-20261127.json').write_text(json.dumps(self.record))

    def status(self, running_version='0.3.1'):
        return release_status(self.root, self.digest, running_version)

    def test_matching_pointer_record_running_and_disk_is_verified(self):
        self.save()
        status = self.status()
        self.assertTrue(status['release']['latest_verified'])
        self.assertEqual(status['running_version'], '0.3.1')
        self.assertEqual(status['on_disk_version'], '0.3.1')
        self.assertEqual(status['tool_count'], 29)
        self.assertEqual(set(status['tool_names']), {('browser_report_feedback' if method == 'feedback_report' else 'browser_'+method) for method in METHODS})
        self.assertIn('observed_uid_targets', status['capability_ids'])
        self.assertIn('state_snapshot_v2', status['capability_ids'])
        self.assertIn('document_write_editor_identity', status['capability_ids'])
        # A short Windows TEMP alias and its full path identify the same root.
        self.assertEqual(status['notes_path'], str(self.root.resolve()/'UPDATES.md'))
        self.assertTrue(status['catalog_refresh']['cached_tool_schemas_may_be_older'])
        self.assertFalse(status['catalog_refresh']['automatic_refresh_or_restart_performed'])

    def test_no_pointer_is_unverified_without_breaking_status(self):
        status = self.status()
        self.assertFalse(status['release']['latest_verified'])
        self.assertEqual(status['release']['pointer_state'], 'missing')
        self.assertEqual(status['running_version'], '0.3.1')

    def test_matching_pointer_without_evidence_is_not_verified(self):
        self.save()
        (self.root/self.pointer['release_evidence']).unlink()
        status = self.status()
        self.assertFalse(status['release']['latest_verified'])
        self.assertEqual(status['release']['record_state'], 'missing')

    def test_source_edits_report_loaded_version_separately(self):
        self.save()
        self.version_file.write_text('__version__ = "0.4.0"\n')
        status = self.status()
        self.assertEqual(status['running_version'], '0.3.1')
        self.assertEqual(status['on_disk_version'], '0.4.0')
        self.assertTrue(status['release']['running_source_matches_release'])
        self.assertFalse(status['release']['on_disk_source_matches_release'])
        self.assertFalse(status['release']['latest_verified'])

    def test_matching_version_with_modified_source_still_unverified(self):
        self.save()
        (self.package/'core.py').write_text('edited source')
        status = self.status()
        self.assertTrue(status['release']['on_disk_version_matches_release'])
        self.assertFalse(status['release']['on_disk_source_matches_release'])
        self.assertFalse(status['release']['latest_verified'])

    def test_old_loaded_version_cannot_claim_latest_even_with_equal_hash_argument(self):
        self.save()
        status = self.status('0.2.0')
        self.assertFalse(status['release']['running_version_matches_release'])
        self.assertFalse(status['release']['latest_verified'])

    def test_pointer_future_hash_does_not_relabel_running_source(self):
        self.pointer['production_source_sha256'] = 'a'*64
        self.record['production_source_sha256'] = 'a'*64
        self.save()
        self.assertFalse(self.status()['release']['latest_verified'])
        self.assertFalse(self.status()['release']['running_source_matches_release'])

    def test_unverified_mismatched_or_wrong_product_record_is_not_accepted(self):
        for key, value in [('status','prepared'),('product','Other'),('version','0.2.0'),
                           ('production_source_sha256','f'*64)]:
            with self.subTest(key=key):
                saved = self.record[key]
                self.record[key] = value
                self.save()
                status = self.status()
                self.assertFalse(status['release']['latest_verified'])
                self.assertEqual(status['release']['record_state'],'mismatch_or_unverified')
                self.record[key] = saved

    def test_strict_pointer_rejects_unknown_fields_invalid_types_and_paths(self):
        invalid = [
            {'secret':'PRIVATE-TEXT'}, {'version':123}, {'version':'0.3.1/../../private'},
            {'production_source_sha256':'a'*63}, {'production_source_sha256':True},
            {'release_evidence':'../../private/secret.json'},
            {'release_evidence':'C:/private/secret.json'},
            {'release_evidence':'evidence/RELEASE-0.2.0-20261127.json'},
            {'release_evidence':'evidence/RELEASE-0.3.1-20261127.json:private'},
        ]
        for changed in invalid:
            with self.subTest(changed=changed):
                pointer = {**self.pointer, **changed}
                (self.root/'CURRENT-RELEASE.json').write_text(json.dumps(pointer))
                status = self.status()
                self.assertFalse(status['release']['latest_verified'])
                self.assertEqual(status['release']['pointer_state'],'invalid')
                self.assertNotIn('PRIVATE-TEXT', json.dumps(status))
                self.assertNotIn('release_evidence_path', status['release'])

    def test_bounded_invalid_json_duplicate_keys_and_large_pointer_fail_closed(self):
        for raw in [b'{SECRET-BROKEN',b'[]',b'\xff', b' '*32769,
                    b'{"version":"0.3.1","version":"0.3.1"}']:
            with self.subTest(raw_length=len(raw)):
                (self.root/'CURRENT-RELEASE.json').write_bytes(raw)
                status = self.status()
                self.assertFalse(status['release']['latest_verified'])
                self.assertEqual(status['release']['pointer_state'],'invalid_or_unreadable')
                self.assertNotIn('SECRET-BROKEN',json.dumps(status))

    def test_evidence_size_is_bounded(self):
        self.save()
        (self.root/self.pointer['release_evidence']).write_bytes(b' '*262145)
        status = self.status()
        self.assertFalse(status['release']['latest_verified'])
        self.assertEqual(status['release']['record_state'],'invalid_or_unreadable')

    def test_on_disk_version_is_never_executed(self):
        self.save()
        self.version_file.write_text('raise RuntimeError("must not execute")\n__version__ = "0.3.1"\n')
        self.assertEqual(self.status()['on_disk_version'],'0.3.1')
        self.version_file.write_text('__version__ = __import__("untrusted").version\n')
        self.assertIsNone(self.status()['on_disk_version'])
        self.assertEqual(self.status()['running_version'],'0.3.1')

    def test_missing_duplicated_or_oversized_version_declaration_is_unknown(self):
        self.save()
        for source in ['', '__version__="0.3.1"\n__version__="0.3.1"', ' '*4097]:
            self.version_file.write_text(source)
            self.assertIsNone(self.status()['on_disk_version'])
            self.assertFalse(self.status()['release']['latest_verified'])

    def test_result_is_bounded_and_does_not_expose_record_payloads(self):
        self.record['private_notes'] = 'PRIVATE-EVIDENCE-CONTENT'
        self.save()
        status = self.status()
        data = json.dumps(status)
        self.assertNotIn('PRIVATE-EVIDENCE-CONTENT', data)
        self.assertLess(len(data), 8192)

    def test_reuses_already_computed_build_status(self):
        self.save()
        current = build_status(self.root,self.digest)
        with patch('browser_workstation.build_info.source_identity',side_effect=AssertionError('unnecessary second hash')):
            self.assertTrue(release_status(self.root,self.digest,'0.3.1',current)['release']['latest_verified'])


@unittest.skipUnless(os.name == 'nt', 'Windows broker status protocol')
class OwnedLegacyStatusTests(unittest.TestCase):
    def test_existing_status_request_gets_metadata_without_connecting_chrome(self):
        # Reuse the owned-private-pipe lifecycle fixture, not the enrolled broker.
        from tests.test_broker_launch import PythonwLaunchTests
        fixture = PythonwLaunchTests(methodName='test_actual_pythonw_status_from_foreign_directory_without_browser')
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        fixture.launch()
        status = fixture.connect_status()  # Legacy wire request: status with {}.
        self.assertEqual(status['product']['running_version'],__version__)
        self.assertEqual(status['product']['tool_count'],29)
        self.assertTrue(Path(status['product']['notes_path']).is_absolute())
        self.assertEqual(status['browser_connection']['transport'],'not_started')
        self.assertEqual(status['browser_connection']['connection_gate']['attempt_count'],0)
        self.assertEqual(status['model_calls'],0)
        self.assertFalse(any((fixture.folder/'broker').glob('owned-test-profile-*')))
        self.assertIn('source_matches_startup',status['build'])


if __name__ == '__main__':
    unittest.main()
