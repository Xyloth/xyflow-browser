"""Real two-client MCP/Chrome endurance and helper-crash acceptance.

Only owned headless Chrome, unique pipe/state and synthetic local fixtures.
Uses repeated real input and exact server-side submission counts. Helper kills
are actual process termination; no user application or profile is touched.
"""
from __future__ import annotations
import argparse
import asyncio
import json
from pathlib import Path
import statistics
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from browser_workstation.backend import GoogleBackend
from browser_workstation.core import Controller
from browser_workstation.fixtures import FixtureServer
from browser_workstation.ipc import PipeServer
from integration_mcp_owned import adapter, call


async def run(cycles=24, idle_seconds=95):
    report={'kind':'real_two_stdio_clients_owned_chrome_endurance_with_actual_helper_crashes',
        'started_at':time.time(),'model_calls':0,'user_profile_used':False,
        'user_applications_restarted':False,'cycles':cycles,'checks':[], 'check_count':0,
        'helper_processes_terminated':0,'actual_submissions':0,
        'real_idle_seconds':idle_seconds}
    timings=[]
    def check(name,condition):
        report['check_count']+=1
        if not condition:
            report['checks'].append({'name':name,'passed':False})
            raise AssertionError(name)
    def milestone(name):
        report['checks'].append({'name':name,'passed':True})
        print(json.dumps({'milestone':name,'checks':report['check_count']}),flush=True)
    state=ROOT/'state'/('soak-'+uuid.uuid4().hex);state.mkdir(parents=True)
    pipe=r'\\.\pipe\xyflow-browser-soak-'+uuid.uuid4().hex
    backend=controller=server=None
    browser_process=None
    try:
        with FixtureServer() as fixture:
            backend=GoogleBackend({'project_root':str(ROOT),'state_dir':str(state/'backend'),
                'allowed_origins':[fixture.origin],'allowed_file_roots':[],
                'request_timeout':15,'startup_timeout':45})
            controller=Controller(backend,state/'ledger')
            server=PipeServer(controller.dispatch,pipe,
                identity_path=state/'identities.sqlite',recovery_handler=controller.recover_client).start()
            async with adapter(pipe,'soak-a') as a, adapter(pipe,'soak-b') as b:
                sessions=[a,b]; urls=[fixture.origin+'/fixture?actor=a',fixture.origin+'/fixture?actor=b']
                identities=[]
                for index,session in enumerate(sessions):
                    status=await call(session,'status')
                    opened=await call(session,'open_page',{'url':urls[index],
                        'expected_epoch':status['epoch'],'request_id':'soak-open-'+str(index)})
                    check('open_'+str(index),opened.get('ok'))
                    observed=await call(session,'observe',{'page_id':opened['result']['id']})
                    check('initial_identity_'+str(index),observed.get('ok'))
                    identities.append(observed['page']['target_id'])
                browser_process=backend._browser
                total=0
                for cycle in range(cycles):
                    if cycle==2 and idle_seconds:
                        milestone('begin_real_default_idle_timeout_wait')
                        await asyncio.sleep(idle_seconds)
                        for session in sessions:
                            recovered_idle=await call(session,'status')
                            check('first_request_after_real_idle_succeeds',recovered_idle.get('ok'))
                        milestone('both_clients_recovered_after_real_idle')
                    pages=await call(a,'list_pages');check('list_'+str(cycle),pages.get('ok'))
                    ids=[]
                    for url in urls:
                        matches=[p['id'] for p in pages['pages'] if p['url']==url]
                        check('unique_owned_target',len(matches)==1);ids.append(matches[0])
                    # Both independent MCP child processes contend for one tab.
                    contested=await asyncio.gather(*(call(s,'acquire',{'page_id':ids[0],'ttl':120}) for s in sessions))
                    winners=[i for i,r in enumerate(contested) if r.get('ok')]
                    check('exactly_one_lease_winner',len(winners)==1)
                    loser=1-winners[0]
                    check('competing_agent_gets_busy',contested[loser].get('error',{}).get('code')=='LEASE_BUSY')
                    winner=winners[0]
                    released=await call(sessions[winner],'release',{'page_id':ids[0],'lease_token':contested[winner]['lease_token']})
                    check('release_contested_lease',released.get('ok'))
                    for index,session in enumerate(sessions):
                        page_id=ids[index]
                        lease=await call(session,'acquire',{'page_id':page_id,'ttl':120})
                        check('acquire_owned_tab',lease.get('ok'))
                        async def mutate(method,extra,request_id):
                            observed=await call(session,'observe',{'page_id':page_id})
                            check('observe_owned_target',observed.get('ok') and observed['page']['target_id']==identities[index] and observed['page']['url']==urls[index])
                            args={'page_id':page_id,'lease_token':lease['lease_token'],
                                'expected_epoch':observed['epoch'],'observation_token':observed['observation_token'],
                                'request_id':request_id,**extra}
                            start=time.monotonic(); result=await call(session,method,args);timings.append(time.monotonic()-start)
                            return result,args
                        prefix=f'soak-{cycle}-{index}'
                        filled,_=await mutate('fill',{'target':{'role':'textbox','name':'Recipient'},
                            'value':prefix},prefix+'-fill')
                        check('fill',filled.get('ok'))
                        total+=1
                        clicked,args=await mutate('click',{'target':{'role':'button','name':'Submit once'},
                            'expect':{'text':f'Submission recorded: {total}'}},prefix+'-click')
                        check('click_postcondition',clicked.get('ok') and clicked.get('verification')=='postcondition_passed')
                        check('exact_submission_count',fixture.count==total)
                        duplicate=await call(session,'click',args)
                        check('duplicate_receipt_not_action',duplicate.get('replayed') and not duplicate.get('dispatched') and fixture.count==total)
                        receipt=await call(session,'receipt',{'request_id':prefix+'-click'})
                        check('one_dispatch_in_ledger',receipt.get('ok') and receipt['receipt']['dispatch_attempts']==1)
                        check('release_owned_lease',(await call(session,'release',{'page_id':page_id,'lease_token':lease['lease_token']})).get('ok'))
                    report['actual_submissions']=fixture.count
                    if (cycle+1)%6==0 and cycle+1<cycles:
                        # Kill only the Popen helper owned by this unique fixture.
                        helper=backend._rpc.process
                        helper.terminate();helper.wait(timeout=10)
                        report['helper_processes_terminated']+=1
                        failed=await call(a,'list_pages')
                        check('helper_exit_is_not_implicitly_reconnected',not failed.get('ok') and
                            failed.get('recovery',{}).get('automatic_reconnect_allowed') is False)
                        reviewed=await call(a,'status')
                        check('explicit_reconnect_has_no_shared_work',reviewed.get('ok') and
                            not reviewed.get('leases') and reviewed['unresolved_actions']==0)
                        reconnected=await call(a,'reconnect')
                        check('explicit_owned_helper_reconnect',reconnected.get('ok'))
                        recovered=await call(a,'list_pages')
                        check('read_recovered_after_actual_helper_exit',recovered.get('ok'))
                        check('owned_browser_survived_helper_crash',browser_process.poll() is None)
                        check('helper_crash_did_not_replay_submit',fixture.count==total)
                        milestone('helper_crash_recovery_'+str(cycle+1))
                    if (cycle+1)%6==0:
                        milestone('completed_cycles_'+str(cycle+1))
                status=await call(a,'status')
                check('zero_unresolved_actions',status.get('ok') and status['unresolved_actions']==0)
                check('final_count_exact',fixture.count==cycles*2)
                counts=controller._db.execute('SELECT COUNT(*),MAX(attempts) FROM actions').fetchone()
                check('all_durable_actions_single_dispatch',counts[0]==2+cycles*4 and counts[1]==1)
                report['durable_action_count']=counts[0]
                report['mutation_latency_seconds']={'median':round(statistics.median(timings),4),
                    'p95':round(sorted(timings)[max(0,int(len(timings)*.95)-1)],4),
                    'max':round(max(timings),4),'samples':len(timings)}
                report['success']=True
    except Exception as exc:
        report.update(success=False,failure_type=type(exc).__name__)
        raise
    finally:
        if server:server.close()
        if controller:controller.close()
        elif backend:backend.close()
        report['owned_browser_exited']=browser_process is None or browser_process.poll() is not None
        report['finished_at']=time.time();report['elapsed_seconds']=round(report['finished_at']-report['started_at'],3)
        path=ROOT/'evidence'/('owned-soak-'+time.strftime('%Y%m%d-%H%M%S')+'.json')
        path.write_text(json.dumps(report,indent=2),encoding='utf-8')
        print('REPORT '+str(path),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--cycles',type=int,default=24)
    parser.add_argument('--idle-seconds',type=int,default=95);args=parser.parse_args()
    if not 6<=args.cycles<=240:parser.error('Use6 through240 cycles')
    if args.idle_seconds not in (0,95):parser.error('Use0 or95 seconds for the default idle-timeout test')
    asyncio.run(run(args.cycles,args.idle_seconds))
