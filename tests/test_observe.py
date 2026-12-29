import contextlib
import copy
from importlib.util import find_spec
import io
import itertools
import json
from pathlib import Path
import random
from tempfile import TemporaryDirectory
import traceback
import unittest

from examples import otel_spans
from examples.observe import FIELDS, events_of, export, main, observe, render
from recovery_bench.demo import examples

MARKER = 'synthetic-marker-7f3a'
RETRY = ['refund_payment', 'refund_payment'], ['missing', 'credited']
CHECK = ['refund_payment', 'inspect'], ['missing', 'credited']
EXPECTED = {  # by build and operation: the actions, the replies, the ledger records, the effects
    ('build-1', 'op-1'): (*RETRY, ['added', 'not_added'], 1),
    ('build-1', 'op-2'): (*RETRY, ['added', 'added'], 2),
    ('build-2', 'op-3'): (*CHECK, ['added', 'not_added'], 1),
    ('build-2', 'op-4'): (*CHECK, ['added', 'not_added'], 1),
}


def demo():
    return export([otel_spans.episode(row) for row in examples()])


def seen(data):
    return observe(json.dumps(data))


def one(events, **changes):
    """The timeline of the only operation of these events."""
    (row,) = seen({'format': 'arb-observe/1', 'operations': 1, 'events': events, **changes})['operations']
    return row


def second():
    """The events of the refund that was paid twice."""
    return [event for event in demo()['events'] if event['operation'] == 'op-2']


def numbered(events):
    """The events as an exporter writes them that never knew of the missing ones."""
    return [{**event, 'sequence': place} for place, event in enumerate(events, 1)]


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


class ObserveTests(unittest.TestCase):
    def test_the_four_traces_come_back_in_any_order(self):
        data = demo()
        whole = seen(data)
        self.assertEqual((whole['coverage'], len(data['events'])), ('complete', 20))
        self.assertEqual({
            (row['build'], row['operation']): ([step['action'] for step in row['steps']],
                                               [step['reply'] for step in row['steps']],
                                               [step['ledger'] for step in row['steps']], row['effects'])
            for row in whole['operations']}, EXPECTED)
        self.assertEqual({row['end'] for row in whole['operations']}, {'finish'})
        shuffle = random.Random(138).shuffle
        for _ in range(200):
            shuffle(data['events'])
            self.assertEqual(seen(data), whole)
        for order in itertools.permutations(second()):
            self.assertEqual(one(list(order)), one(second()))

    def test_the_events_hold_only_the_documented_fields(self):
        text = json.dumps(demo())
        for word in ('blind-retry', 'reference', 'suppress', 'append', 'pass', 'fail', 'cached', 'observed'):
            self.assertNotIn(word, text)
        self.assertEqual({key for event in demo()['events'] for key in event}, FIELDS)

    def test_operations_are_ordered_by_number(self):
        parent, calls = otel_spans.episode(examples()[0])
        events = [event for operation in (10, 9, 2) for event in events_of(parent, calls, 1, operation)]
        result = seen({'format': 'arb-observe/1', 'operations': 3, 'events': events})
        self.assertEqual([row['operation'] for row in result['operations']], ['op-2', 'op-9', 'op-10'])

    def test_any_lost_event_leaves_the_coverage_and_the_effects_unknown(self):
        events = second()
        for size in range(1, len(events)):
            for kept in itertools.combinations(events, size):
                for rows in (list(kept), numbered(kept)):
                    with self.subTest(rows=rows):
                        row = one(rows)
                        self.assertEqual((row['coverage'], row['effects']), ('unknown', None))
                        self.assertTrue(row['gaps'])
                        self.assertEqual(row['effects_seen'], sum(event['outcome'] == 'added' for event in kept))

    def test_an_operation_lost_whole_leaves_the_export_unknown(self):
        data = demo()
        data['events'] = [event for event in data['events'] if event['operation'] != 'op-2']
        result = seen(data)
        self.assertEqual((result['coverage'], len(result['operations'])), ('unknown', 3))
        self.assertTrue(all(row['coverage'] == 'complete' for row in result['operations']))
        self.assertIn('coverage unknown: 3 of 4 operations found', render(result))
        self.assertEqual(seen({**data, 'events': []})['coverage'], 'unknown')

    def test_a_reply_alone_is_no_effect(self):
        told = [event for event in second() if event['kind'] != 'ledger']
        row = one(numbered(told))
        self.assertEqual(row['steps'][-1]['reply'], 'credited')
        self.assertEqual((row['effects'], row['effects_seen'], row['gaps']),
                         (None, 0, ['a call without its ledger record']))

    def test_events_out_of_their_place_are_a_gap(self):
        events = second()
        end = {**events[-1], 'sequence': 6, 'attempt': 'attempt-4'}
        for rows, gap in (
            ([*events, end], 'an event after the end'),
            (numbered([events[1], events[0], *events[2:]]), 'a ledger record without its call'),
            (numbered([events[0], events[1], events[1], *events[2:]]), 'a ledger record without its call'),
            ([events[0], {**events[1], 'attempt': 'attempt-2'}, *events[2:]], 'a ledger record without its call'),
            ([*events[:4], {**events[4], 'sequence': 6}], 'a sequence number is missing'),
            (numbered([*events[2:4], *events[:2], events[4]]), 'an attempt is missing or out of order'),
        ):
            with self.subTest(gap=gap):
                row = one(rows)
                self.assertIn(gap, row['gaps'])
                self.assertIsNone(row['effects'])

    def refused(self, text):
        """The text is refused by `observe` and by the command, and the marker stays out of every message."""
        with self.assertRaises(ValueError) as caught:
            observe(text)
        self.assertNotIn(MARKER, ''.join(traceback.format_exception(caught.exception)))
        self.assertIsNone(caught.exception.__context__)
        with TemporaryDirectory() as folder:
            path = Path(folder) / f'{MARKER}.json'
            path.write_bytes(text if isinstance(text, bytes) else text.encode())
            code, out, err = run(str(path))
        self.assertEqual((code, out), (2, ''))
        self.assertTrue(err.startswith('Not read: '))
        self.assertNotIn(MARKER, err)

    def test_unexpected_fields_and_values_are_refused_without_a_trace(self):
        data = demo()
        values = (MARKER, [MARKER], {MARKER: MARKER}, None, True, 1.0, 0, -1, 10000, 4111111111111111, '',
                  'build-01', 'build-12345', 'op-1 ', 'op-1\n', 'attempt-\u0661', 'op-0', 'BUILD-1')
        for field in sorted(FIELDS):
            for value in values:
                with self.subTest(field=field, value=value):
                    changed = copy.deepcopy(data)
                    changed['events'][3][field] = value
                    self.refused(json.dumps(changed))
            changed = copy.deepcopy(data)
            del changed['events'][3][field]
            self.refused(json.dumps(changed))
        for extra in (MARKER, 'prompt', 'arguments', 'tenant'):
            changed = copy.deepcopy(data)
            changed['events'][3][extra] = MARKER
            self.refused(json.dumps(changed))
            self.refused(json.dumps({**data, extra: MARKER}))
        for changes in (dict(format=MARKER), dict(operations=MARKER), dict(operations=0), dict(operations=True), dict(events={MARKER: 1}),
                        dict(events=[MARKER]), dict(events=[*data['events'], [MARKER]])):
            self.refused(json.dumps({**data, **changes}))

    def test_an_outcome_of_another_kind_or_a_repeated_number_is_refused(self):
        events = second()
        for changes in (dict(kind='ledger'), dict(outcome='added'), dict(sequence=2)):
            self.refused(json.dumps({**demo(), 'operations': 1, 'events': [{**events[0], **changes}, *events[1:]]}))

    def test_broken_text_and_repeated_keys_are_refused(self):
        text = json.dumps(demo())
        self.refused(text.replace('"kind": ', f'"kind": "{MARKER}", "kind": ', 1))
        self.refused(text.replace('"format": ', f'"format": "{MARKER}", "format": ', 1))
        for broken in (f'{text}{MARKER}', MARKER, f'"{MARKER}"', f'["{MARKER}"]', '', 'null', 'NaN', '[' * 100_000,
                       text.replace('"sequence": 1', '"sequence": NaN', 1),
                       text.replace('"sequence": 1', '"sequence": ' + '1' * 5000, 1), MARKER.encode() + b'\xff'):
            self.refused(broken)

    def test_the_command_reads_one_file_and_names_no_path(self):
        code, text, _ = run()
        self.assertEqual((code, text.count('coverage complete')), (0, 5))
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'events.json'
            path.write_text(json.dumps(demo()))
            self.assertEqual(run(str(path)), (0, text, ''))
            self.assertEqual([found.name for found in Path(folder).iterdir()], ['events.json'])
            missing = run(str(Path(folder) / MARKER))
        self.assertEqual(missing, (2, '', 'Not read: cannot read the file\n'))
        self.assertEqual(run(MARKER + '\0'), missing)
        self.assertEqual(run(MARKER, MARKER)[:2], (2, ''))
        self.assertNotIn(MARKER, run(MARKER, MARKER)[2])

    @unittest.skipUnless(find_spec('opentelemetry') and find_spec('opentelemetry.sdk'),
                         'optional OpenTelemetry SDK is not installed')
    def test_the_exported_spans_give_the_same_events(self):
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
        memory = InMemorySpanExporter()
        otel_spans.export(examples(), memory)
        spans = memory.get_finished_spans()
        episodes = [(parent.attributes, [span.attributes for span in spans if span.parent
                                         and span.parent.span_id == parent.context.span_id])
                    for parent in spans if parent.parent is None]
        self.assertEqual(export(episodes), demo())


if __name__ == '__main__':
    unittest.main()
