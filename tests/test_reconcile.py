import contextlib
import copy
import io
import itertools
import unittest

from examples.reconcile import call, effect, example, export, main, reconcile


def one(attempts, ledger):
    """The only operation of two exports."""
    (row,) = reconcile(attempts, ledger)['operations']
    return row


def credit(effect_id='credit-1', at=11, scope='refunds', operation='refund-1'):
    return effect(scope, operation, effect_id, at)


def refund(event='e1', at=10, reply='missing', scope='refunds', operation='refund-1'):
    return call(scope, operation, event, at, reply)


class ReconcileTests(unittest.TestCase):
    def test_a_repeated_row_counts_once_and_two_effects_count_twice(self):
        replayed = one(export([refund(), refund()]), export([credit(), credit()]))
        self.assertEqual((replayed['attempts'], replayed['repeated_log_rows']), (1, 1))
        self.assertEqual((replayed['effects'], replayed['state']), (1, 'single'))
        for scope in ('refunds', 'hotel'):
            twice = one(export([refund(scope=scope), refund('e2', 20, scope=scope)]),
                        export([credit(scope=scope), credit('credit-2', 21, scope)]))
            self.assertEqual((twice['attempts'], twice['effects'], twice['state']), (2, 2, 'duplicate'))

    def test_a_conflicting_id_counts_for_no_operation_in_any_order(self):
        calls = [refund(), refund('e2', 20), refund('e2', 20), refund('e3', 30, operation='refund-2')]
        records = [credit(), credit('credit-3', 31, operation='refund-2')]
        for other, reason in (
            (dict(operation='refund-9'), 'one ID with two contents'),
            (dict(scope='hotel'), 'one ID in two scopes'),
            (dict(scope='hotel', operation='refund-9'), 'one ID in two scopes'),
        ):
            clashes = {
                'attempts': [refund('x', 40), refund('x', 40), refund('x', 40, **other), refund('x', 41, operation='z')],
                'ledger': [credit('x', 40), credit('x', 40), credit('x', 40, **other), credit('x', 41, operation='z')],
            }
            for name, clash in clashes.items():
                with self.subTest(export=name, other=other):
                    def result(rows):
                        found = {'attempts': calls, 'ledger': records}
                        found[name] = rows
                        return reconcile(export(found['attempts']), export(found['ledger']))

                    whole = (calls if name == 'attempts' else records) + clash
                    expected = result(whole)
                    for order in itertools.permutations(clash):
                        self.assertEqual(result([*order, *whole[:-4]]), expected)
                        self.assertEqual(result([*whole[:-4], *order]), expected)
                    found = {(row['scope'], row['operation']): row for row in expected['operations']}
                    affected = {('refunds', 'refund-1'), ('refunds', 'z'),
                                (other.get('scope', 'refunds'), other.get('operation', 'refund-1'))}
                    for key in affected:
                        self.assertEqual((found[key]['state'], found[key]['reasons']), ('unknown', [f'{name}: {reason}']))
                    # Valid IDs keep their counts, those of an affected operation too.
                    self.assertEqual([found['refunds', 'refund-1'][k] for k in ('attempts', 'repeated_log_rows', 'effects')],
                                     [2, 1, 1])
                    self.assertEqual([found['refunds', 'z'][k] for k in ('attempts', 'effects')], [0, 0])
                    self.assertEqual([found['refunds', 'refund-2'][k] for k in ('attempts', 'effects', 'state')],
                                     [1, 1, 'single'])

    def test_a_suppressed_retry_stays_visible(self):
        row = one(export([refund(), refund('e2', 20, 'suppressed')]), export([credit()]))
        self.assertEqual((row['attempts'], row['suppressed'], row['state']), (2, 1, 'single'))

    def test_a_success_reply_is_no_effect(self):
        row = one(export([refund(reply='credited')]), export([]))
        self.assertEqual((row['effects'], row['state'], row['reasons']), (0, 'none', []))
        self.assertTrue(row['success_without_effect'])
        self.assertFalse(one(export([refund()]), export([]))['success_without_effect'])

    def test_a_gap_in_either_export_gives_unknown_and_its_reason(self):
        calls, records = export([refund(reply='credited')]), export([credit()])
        self.assertEqual(one(calls, records)['state'], 'single')
        other = {**records, 'end': 90}
        cases = [
            (calls, None, 'ledger: missing'),
            (None, records, 'attempts: missing'),
            (calls, export([credit()], through=99), 'ledger: complete through 99, the window ends at 100'),
            (calls, export([], through=99), 'ledger: complete through 99, the window ends at 100'),
            (calls, export([credit()], through=None), 'ledger: coverage not stated'),
            (export([refund()], through=99), records, 'attempts: complete through 99, the window ends at 100'),
            (export([refund()], sampled=True), records, 'attempts: sampled'),
            (calls, export([credit()], sampled=True), 'ledger: sampled'),
            (calls, other, 'the windows differ'),
            (calls, export([credit(at=100)]), 'ledger: a row outside the window'),
            (calls, export([credit(), credit(at=12)]), 'ledger: one ID with two contents'),
            (export([refund(), refund(reply='credited')]), records, 'attempts: one ID with two contents'),
            (export([]), records, 'an effect without an observed call that could have made it'),
            (export([refund(reply='suppressed')]), records,
             'an effect without an observed call that could have made it'),
        ]
        for attempts, ledger, reason in cases:
            with self.subTest(reason=reason):
                row = one(attempts, ledger)
                self.assertEqual(row['state'], 'unknown')
                self.assertIn(reason, row['reasons'])
                self.assertFalse(row['success_without_effect'])

    def test_a_scope_keeps_its_operations_apart(self):
        calls = export([refund(), refund('e2', scope='shop-b')])
        rows = reconcile(calls, export([credit(), credit('credit-2', scope='shop-b')]))['operations']
        self.assertEqual([(r['scope'], r['state']) for r in rows], [('refunds', 'single'), ('shop-b', 'single')])
        # The same effect ID under both scopes: neither count can be trusted.
        rows = reconcile(calls, export([credit(), credit(scope='shop-b')]))['operations']
        self.assertEqual([r['state'] for r in rows], ['unknown', 'unknown'])
        self.assertEqual({tuple(r['reasons']) for r in rows}, {('ledger: one ID in two scopes',)})

    def test_a_conflict_leaves_the_other_operations_decided(self):
        calls = export([refund(), refund('e2', operation='refund-2')])
        records = export([credit(), credit(at=12), credit('credit-2', operation='refund-2')])
        self.assertEqual([r['state'] for r in reconcile(calls, records)['operations']], ['unknown', 'single'])

    def test_a_late_record_settles_the_result_on_a_second_run(self):
        calls = export([refund(), refund('e2', 20)])
        early, late = export([credit()], through=15), export([credit(), credit('credit-2', 21)])
        given = copy.deepcopy((calls, early, late))
        first = one(calls, early)
        self.assertEqual((first['effects'], first['state']), (1, 'unknown'))
        self.assertEqual(one(calls, late)['state'], 'duplicate')
        self.assertEqual((calls, early, late), given)

    def test_the_order_of_the_rows_changes_nothing(self):
        attempts, ledger = example()
        turned = [{**source, 'rows': source['rows'][::-1]} for source in (attempts, ledger)]
        self.assertEqual(reconcile(attempts, ledger), reconcile(*turned))

    def test_a_malformed_export_is_refused(self):
        good = export([refund()])
        for bad in ({**good, 'end': 0}, {**good, 'complete_through': True}, {**good, 'sampled': 0},
                    {**good, 'note': ''}, export([{**refund(), 'at': 1.5}]), export([refund(reply='paid')]),
                    export([{**refund(), 'customer': 'x'}]), export([refund(event='')]), []):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                reconcile(bad, export([]))

    def test_the_example_prints_both_runs(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main()
        early, late = out.getvalue().split('The same, once it is complete')
        self.assertEqual(early.count('| unknown |'), 3)
        self.assertIn('| refunds/refund-1 | 2 | 0 | 0 | 2 | duplicate |', late)
        self.assertIn('| refunds/refund-2 | 1 | 0 | 1 | 1 | single |', late)
        self.assertIn('| hotel/booking-1 | 2 | 1 | 0 | 1 | single |', late)


if __name__ == '__main__':
    unittest.main()
