"""Real isolated Chrome acceptance; run explicitly, never during unit discovery."""
from __future__ import annotations
import json
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from browser_workstation.backend import GoogleBackend
from browser_workstation.core import Controller
from browser_workstation.errors import BrowserError
from browser_workstation.fixtures import FixtureServer

def run():
    checks=[]
    def check(name, condition, detail=None):
        entry={'name':name,'passed':bool(condition)}
        if detail is not None:entry['detail']=detail
        checks.append(entry)
        print(json.dumps(entry),flush=True)
        if not condition:raise AssertionError(name)
    state=ROOT/'state'/('acceptance-'+uuid.uuid4().hex)
    state.mkdir(parents=True)
    backend=None;controller=None
    report={'kind':'real_isolated_chrome_plus_explicit_fault_injection',
            'user_profile_used':False,'user_chrome_restarted':False,'model_api_calls':0,
            'started_at':time.time(),'checks':checks}
    try:
        with FixtureServer() as fixture:
            backend=GoogleBackend({'project_root':str(ROOT),'state_dir':str(state/'browser'),
                'allowed_origins':[fixture.origin], 'allowed_file_roots':[str(ROOT/'fixtures')],
                'request_timeout':30,'startup_timeout':45})
            controller=Controller(backend,state/'ledger')
            def call(method,params=None,client='acceptance-agent'):
                return controller.dispatch(method,params or {},client)
            status=call('status')
            expected_url=fixture.origin+'/fixture'
            opened=call('open_page',{'url':expected_url,'expected_epoch':status['epoch'],'request_id':'open-fixture'})
            check('open_owned_fixture',opened.get('ok'),opened if not opened.get('ok') else None)
            pages=call('list_pages')
            check('list_real_pages',pages.get('ok'))
            page_id=opened['result']['id']
            initial_matches=[p for p in pages['pages'] if p.get('id')==page_id]
            check('created_page_id_matches_exact_owned_url',len(initial_matches)==1 and initial_matches[0]['url']==expected_url)
            identity=call('observe',{'page_id':page_id})
            fixture_target=identity.get('page',{}).get('target_id')
            check('created_fixture_has_stable_target',identity.get('ok') and identity['page']['url']==expected_url
                  and isinstance(fixture_target,str) and len(fixture_target)==64)
            def acquire():
                result=call('acquire',{'page_id':page_id,'ttl':120})
                if not result.get('ok'):raise AssertionError(result)
                return result
            lease=acquire()
            conflict=call('acquire',{'page_id':page_id},'competing-agent')
            check('second_agent_cannot_take_busy_tab',not conflict.get('ok') and conflict['error']['code']=='LEASE_BUSY')
            def action(method,extra,request_id,expect=None):
                obs=call('observe',{'page_id':page_id})
                if not obs.get('ok'):raise AssertionError(obs)
                check('owned_target_before_'+request_id,obs['page']['target_id']==fixture_target
                      and obs['page']['page_id']==page_id and obs['page']['url']==expected_url)
                args={'page_id':page_id,'lease_token':lease['lease_token'],'expected_epoch':obs['epoch'],
                      'observation_token':obs['observation_token'],'request_id':request_id,**extra}
                if expect:args['expect']=expect
                return call(method,args),args
            obs=call('observe',{'page_id':page_id})
            check('observe_page_identity',obs.get('ok') and obs['page']['url']==expected_url
                  and obs['page']['target_id']==fixture_target)
            before_reload=obs
            backend.execute('navigate',page_id,{'url':fixture.origin+'/fixture'})
            after_reload=call('observe',{'page_id':page_id})
            check('same_url_reload_changes_document_identity',before_reload['page']['url']==after_reload['page']['url'] and before_reload['page']['document_id']!=after_reload['page']['document_id'])
            stale_reload=call('click',{'page_id':page_id,'lease_token':lease['lease_token'],'expected_epoch':before_reload['epoch'],
                'observation_token':before_reload['observation_token'],'request_id':'click-stale-reload','target':{'role':'button','name':'Submit once'}})
            check('same_url_reload_blocks_old_observation',not stale_reload.get('ok') and fixture.count==0)
            result,_=action('fill',{'target':{'role':'textbox','name':'Recipient'},'value':'Synthetic Test User'},'fill-recipient')
            check('fill_real_input',result.get('ok'),result if not result.get('ok') else None)
            dummy_secret='SYNTHETIC-ONLY-'+uuid.uuid4().hex
            result,_=action('fill',{'target':{'role':'textbox','name':'Dummy password'},'value':dummy_secret},'fill-dummy-password')
            check('fill_owned_password_input',result.get('ok'))
            check('password_value_not_returned_in_observation',dummy_secret not in json.dumps(call('observe',{'page_id':page_id})))
            result,_=action('upload',{'target':{'role':'button','name':'Attach fixture'},'file_path':str(ROOT/'fixtures'/'upload.txt')},'upload-fixture',{'text':'File selected'})
            check('upload_real_fixture_file',result.get('ok'),result if not result.get('ok') else None)
            result,_=action('click',{'target':{'role':'button','name':'Delayed action'}},'click-delayed',{'text':'Delayed action completed'})
            check('dynamic_element_action_verified',result.get('ok'))
            result,_=action('click',{'target':{'role':'button','name':'Submit once'}},'submit-1',{'text':'Submission recorded: 1'})
            check('submit_postcondition_verified',result.get('ok') and result.get('verification')=='postcondition_passed',result if not result.get('ok') else None)
            check('fixture_received_exactly_one_submission',fixture.count==1)
            shot=call('screenshot',{'page_id':page_id})
            check('screenshot_artifact',shot.get('ok'))
            old_observation=call('observe',{'page_id':page_id})
            disconnected=call('reconnect')
            check('transport_reconnect_succeeded',disconnected.get('ok'))
            stale=call('navigate',{'page_id':page_id,'lease_token':lease['lease_token'],
                'expected_epoch':old_observation['epoch'],'observation_token':old_observation['observation_token'],
                'request_id':'old-epoch-navigation','url':fixture.origin+'/next'})
            check('old_epoch_rejected_after_reconnect',not stale.get('ok') and stale['error']['code']=='STALE_EPOCH')
            pages=call('list_pages');check('list_pages_after_transport_restart',pages.get('ok'))
            matches=[p for p in pages['pages'] if p['url']==expected_url]
            check('owned_fixture_url_unique_after_restart',len(matches)==1)
            old_page_id=page_id
            page_id=matches[0]['id']
            rebound=call('observe',{'page_id':page_id})
            check('browser_tab_survived_transport_restart',rebound.get('ok')
                  and rebound['page']['target_id']==fixture_target and rebound['page']['url']==expected_url)
            report['page_id_changed_on_reconnect']=page_id!=old_page_id
            lease=acquire()
            original_execute=backend.execute
            def execute_then_lose_response(operation,pid,args):
                result=original_execute(operation,pid,args)
                if operation=='click':raise BrowserError('TIMEOUT','Injected response loss after real browser input',ambiguous=True)
                return result
            backend.execute=execute_then_lose_response
            uncertain,args=action('click',{'target':{'role':'button','name':'Submit once'}},'submit-response-lost')
            backend.execute=original_execute
            deadline=time.monotonic()+5
            while fixture.count<2 and time.monotonic()<deadline:time.sleep(.05)
            check('lost_response_classified_unknown',not uncertain.get('ok') and uncertain['receipt']['state']=='unknown')
            replay=call('click',args)
            check('uncertain_mutation_not_replayed',replay.get('replayed') and not replay.get('dispatched') and fixture.count==2)
            receipt=call('receipt',{'request_id':'submit-response-lost'})
            check('unknown_receipt_available',receipt.get('ok') and receipt['receipt']['dispatch_attempts']==1)
            observed=call('observe',{'page_id':page_id})
            reconciled=call('reconcile',{'request_id':'submit-response-lost',
                'observed_outcome':'succeeded','page_id':page_id,'expected_epoch':observed['epoch'],
                'observation_token':observed['observation_token'],'expect':{'text':'Submission recorded: 2'}})
            check('unknown_action_reconciled_from_real_postcondition',reconciled.get('ok'),reconciled if not reconciled.get('ok') else None)
            paused=call('pause');check('pause_control_works',paused.get('ok'))
            denied=call('acquire',{'page_id':page_id})
            check('paused_controller_blocks_mutations',denied.get('error',{}).get('code')=='PAUSED')
            check('paused_controller_allows_observation',call('observe',{'page_id':page_id}).get('ok'))
            call('resume');lease=acquire()
            navigation,_=action('navigate',{'url':fixture.origin+'/next'},'navigate-next',{'text':'Navigation verified'})
            check('navigation_postcondition_verified',navigation.get('ok') and navigation.get('verification')=='postcondition_passed')
            expected_url=fixture.origin+'/next'
            # Backend is not restarted here: reconstruct only the coordinator and reopen its journal.
            saved_close=backend.close;backend.close=lambda:None
            controller.close();backend.close=saved_close
            controller=Controller(backend,state/'ledger')
            recovered=controller.dispatch('receipt',{'request_id':'submit-response-lost'},'acceptance-agent')
            check('coordinator_restart_preserves_reconciled_receipt',recovered.get('ok') and recovered['receipt']['state']=='succeeded')
            replay=controller.dispatch('click',args,'acceptance-agent')
            check('restart_cannot_duplicate_uncertain_submission',replay.get('replayed') and not replay.get('dispatched') and fixture.count==2)
            check('final_submission_count_two',fixture.count==2)
            journal_files=list((state/'ledger').glob('actions.sqlite*'))
            check('dummy_password_absent_from_durable_journal',all(dummy_secret.encode() not in p.read_bytes() for p in journal_files))
            report['success']=True
    except Exception as exc:
        report['success']=False
        report['failure_type']=type(exc).__name__
        raise
    finally:
        if controller:controller.close()
        elif backend:backend.close()
        report['finished_at']=time.time()
        output=ROOT/'evidence'/('isolated-browser-'+time.strftime('%Y%m%d-%H%M%S')+'.json')
        output.write_text(json.dumps(report,indent=2),encoding='utf-8')
        print('REPORT '+str(output),flush=True)
if __name__=='__main__':run()
