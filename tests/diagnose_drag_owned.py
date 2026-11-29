"""Owned loopback-only drag diagnostics. No user profile or external page."""
import json
from pathlib import Path
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import browser_workstation.capability_fixtures as fixtures
from browser_workstation.backend import GoogleBackend
from browser_workstation.errors import BrowserError

fixtures.EXERCISE = fixtures.EXERCISE.replace('</script>', '''
const diag=document.createElement('p');diag.id='diag';document.body.append(diag);
for(const kind of ['dragstart','dragenter','dragover','drop','dragend','mousedown','mouseup','mousemove'])
 document.addEventListener(kind,e=>{diag.textContent+=' '+kind+':'+(e.target.id||e.target.tagName)+':'+(e.dataTransfer?.getData('text/plain')||'')},true);
document.addEventListener('keydown',()=>record('arrow'),true);
</script>''')

with fixtures.CapabilityFixture() as fixture:
    backend=GoogleBackend({'project_root':str(ROOT),'mode':'test','allowed_origins':[fixture.origin],
                           'state_dir':str(ROOT/'state'/('drag-diagnostic-'+uuid.uuid4().hex)),
                           'request_timeout':30,'startup_timeout':45})
    try:
        page=backend.new_page(fixture.origin+'/exercise')['id']
        before=backend.observe(page)
        source=next(e['uid'] for e in before['elements'] if e['role']=='button' and e['name']=='Drag source')
        target=next(e['uid'] for e in before['elements'] if e['role']=='region' and e['name']=='Drop zone 2')
        print(json.dumps(backend.execute('drag',page,{'from_uid':source,'to_uid':target,
            'expected_document_id':before['document_id'],'expected_target_id':before['target_id']})))
        print(backend.observe(page)['snapshot'])
        print('COUNTS',fixture.counts)
        assert fixture.counts.get('drag') == 1, 'Native drag payload did not reach the original offscreen destination'
        print(json.dumps(backend.execute('screenshot',page,{})))
        before=backend.observe(page)
        original_tool=backend._tool
        injected=False
        def navigate_before_queued_input(name,args,**kwargs):
            global injected
            if name == 'guarded_press_key' and not injected:
                injected=True
                original_tool('navigate_page', {'pageId':page,'url':fixture.origin+'/replacement',
                    'type':'url','handleBeforeUnload':'dismiss','timeout':15000}, mutation=True)
            return original_tool(name,args,**kwargs)
        backend._tool=navigate_before_queued_input
        try:
            backend.execute('press_key',page,{'key':'Space','expected_document_id':before['document_id'],
                'expected_target_id':before['target_id']})
            raise AssertionError('Replacement document received stale key request')
        except BrowserError as error:
            assert error.code == 'stale_snapshot' and not error.ambiguous, str(error)
        finally:
            backend._tool=original_tool
        time.sleep(0.1)
        assert fixture.counts.get('arrow',0) == 0, 'A key event reached the replacement document'
        after=backend.observe(page)
        assert after['url'] == fixture.origin+'/replacement'
        print(json.dumps({'check':'navigation_between_python_preflight_and_queued_input','passed':True,
                          'replacement_document_key_events':0}))
        backend.execute('press_key',page,{'key':'Space','expected_document_id':after['document_id'],
            'expected_target_id':after['target_id']})
        time.sleep(0.1)
        assert fixture.counts.get('arrow') == 1, 'The replacement document event counter was not functioning'
        print(json.dumps({'check':'fresh_key_positive_control','passed':True,'key_events':1}))
        # Put the endpoints farther apart than the viewport. This exercises
        # the actual helper's preparation failure, not a mocked envelope.
        fixtures.EXERCISE = fixtures.EXERCISE.replace('<style>',
            '<style>#drop { margin-top: 1400px !important; }')
        backend.execute('navigate',page,{'url':fixture.origin+'/far-endpoints'})
        far=backend.observe(page)
        source=next(e['uid'] for e in far['elements'] if e['role']=='button' and e['name']=='Drag source')
        target=next(e['uid'] for e in far['elements'] if e['role']=='region' and e['name']=='Drop zone 2')
        try:
            backend.execute('drag',page,{'from_uid':source,'to_uid':target,
                'expected_document_id':far['document_id'],'expected_target_id':far['target_id']})
            raise AssertionError('Far endpoints were incorrectly reported as draggable')
        except BrowserError as error:
            assert error.code == 'drag_not_visible' and not error.ambiguous, str(error)
        far_after=backend.observe(page)
        assert 'dragstart:' not in far_after['snapshot'] and 'mousedown:' not in far_after['snapshot'], far_after['snapshot']
        assert fixture.counts.get('drag') == 1, 'A second drag was sent despite failed preparation'
        print(json.dumps({'check':'far_endpoint_preparation_failure_before_input','passed':True,
                          'dragstart_events':0,'mouse_down_events':0,'ambiguous':False}))
        backend.execute('press_key',page,{'key':'Space','expected_document_id':far_after['document_id'],
            'expected_target_id':far_after['target_id']})
        time.sleep(0.1)
        assert fixture.counts.get('arrow') == 2, 'Fresh keyboard fallback did not reach the document'
        print(json.dumps({'check':'keyboard_after_real_pre_input_drag_failure','passed':True,'new_key_events':1}))
    finally:
        backend.close()


