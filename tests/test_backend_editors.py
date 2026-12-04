"""Editor identity regression; opt-in real Chrome is owned and loopback only."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock

from browser_workstation.backend import GoogleBackend, _identity_diagnostics
from browser_workstation.errors import BrowserError
from tests.diagnose_editor_owned import EditorFixture

ROOT=Path(__file__).resolve().parents[1]


class IdentityDiagnosticTests(unittest.TestCase):
    def test_redacts_url_ids_free_text_and_unbounded_counts(self):
        self.assertEqual(_identity_diagnostics({'phase':'document_identity','reason':'frame_coverage_changed',
            'frame_count':2,'missing_context_count':True,'after_frame_count':10001,
            'url':'https://private.invalid/?token=secret','frame_id':'sensitive','message':'raw error'}),
            {'phase':'document_identity','reason':'frame_coverage_changed','frame_count':2})

    def test_malformed_diagnostics_do_not_mask_original_failure(self):
        for raw in (None, [], 'raw error', {'reason':'contains secret text','phase':'https://private.invalid'}):
            self.assertEqual(_identity_diagnostics(raw),{})

    def test_document_identity_failure_carries_only_bounded_diagnostics(self):
        backend=GoogleBackend()
        backend._browser_request=Mock(return_value={'ok':False,'error':'stale_snapshot',
            'diagnostics':{'phase':'document_identity','reason':'frame_coverage_changed',
                           'frame_count':2,'raw':'must not escape'}})
        with self.assertRaises(BrowserError) as error: backend._document_identity(1)
        self.assertEqual(error.exception.code,'stale_snapshot')
        self.assertEqual(error.exception.diagnostics,{'phase':'document_identity','reason':'frame_coverage_changed','frame_count':2})
        self.assertFalse(error.exception.ambiguous)

    def test_actual_helper_with_simulated_runtime_context_and_frame_races(self):
        result=subprocess.run(['node',str(ROOT/'tests'/'test_document_identity_helper.mjs')],
            cwd=ROOT,capture_output=True,text=True,timeout=20)
        self.assertEqual(result.returncode,0,result.stderr)
        checks=json.loads(result.stdout)['checks']
        self.assertEqual(len(checks),10)
        self.assertTrue(all(check['passed'] for check in checks))


@unittest.skipUnless(os.environ.get('WORKSTATION_OWNED_EDITOR')=='1','Explicit isolated editor audit only')
class OwnedEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture=EditorFixture().__enter__()
        cls.temp=tempfile.TemporaryDirectory(prefix='editor-regression-',dir=ROOT/'state',ignore_cleanup_errors=True)
        cls.backend=GoogleBackend({'project_root':str(ROOT),'state_dir':cls.temp.name,
            'allowed_origins':[cls.fixture.origin],'request_timeout':30})

    @classmethod
    def tearDownClass(cls):
        cls.backend.close();cls.fixture.__exit__();cls.temp.cleanup()

    def page(self,route): return self.backend.new_page(self.fixture.origin+route)['id']

    def policy_from_real_identity(self,raw):
        policy=GoogleBackend({'allowed_origins':[self.fixture.origin]})
        policy.mode='enrolled'  # Validates actual CDP evidence; never connects an enrolled browser.
        policy.web_scope='all_http_https'
        policy._browser_request=Mock(return_value=raw)
        return policy

    def test_document_write_editor_repeat_reads_and_input(self):
        page=self.page('/write')
        first=self.backend.observe(page)
        self.assertIn('Written editor content',first['snapshot'])
        for _ in range(3):
            fresh=self.backend.observe(page)
            self.assertEqual(first['document_id'],fresh['document_id'])
            self.assertEqual(first['epoch'],fresh['epoch'])
        raw=self.backend._browser_request('workstation/document_identity',{'pageId':page})
        self.assertEqual(self.policy_from_real_identity(raw)._document_identity(page)['document_id'],raw['document_id'])
        editor=next(e for e in fresh['elements'] if e['name']=='Editor body')
        self.backend.execute('fill',page,{'uid':editor['uid'],'value':'Owned editor input verified'})
        self.assertIn('Owned editor input verified',self.backend.observe(page)['snapshot'])

    def test_hidden_written_editor_does_not_block_raw_editor_read(self):
        page=self.page('/hidden-write')
        for _ in range(3):
            result=self.backend.observe(page)
            self.assertIn('Outer editor page',result['snapshot'])
            self.assertIn('Raw HTML',result['snapshot'])
            self.assertNotIn('Hidden editor content',result['snapshot'])

    def test_plain_blank_and_srcdoc_remain_readable(self):
        for route in ('/blank','/srcdoc'):
            with self.subTest(route=route):
                page=self.page(route);result=self.backend.observe(page)
                self.assertEqual(len(result['frames']),2)
                raw=self.backend._browser_request('workstation/document_identity',{'pageId':page})
                self.policy_from_real_identity(raw)._document_identity(page)

    def test_real_opaque_sandbox_origin_remains_blocked_as_unverified(self):
        page=self.page('/opaque')
        raw=self.backend._browser_request('workstation/document_identity',{'pageId':page})
        with self.assertRaises(BrowserError) as error:
            self.policy_from_real_identity(raw)._document_identity(page)
        self.assertEqual(error.exception.code,'frame_identity_unverified')
        self.assertEqual(error.exception.diagnostics, {
            'phase': 'document_identity', 'reason': 'frame_origin_unverified',
            'target_id': raw['target_id'], 'document_id': raw['document_id'],
        })

    def test_actual_child_document_replacement_changes_identity_and_rejects_stale_key(self):
        page=self.page('/write');before=self.backend.observe(page)
        button=next(e for e in before['elements'] if e['name']=='Replace editor document')
        self.backend.execute('click',page,{'uid':button['uid']})
        after=self.backend.observe(page)
        self.assertEqual(before['target_id'],after['target_id'])
        self.assertNotEqual(before['document_id'],after['document_id'])
        self.assertIn('Replacement editor content',after['snapshot'])
        with self.assertRaises(BrowserError) as error:
            self.backend.execute('press_key',page,{'key':'Space','expected_document_id':before['document_id'],
                                                 'expected_target_id':before['target_id']})
        self.assertEqual(error.exception.code,'stale_snapshot');self.assertFalse(error.exception.ambiguous)

    def test_child_replacement_during_snapshot_is_still_a_real_document_race(self):
        page=self.page('/write');before=self.backend.observe(page)
        button=next(e for e in before['elements'] if e['name']=='Replace editor document')
        original=self.backend._tool
        replaced=False
        def replace_before_snapshot(name,args,**kwargs):
            nonlocal replaced
            if name=='take_snapshot' and not replaced:
                replaced=True
                original('click',{'pageId':page,'uid':button['uid']},mutation=True)
            return original(name,args,**kwargs)
        self.backend._tool=replace_before_snapshot
        try:
            with self.assertRaises(BrowserError) as error: self.backend.observe(page)
            self.assertEqual(error.exception.code,'stale_snapshot')
            self.assertEqual(error.exception.diagnostics['reason'],'document_changed_during_snapshot')
        finally: self.backend._tool=original
        self.assertIn('Replacement editor content',self.backend.observe(page)['snapshot'])


if __name__=='__main__': unittest.main()
