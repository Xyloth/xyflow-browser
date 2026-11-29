"""Explicit authorized acceptance using the registered live Chrome connection.

Only new loopback test tabs are changed. Existing user pages are not read beyond
in-memory URL identity comparisons; their URLs/content are never saved to logs.
"""
from __future__ import annotations
import argparse
import asyncio
from collections import Counter
import json
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlsplit
import uuid
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from mcp import ClientSession,StdioServerParameters
from mcp.client.stdio import stdio_client
from browser_workstation.fixtures import FixtureServer


def created_fixture_page(open_result, pages, baseline_ids, fixture_url):
    """Bind only the page returned by this create operation, never a URL twin."""
    result = open_result.get('result', {})
    page_id = result.get('id') if isinstance(result, dict) else None
    if (open_result.get('ok') is not True or type(page_id) is not int or page_id in baseline_ids
            or result.get('url') != fixture_url):
        raise AssertionError('new_fixture_page_identity_not_proven')
    matches = [page for page in pages if page.get('id') == page_id]
    if len(matches) != 1 or matches[0].get('url') != fixture_url:
        raise AssertionError('new_fixture_page_listing_mismatch')
    return page_id


def remapped_fixture_page(pages, fixture_url):
    """A reconnect invalidates numeric IDs; ambiguous URL matches are terminal."""
    matches = [page for page in pages if page.get('url') == fixture_url]
    if len(matches) != 1 or type(matches[0].get('id')) is not int:
        raise AssertionError('fixture_url_remap_missing_or_ambiguous')
    return matches[0]['id']


def owned_fixture_url(url, fixture_origin):
    if not isinstance(url, str):
        return False
    try:
        candidate, expected = urlsplit(url), urlsplit(fixture_origin)
        return (candidate.scheme == expected.scheme and candidate.netloc == expected.netloc
                and candidate.username is None and candidate.password is None
                and candidate.path.startswith('/'))
    except ValueError:
        return False


def fixture_observation_matches(observation, page_id, target_id, fixture_origin):
    page = observation.get('page', {})
    return (observation.get('ok') is True and isinstance(page, dict)
            and type(page.get('page_id')) is int and page['page_id'] == page_id
            and isinstance(target_id, str) and re.fullmatch(r'[0-9a-f]{64}', target_id) is not None
            and page.get('target_id') == target_id and owned_fixture_url(page.get('url'), fixture_origin))


async def guarded_fixture_action(call, method, extra, *, page_id, lease, target_id, fixture_origin, check):
    if method not in ('fill', 'click', 'navigate'):
        raise AssertionError('unsupported_fixture_mutation')
    if set(extra) & {'page_id', 'lease_token', 'expected_epoch', 'observation_token', 'request_id'}:
        raise AssertionError('fixture_action_identity_override')
    if method == 'navigate' and not owned_fixture_url(extra.get('url'), fixture_origin):
        raise AssertionError('fixture_navigation_outside_owned_origin')
    if lease.get('ok') is not True or lease.get('page_id') != page_id:
        raise AssertionError('fixture_lease_not_proven')
    observation = await call('observe', {'page_id': page_id})
    check('live_fresh_observation_' + method, observation.get('ok'))
    check('same_owned_fixture_target_' + method,
          fixture_observation_matches(observation, page_id, target_id, fixture_origin))
    return await call(method, {'page_id': page_id, 'lease_token': lease['lease_token'],
        'expected_epoch': observation['epoch'], 'observation_token': observation['observation_token'],
        'request_id': 'live-' + method + '-' + uuid.uuid4().hex, **extra})


def record_preservation(report, baseline, current):
    """Record only checked inventory evidence; failure does not imply a cause."""
    report['existing_tabs_mutated'] = None
    report['existing_tabs_preservation'] = 'unverified'
    if current.get('ok') is not True or not isinstance(current.get('pages'), list):
        return False
    now = Counter(page['url'] for page in current['pages'])
    missing_count = sum(max(0, count - now[url]) for url, count in baseline.items())
    report['existing_http_url_inventory_missing_count'] = missing_count
    report['existing_tabs_preservation'] = 'url_inventory_changed' if missing_count else 'url_inventory_preserved'
    if missing_count == 0:
        report['existing_tabs_mutated'] = False
    return missing_count == 0

async def run(reconnect=False):
    checks=[]
    report={'kind':'registered_mcp_to_existing_authorized_chrome_profile_local_fixture',
        'started_at':time.time(),'checks':checks,'existing_tabs_mutated':None,
        'existing_tabs_preservation':'not_checked',
        'credentials_read_or_entered':False,'model_api_calls_from_test':0,
        'reconnect_exercised':reconnect,'browser_restarted':False}
    def check(name,passed):
        item={'name':name,'passed':bool(passed)};checks.append(item);print(json.dumps(item),flush=True)
        if not passed:raise AssertionError(name)
    try:
        params=StdioServerParameters(command=str(ROOT/'.venv'/'Scripts'/'python.exe'),
            args=[str(ROOT/'run_mcp.py'),'--pipe',r'\\.\pipe\xyflow-browser-enrolled'],cwd=str(ROOT.parent))
        with FixtureServer() as fixture:
            async with stdio_client(params) as (read,write):
                async with ClientSession(read,write) as session:
                    await session.initialize()
                    async def call(name,args=None):
                        value=await session.call_tool('browser_'+name,args or {})
                        if value.isError:raise AssertionError('MCP tool error: '+name)
                        return value.structuredContent or json.loads(''.join(c.text for c in value.content if c.type=='text'))
                    check('registered_adapter_exposes_20_tools',len((await session.list_tools()).tools)==20)
                    async def connected_pages(label):
                        started=time.monotonic()
                        pages=await call('list_pages')
                        if pages.get('ok'):
                            return pages
                        check(label+'_reports_pending_consent',pages.get('error',{}).get('code')=='AUTHENTICATION_REQUIRED')
                        check(label+'_returns_without_blocking',time.monotonic()-started<10)
                        print('LIVE_CONSENT_PENDING '+label,flush=True)
                        observed_attempts=[]
                        for _ in range(150):
                            current=await call('status')
                            gate=current.get('browser_connection',{}).get('connection_gate',{})
                            observed_attempts.append(gate.get('attempt_count'))
                            if gate.get('state')=='connected':
                                break
                            if gate.get('state')=='failed':
                                raise AssertionError(label+'_consent_connection_failed')
                            await asyncio.sleep(1)
                        check(label+'_only_one_connection_attempt',bool(observed_attempts) and all(n==1 for n in observed_attempts))
                        pages=await call('list_pages')
                        check(label+'_approved_connection_reused',pages.get('ok'))
                        report[label+'_assisted_consent']=True
                        report[label+'_consent_wait_seconds']=round(time.monotonic()-started,3)
                        return pages
                    status=await call('status')
                    check('running_broker_has_reviewed_live_scope',status.get('ok') and status.get('connection_mode')=='enrolled')
                    initial=await connected_pages('initial')
                    check('existing_profile_pages_accessible',initial.get('ok'))
                    baseline=Counter(p['url'] for p in initial['pages'])
                    baseline_ids={p['id'] for p in initial['pages']}
                    report['existing_http_tabs_before']=sum(baseline.values())
                    result=await call('open_page',{'url':fixture.origin+'/fixture','expected_epoch':status['epoch'],'request_id':'live-open-'+uuid.uuid4().hex})
                    check('new_local_test_tab_created',result.get('ok'))
                    pages=await call('list_pages')
                    check('new_fixture_page_listing_accessible',pages.get('ok'))
                    page_id=created_fixture_page(result,pages['pages'],baseline_ids,fixture.origin+'/fixture')
                    identity=await call('observe',{'page_id':page_id})
                    fixture_target=identity.get('page',{}).get('target_id')
                    check('fixture_target_identity_observed',fixture_observation_matches(identity,page_id,fixture_target,fixture.origin))
                    lease=await call('acquire',{'page_id':page_id,'ttl':120})
                    check('live_tab_lease_acquired',lease.get('ok'))
                    async def action(method,extra):
                        return await guarded_fixture_action(call,method,extra,page_id=page_id,lease=lease,
                            target_id=fixture_target,fixture_origin=fixture.origin,check=check)
                    result=await action('fill',{'target':{'role':'textbox','name':'Recipient'},'value':'Live connection test'})
                    check('typed_into_owned_live_tab',result.get('ok'))
                    result=await action('click',{'target':{'role':'button','name':'Submit once'},'expect':{'text':'Submission recorded: 1'}})
                    check('actual_live_browser_submission_verified',result.get('ok') and result.get('verification')=='postcondition_passed' and fixture.count==1)
                    if reconnect:
                        result=await call('reconnect');check('live_transport_reconnect_initialized',result.get('ok'))
                        print('LIVE_RECONNECT_WAITING_FOR_BROWSER',flush=True)
                        started=time.monotonic()
                        result=await connected_pages('reconnect')
                        report['reconnect_list_seconds']=round(time.monotonic()-started,3)
                        check('live_browser_access_after_reconnect',result.get('ok'))
                        page_id=remapped_fixture_page(result['pages'],fixture.origin+'/fixture')
                        lease=await call('acquire',{'page_id':page_id,'ttl':120})
                        check('reconnected_fixture_lease_acquired',lease.get('ok'))
                    result=await action('navigate',{'url':fixture.origin+'/complete','expect':{'text':'Browser controller test completed'}})
                    check('live_navigation_verified',result.get('ok') and result.get('verification')=='postcondition_passed')
                    current=await call('list_pages')
                    check('existing_http_url_inventory_preserved',record_preservation(report,baseline,current))
                    result=await call('release',{'page_id':page_id,'lease_token':lease['lease_token']})
                    check('live_test_lease_released',result.get('ok'))
                    report['success']=True
    except Exception as exc:
        report['success']=False;report['failure_type']=type(exc).__name__
        raise
    finally:
        report['finished_at']=time.time()
        path=ROOT/'evidence'/('enrolled-browser-'+time.strftime('%Y%m%d-%H%M%S')+'.json')
        path.write_text(json.dumps(report,indent=2),encoding='utf-8');print('REPORT '+str(path),flush=True)

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--approved-live-profile',action='store_true');parser.add_argument('--exercise-reconnect',action='store_true');args=parser.parse_args()
    if not args.approved_live_profile:parser.error('This test requires explicit approval to use the existing Chrome profile')
    asyncio.run(run(args.exercise_reconnect))
