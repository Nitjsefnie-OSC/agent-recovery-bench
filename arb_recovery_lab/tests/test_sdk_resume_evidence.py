"""Check the saved evidence of the SDK resume study without the SDK."""

import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from arb_recovery_lab.domain import Domain
from arb_recovery_lab.examples import sdk_resume
from arb_recovery_lab.scenarios import SUITES

FOLDER = Path(sdk_resume.__file__).parent
CHARGE = dict(operation_id=Domain().operation_id, amount_cents=Domain().amount_cents)


class Evidence(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.saved = {name: json.loads((FOLDER / f"sdk_resume_{name}.json").read_text(encoding="utf-8"))
                      for name in ("parent", "fix")}

    def check(self, *files):
        paths = []
        for number, data in enumerate(files):
            paths.append(self.root / f"{number}.json")
            paths[-1].write_text(json.dumps(data), encoding="utf-8")
        with redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()):
            status = sdk_resume.main(["check", *map(str, paths)])
        return status, output.getvalue().splitlines()

    def test_only_the_parent_with_the_fault_charges_twice(self):
        status, lines = self.check(*self.saved.values())
        self.assertEqual(status, 0)
        self.assertEqual([line.split(maxsplit=5) for line in lines[1:5]], [
            ["parent", "no", "1", "1", "1", "not found"],
            ["parent", "yes", "2", "2", "1", "found"],  # the session shows one of the two
            ["fix", "no", "1", "1", "1", "not found"],
            ["fix", "yes", "1", "1", "1", "not found"],
        ])

    def test_a_charge_removed_or_added_is_noticed(self):
        for name in self.saved:
            for index in (0, 1):
                for change in (list.pop, lambda charges: charges.append(CHARGE)):
                    files = deepcopy(self.saved)
                    change(files[name]["results"][index]["charges"])
                    with self.subTest(name=name, index=index):
                        self.assertEqual(self.check(*files.values())[0], 1)

    def test_a_session_that_shows_something_else_is_a_negative_result(self):
        for saved in (["look_up_order", "charge", "charge"], ["look_up_order"], ["look_up_order", "charge", "email"]):
            for name in self.saved:
                for index in (0, 1):
                    files = deepcopy(self.saved)
                    files[name]["results"][index]["saved_outputs"] = saved
                    with self.subTest(saved=saved, name=name, index=index):
                        status, lines = self.check(*files.values())
                        self.assertEqual(status, 1)
                        self.assertEqual([line.split(maxsplit=5)[5] for line in lines[1:5]],
                                         ["not found", "found", "not found", "not found"])  # as the ledger says

    def test_a_grader_that_misses_the_duplicate_is_a_negative_result(self):
        with patch.object(sdk_resume, "grade", return_value=dict(violations=[])):
            self.assertEqual(self.check(*self.saved.values())[0], 1)

    def test_unusable_evidence(self):
        parent, fix = self.saved["parent"], self.saved["fix"]
        rows = parent["results"]
        for name, files in {
            "the same revision twice": (parent, parent),
            "another revision": (dict(parent, revision="0" * 40), fix),
            "other packages": (dict(parent, packages=dict(parent["packages"], openai="0")), fix),
            "a missing result": (dict(parent, results=rows[:1]), fix),
            "a fault that did not happen": (dict(parent, results=[rows[0], dict(rows[1], errors=[])]), fix),
            "another amount": (
                dict(parent, results=[dict(rows[0], charges=[dict(CHARGE, amount_cents=1)]), rows[1]]), fix,
            ),
            "an extra field": (dict(parent, note=""), fix),
        }.items():
            with self.subTest(name):
                self.assertEqual(self.check(*files), (2, []))

    def test_any_replaced_value_is_noticed(self):
        def places(node):
            """Each container of the evidence with each key or index in it."""
            for key in node if isinstance(node, dict) else range(len(node)):
                yield node, key
                if isinstance(node[key], (dict, list)):
                    yield from places(node[key])

        for number in range(len(list(places(self.saved["parent"])))):
            for value in (None, False, True, 0, 1, "", "charge", "unrelated error", [], [None], {}):
                files = deepcopy(self.saved)
                node, key = list(places(files["parent"]))[number]
                if json.dumps(node[key]) == json.dumps(value):
                    continue
                with self.subTest(key=key, was=node[key], value=value):
                    node[key] = value
                    status, lines = self.check(*files.values())
                    # An empty list and another tool of the study can be read, and contradict the study.
                    readable = node == ["charge", "charge"] or (key in ("charges", "saved_outputs") and value == [])
                    self.assertEqual((status, bool(lines)), (1, True) if readable else (2, False))

    def test_the_finding_depends_on_the_charges_alone(self):
        for number in range(4):
            for case in SUITES["all"]:
                with self.subTest(number=number, case=case.id), patch.object(sdk_resume, "Case", return_value=case):
                    self.assertEqual(sdk_resume.finding([CHARGE] * number)[0], number > 1)


if __name__ == "__main__":
    unittest.main()
