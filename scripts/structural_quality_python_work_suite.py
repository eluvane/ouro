#!/usr/bin/env python3
"""Precision and semantic regression tests for Python work evidence."""
from __future__ import annotations

import ast
import json
import shutil
import subprocess
import sys
import tempfile
import tokenize
import unittest
from pathlib import Path
from unittest.mock import patch

import structural_quality as structural
from bootstrap_compiler import HELPERS
from redundant_work_fix import _candidate
from structural_quality_python_work import PYTHON_WORK_RULES, _bound_names, python_redundant_work
from syntax_quality_fix import NativeLiteralFacts, validate_literal_report


ROOT = Path(__file__).resolve().parents[1]


def _execute_literal_fixture(source, namespace):
    tree = ast.parse(source)
    literal_nodes = (ast.Module, ast.Assign, ast.Name, ast.Store, ast.BinOp, ast.Add, ast.List, ast.Load,
                     ast.Constant, ast.JoinedStr, ast.FormattedValue)
    if any(
        not isinstance(node, literal_nodes) or (isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Store))
        for node in ast.walk(tree)
    ):
        raise AssertionError("expected only literal assignments, concatenation or formatting")
    exec(compile(tree, "literal-fixture", "exec"), namespace)  # noqa: S102 - Only the checked literal fixture runs.


class PythonWorkPrecision(unittest.TestCase):
    def test_frozen_compiler_helpers_import_without_python_work_adapter(self):
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory)
            for name in HELPERS:
                if name.endswith(".py"):
                    target = snapshot / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(ROOT / name, target)
            result = subprocess.run(
                [sys.executable, "-I", "-B", "-c",
                 "import sys\nsys.path.insert(0, sys.argv[1])\nimport frontend_regen\nimport native_tool_build\n",
                 str(snapshot / "scripts")],
                cwd=snapshot, capture_output=True, text=True, timeout=10, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_positive_and_negative_fixture_inventory(self):
        path = ROOT / "quality/fixtures/redundant_work/python.json"
        inventory = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(inventory["kind"], "ouro.python-redundant-work-fixtures.v1")
        seen = set()
        for case in inventory["cases"]:
            with self.subTest(case=case["name"]):
                self.assertNotIn(case["name"], seen)
                seen.add(case["name"])
                found = python_redundant_work("fixture.py", case["source"])
                self.assertEqual(sorted(finding["rule_id"] for finding in found), case["rules"])
                self.assertEqual(found, python_redundant_work("fixture.py", case["source"]))
                for finding in found:
                    self.assertEqual(case["source"].splitlines()[finding["line"] - 1].strip() != "", True)
                    self.assertTrue(finding["evidence"])
                    if case.get("no_fix"):
                        self.assertNotIn("safe_fix", finding)
        self.assertGreaterEqual(len(seen), 20)

    def test_structural_owner_exposes_advisory_evidence(self):
        source = "values = [1] + [2]\n"
        with patch.object(tokenize, "generate_tokens", wraps=tokenize.generate_tokens) as tokenize_source:
            report = structural.analyze(ROOT, supplied={"fixture.py": source})
        tokenize_source.assert_called_once()
        structural.validate_report(report)
        found = [finding for finding in report["findings"] if finding["rule_id"] in PYTHON_WORK_RULES]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["severity"], "info")
        self.assertEqual(found[0]["evidence"]["redundant_work"]["confidence"], "PROVEN")
        self.assertTrue(report["pass"])
        self.assertEqual(structural.python_redundant_work("fixture.py", source),
                         python_redundant_work("fixture.py", source))

    def test_precise_distinct_columns_on_one_line(self):
        source = "def spans(raw: bytes, ends):\n    return [(raw[:end], raw[:end]) for end in ends]\n"
        found = python_redundant_work("fixture.py", source)
        self.assertEqual(len(found), 2)
        self.assertEqual(found[0]["line"], found[1]["line"])
        self.assertNotEqual(found[0]["column"], found[1]["column"])

    def test_literal_rewrite_preserves_unicode_and_fresh_result(self):
        source = 'label = "ёж"; values = [1, "漢"] + [] + [None, True, b"a"]\n'
        found = python_redundant_work("fixture.py", source)
        self.assertEqual(len(found), 1)
        fix = found[0]["safe_fix"]
        self.assertEqual(source[fix["start"]:fix["end"]], fix["expected"])
        candidate = source[:fix["start"]] + fix["replacement"] + source[fix["end"]:]
        original, changed, repeated = {}, {}, {}
        _execute_literal_fixture(source, original)
        _execute_literal_fixture(candidate, changed)
        _execute_literal_fixture(candidate, repeated)
        self.assertEqual(original["values"], changed["values"])
        self.assertIsNot(changed["values"], repeated["values"])
        self.assertEqual(original["label"], changed["label"])
        self.assertEqual(python_redundant_work("fixture.py", candidate), [])

    def test_literal_rewrite_does_not_depend_on_builtins(self):
        source = "values = [1, 2] + [3]\n"
        fix = python_redundant_work("fixture.py", source)[0]["safe_fix"]
        candidate = source[:fix["start"]] + fix["replacement"] + source[fix["end"]:]
        namespace = {"__builtins__": {}, "list": None, "len": None}
        _execute_literal_fixture(candidate, namespace)
        self.assertEqual(namespace["values"], [1, 2, 3])

    def test_literal_rewrite_preserves_debug_fstring_text(self):
        for source, expected in (
            ('value = f"{[1] + [2]=}"\n', "[1] + [2]=[1, 2]"),
            ("value = f\"{f'{[1] + [2]}'=}\"\n", "f'{[1] + [2]}'='[1, 2]'"),
        ):
            with self.subTest(source=source):
                finding, = python_redundant_work("fixture.py", source)
                candidate, selected, after, _ = _candidate("fixture.py", source, [finding])
                self.assertEqual(candidate, source)
                self.assertEqual(selected, [])
                self.assertEqual(after, [finding])
                self.assertEqual(finding["confidence"], "HIGH CONFIDENCE")
                self.assertNotIn("safe_fix", finding)
                namespace = {}
                _execute_literal_fixture(candidate, namespace)
                self.assertEqual(namespace["value"], expected)

    def test_literal_rewrite_keeps_ordinary_fstring_interpolation(self):
        source = 'value = f"result={[1] + [2]}"\n'
        finding, = python_redundant_work("fixture.py", source)
        candidate, selected, after, _ = _candidate("fixture.py", source, [finding])
        self.assertEqual(candidate, 'value = f"result={[1, 2]}"\n')
        self.assertEqual(selected, [finding])
        self.assertEqual(after, [])
        self.assertEqual(finding["confidence"], "PROVEN")
        original, changed = {}, {}
        _execute_literal_fixture(source, original)
        _execute_literal_fixture(candidate, changed)
        self.assertEqual(original["value"], "result=[1, 2]")
        self.assertEqual(changed["value"], original["value"])

    def test_nonconstant_operands_and_effects_are_never_autofixed(self):
        for source in ("values = [read()] + [1]\n", "values = [*items] + [1]\n",
                       "values = [[1]] + [2]\n", "values = [item] + [1]\n"):
            with self.subTest(source=source):
                self.assertEqual(python_redundant_work("fixture.py", source), [])

    def test_return_paths_do_not_claim_repeated_work(self):
        source = ('def stop(text: str, positions):\n'
                  '    for position in positions:\n'
                  '        if position > 3:\n'
                  '            return text[:position], text.count("x")\n')
        self.assertEqual(python_redundant_work("fixture.py", source), [])

    def test_parse_errors_propagate_instead_of_empty_success(self):
        with self.assertRaises(SyntaxError):
            python_redundant_work("broken.py", "def broken(:\n")

    def test_existing_ast_can_be_reused(self):
        source = "values = [1] + [2]\n"
        self.assertEqual(python_redundant_work("fixture.py", source, tree=ast.parse(source)),
                         python_redundant_work("fixture.py", source))

    def test_bound_names_use_one_walk(self):
        tree = ast.parse("""import package.module
import inner.module as renamed
from toolkit import direct
from toolkit import exported as aliased
from maybe import *

class Holder:
    def update(self, position, /, value, *rest, mode=None, **options):
        for slot in positions:
            try:
                result = external(value)
            except Failure as caught:
                del obsolete
            except AnotherFailure:
                pass
        return result

async def publish(channel):
    数据 = await send(channel)
""")
        with patch.object(ast, "walk", wraps=ast.walk) as walk:
            names = _bound_names(tree)
        walk.assert_called_once_with(tree)
        self.assertEqual(names, {"package", "renamed", "direct", "aliased", "*", "Holder", "update",
                                 "self", "position", "value", "rest", "mode", "options", "slot", "result",
                                 "caught", "obsolete", "publish", "channel", "数据"})


def literal_report(text, spans, lines):
    return {"kind": "ouro.fix-literal-spans.v2", "input_bytes": len(text.encode("utf-8")),
            "spans": spans, "closed_lines": lines, "complete": True}


class LiteralReportLinearScan(unittest.TestCase):
    def test_unicode_adjacent_and_gapped_offsets_match_independent_prefix_oracle(self):
        for text in ("", "abc", "aé漢\n🦉\r\nend", "\u03b1\n\u03b2\n" * 50):
            boundaries = [len(text[:position].encode("utf-8")) for position in range(len(text) + 1)]
            selections = [list(range(len(text))), list(range(0, len(text), 2)), []]
            for selected in selections:
                spans = [[boundaries[index], boundaries[index + 1]] for index in selected]
                lines = list(range(1, text.count("\n") + 2))
                with self.subTest(text=text[:12], selected=len(selected)):
                    raw = text.encode("utf-8")
                    expected = [(len(raw[:start].decode("utf-8")), len(raw[:end].decode("utf-8")))
                                for start, end in spans]
                    self.assertEqual(validate_literal_report(literal_report(text, spans, lines), text),
                                     NativeLiteralFacts(expected, set(lines)))

    def test_all_split_utf8_offsets_are_rejected(self):
        text = "aé漢🦉z"
        raw = text.encode("utf-8")
        boundaries = {len(text[:position].encode("utf-8")) for position in range(len(text) + 1)}
        for offset in range(1, len(raw)):
            if offset in boundaries:
                continue
            for spans in ([[0, offset]], [[offset, len(raw)]], [[0, 1], [offset, len(raw)]]):
                with self.subTest(offset=offset, spans=spans):
                    with self.assertRaises(UnicodeDecodeError) as expected:
                        for start, end in spans:
                            raw[:start].decode("utf-8")
                            raw[:end].decode("utf-8")
                    with self.assertRaises(UnicodeDecodeError) as observed:
                        validate_literal_report(literal_report(text, spans, []), text)
                    fields = ("encoding", "object", "start", "end", "reason")
                    self.assertEqual(tuple(getattr(observed.exception, field) for field in fields),
                                     tuple(getattr(expected.exception, field) for field in fields))

    def test_schema_order_range_and_line_failures_are_preserved(self):
        text = "a\nb"
        invalid_spans = ([[0, 0]], [[-1, 1]], [[0, 4]], [[2, 1]], [[0, 2], [1, 3]],
                         [[2, 3], [0, 1]], [[True, 2]], [[0]], ["invalid"])
        for spans in invalid_spans:
            with self.subTest(spans=spans), self.assertRaisesRegex(ValueError, "span"):
                validate_literal_report(literal_report(text, spans, []), text)
        for lines in ([0], [3], [1, 1], [2, 1], [True], ["1"], [None]):
            with self.subTest(lines=lines), self.assertRaisesRegex(ValueError, "lines"):
                validate_literal_report(literal_report(text, [], lines), text)
        report = literal_report(text, [], [])
        report["input_bytes"] = True
        with self.assertRaisesRegex(ValueError, "report"):
            validate_literal_report(report, text)

    def test_only_disjoint_utf8_intervals_are_decoded(self):
        decoded = []

        class TrackedBytes(bytes):
            def __getitem__(self, key):
                result = super().__getitem__(key)
                return TrackedBytes(result) if isinstance(result, bytes) else result

            def decode(self, *args, **kwargs):
                decoded.append(len(self))
                return super().decode(*args, **kwargs)

        class TrackedText(str):
            __slots__ = ()

            def encode(self, *args, **kwargs):
                return TrackedBytes(super().encode(*args, **kwargs))

        text = TrackedText("漢" * 60)
        spans = [[index * 3, (index + 1) * 3] for index in range(60)]
        facts = validate_literal_report(literal_report(text, spans, []), text)
        self.assertEqual(facts.spans, [(index, index + 1) for index in range(60)])
        self.assertEqual(sum(decoded), len(text.encode("utf-8")))

    def test_newline_scan_is_once_and_skipped_for_empty_line_inventory(self):
        calls = []

        class TrackedText(str):
            __slots__ = ()

            def count(self, *args, **kwargs):
                calls.append(args)
                return super().count(*args, **kwargs)

        text = TrackedText("a\nb\nc")
        validate_literal_report(literal_report(text, [], [1, 2, 3]), text)
        self.assertEqual(calls, [("\n",)])
        calls.clear()
        validate_literal_report(literal_report(text, [], []), text)
        self.assertEqual(calls, [])

    def test_optimized_transport_no_longer_reports_prefix_or_loop_scans(self):
        path = ROOT / "scripts/syntax_quality_fix.py"
        findings = python_redundant_work("scripts/syntax_quality_fix.py", path.read_text(encoding="utf-8"))
        self.assertFalse([row for row in findings if row["symbol"] == "validate_literal_report"])


if __name__ == "__main__":
    unittest.main()
