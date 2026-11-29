"""Pure harness regressions: no Chrome, IPC, UI, network, or fixture server."""
import copy
from collections import Counter
import unittest

from integration_enrolled_browser import (created_fixture_page, remapped_fixture_page,
    fixture_observation_matches, guarded_fixture_action, record_preservation)


ORIGIN = 'http://127.0.0.1:34567'
FIXTURE = ORIGIN + '/fixture'
TARGET = 'a' * 64


def observation(page_id=7, target=TARGET, url=FIXTURE):
    return {'ok': True, 'epoch': 'epoch-2', 'observation_token': 'fresh-token',
            'page': {'page_id': page_id, 'target_id': target, 'url': url}}


def check(name, passed):
    if not passed:
        raise AssertionError(name)


class FixtureSelectionTests(unittest.TestCase):
    def test_initial_binding_uses_create_result_even_with_duplicate_fixture_urls(self):
        result = {'ok': True, 'result': {'id': 7, 'url': FIXTURE}}
        pages = [{'id': 2, 'url': FIXTURE}, {'id': 7, 'url': FIXTURE}]
        self.assertEqual(created_fixture_page(result, pages, {2}, FIXTURE), 7)

    def test_initial_binding_rejects_existing_page_returned_as_new(self):
        result = {'ok': True, 'result': {'id': 2, 'url': FIXTURE}}
        with self.assertRaisesRegex(AssertionError, 'identity_not_proven'):
            created_fixture_page(result, [{'id': 2, 'url': FIXTURE}], {2}, FIXTURE)

    def test_initial_binding_rejects_missing_or_changed_creation_identity(self):
        for result, pages in [({'ok': True, 'result': {}}, [{'id': 7, 'url': FIXTURE}]),
                              ({'ok': True, 'result': {'id': 7, 'url': FIXTURE}},
                               [{'id': 7, 'url': 'https://other.example/'}])]:
            with self.subTest(result=result), self.assertRaises(AssertionError):
                created_fixture_page(result, pages, {2}, FIXTURE)

    def test_reconnect_reused_numeric_id_does_not_select_original_user_page(self):
        pages = [{'id': 2, 'url': 'https://mail.example/'}, {'id': 7, 'url': FIXTURE}]
        self.assertEqual(remapped_fixture_page(pages, FIXTURE), 7)

    def test_reconnect_duplicate_fixture_urls_are_rejected(self):
        pages = [{'id': 2, 'url': FIXTURE}, {'id': 7, 'url': FIXTURE}]
        with self.assertRaisesRegex(AssertionError, 'missing_or_ambiguous'):
            remapped_fixture_page(pages, FIXTURE)

    def test_reconnect_missing_fixture_url_is_rejected(self):
        with self.assertRaisesRegex(AssertionError, 'missing_or_ambiguous'):
            remapped_fixture_page([{'id': 2, 'url': 'https://mail.example/'}], FIXTURE)

    def test_observation_requires_requested_numeric_id_and_stable_target(self):
        self.assertFalse(fixture_observation_matches(observation(page_id=2), 7, TARGET, ORIGIN))
        self.assertFalse(fixture_observation_matches(observation(target='b' * 64), 7, TARGET, ORIGIN))
        self.assertTrue(fixture_observation_matches(observation(), 7, TARGET, ORIGIN))


class GuardedMutationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.observed = observation()
        self.lease = {'ok': True, 'page_id': 7, 'lease_token': 'lease-7'}

    async def call(self, method, params=None):
        self.calls.append((method, copy.deepcopy(params)))
        if method == 'observe':
            return self.observed
        return {'ok': True}

    async def action(self, method='navigate', extra=None):
        return await guarded_fixture_action(self.call, method,
            extra if extra is not None else {'url': ORIGIN + '/complete'},
            page_id=7, lease=self.lease, target_id=TARGET, fixture_origin=ORIGIN, check=check)

    async def test_reused_id_pointing_to_user_tab_never_mutates(self):
        self.observed = observation(target='b' * 64, url='https://mail.example/')
        with self.assertRaisesRegex(AssertionError, 'same_owned_fixture_target'):
            await self.action()
        self.assertEqual([method for method, _ in self.calls], ['observe'])

    async def test_duplicate_url_different_target_never_mutates(self):
        self.observed = observation(target='b' * 64)
        with self.assertRaisesRegex(AssertionError, 'same_owned_fixture_target'):
            await self.action()
        self.assertEqual([method for method, _ in self.calls], ['observe'])

    async def test_same_target_outside_owned_origin_never_mutates(self):
        self.observed = observation(url='https://other.example/')
        with self.assertRaisesRegex(AssertionError, 'same_owned_fixture_target'):
            await self.action('fill', {'target': {'role': 'textbox', 'name': 'Recipient'}, 'value': 'test'})
        self.assertEqual([method for method, _ in self.calls], ['observe'])

    async def test_renumbered_matching_target_dispatches_using_new_id(self):
        result = await self.action()
        self.assertTrue(result['ok'])
        self.assertEqual([method for method, _ in self.calls], ['observe', 'navigate'])
        self.assertEqual(self.calls[1][1]['page_id'], 7)
        self.assertEqual(self.calls[1][1]['lease_token'], 'lease-7')
        self.assertEqual(self.calls[1][1]['observation_token'], 'fresh-token')

    async def test_old_lease_is_rejected_before_observing_or_mutating(self):
        self.lease['page_id'] = 2
        with self.assertRaisesRegex(AssertionError, 'lease_not_proven'):
            await self.action()
        self.assertEqual(self.calls, [])

    async def test_external_navigation_is_rejected_before_observing(self):
        with self.assertRaisesRegex(AssertionError, 'navigation_outside_owned_origin'):
            await self.action(extra={'url': 'https://other.example/'})
        self.assertEqual(self.calls, [])

    async def test_extra_parameters_cannot_override_guarded_identity(self):
        with self.assertRaisesRegex(AssertionError, 'identity_override'):
            await self.action(extra={'url': ORIGIN + '/complete', 'page_id': 2})
        self.assertEqual(self.calls, [])


class PreservationEvidenceTests(unittest.TestCase):
    def test_matching_inventory_records_checked_false(self):
        report = {}
        baseline = Counter({'https://mail.example/': 2})
        current = {'ok': True, 'pages': [{'url': 'https://mail.example/'}] * 2 + [{'url': FIXTURE}]}
        self.assertTrue(record_preservation(report, baseline, current))
        self.assertIs(report['existing_tabs_mutated'], False)
        self.assertEqual(report['existing_tabs_preservation'], 'url_inventory_preserved')

    def test_changed_inventory_never_retains_false_preservation_claim(self):
        report = {'existing_tabs_mutated': False}
        baseline = Counter({'https://mail.example/': 2})
        current = {'ok': True, 'pages': [{'url': 'https://mail.example/'}]}
        self.assertFalse(record_preservation(report, baseline, current))
        self.assertIsNone(report['existing_tabs_mutated'])
        self.assertEqual(report['existing_tabs_preservation'], 'url_inventory_changed')
        self.assertEqual(report['existing_http_url_inventory_missing_count'], 1)
        self.assertNotIn('https://mail.example/', str(report))

    def test_failed_inventory_read_is_unknown_even_for_empty_baseline(self):
        report = {'existing_tabs_mutated': False}
        self.assertFalse(record_preservation(report, Counter(), {'ok': False}))
        self.assertIsNone(report['existing_tabs_mutated'])
        self.assertEqual(report['existing_tabs_preservation'], 'unverified')


if __name__ == '__main__':
    unittest.main()
