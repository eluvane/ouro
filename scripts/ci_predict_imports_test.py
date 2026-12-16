"""Import impact on the two sides of a proposed CI change."""
from contextlib import nullcontext
import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import ci_predict_imports as impact
from ci_predict_imports import _read_blob
from repo_support import git_blob


class ImportImpactTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def graph(self, old, current, changed, *, indexed=()):
        bodies = {name: data.encode() if isinstance(data, str) else data for name, data in old.items()}
        tree = b"".join(f"100644 blob {git_blob(data)} {len(data)}\t{name}\0".encode()
                        for name, data in sorted(bodies.items()))
        for name, source in current.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(source.encode() if isinstance(source, str) else source)
        paths = b"".join(name.encode() + b"\0" for name in sorted(set(current) | set(indexed)))
        objects = {git_blob(data).encode(): data for data in bodies.values()}
        with (patch.object(impact, "_listing", side_effect=[tree, paths]), patch.object(impact, "_batch", return_value=nullcontext()),
              patch.object(impact, "_read_blob", side_effect=lambda _proc, oid, _size: objects[oid])):
            return impact.import_impact(self.root, "1" * 40, changed)

    def test_removed_and_added_edges_and_untracked_root(self):
        old = {"std/main.ouro": 'import "../lib/intermediate.ouro";',
               "lib/intermediate.ouro": 'import "before.ouro";', "lib/before.ouro": ""}
        current = {"std/main.ouro": "", "lib/intermediate.ouro": "", "lib/after.ouro": "",
                   "tools/new.ouro": 'import "../lib/after.ouro" as A;'}
        result = self.graph(old, current, ["lib/before.ouro", "lib/after.ouro"])
        self.assertEqual(result, {"roots": ["std/main.ouro", "tools/new.ouro"], "issues": []})

    def test_transitive_imports_are_not_mixed_between_snapshots(self):
        old = {"std/main.ouro": 'import "../lib/bridge.ouro";', "lib/bridge.ouro": "",
               "lib/leaf.ouro": ""}
        current = {**old, "std/main.ouro": "", "lib/bridge.ouro": 'import "leaf.ouro";',
                   "tools/another.ouro": '-- import "../lib/leaf.ouro";\n'}
        self.assertEqual(self.graph(old, current, ["lib/leaf.ouro"]), {"roots": [], "issues": []})

    def test_deleted_root_is_omitted_but_its_importer_is_included(self):
        old = {"std/leaf.ouro": "", "tools/main.ouro": 'import "../std/leaf.ouro";'}
        result = self.graph(old, {"tools/main.ouro": ""}, ["std/leaf.ouro"], indexed=["std/leaf.ouro"])
        self.assertEqual(result, {"roots": ["tools/main.ouro"], "issues": []})

    def test_missing_import_and_invalid_source_are_reported(self):
        current = {"std/main.ouro": 'import "../lib/missing.ouro";', "tools/incomplete.ouro": b"\xff"}
        result = self.graph({}, current, ["lib/missing.ouro"])
        self.assertEqual(result["roots"], ["std/main.ouro"])
        self.assertTrue(any("lib/missing.ouro" in message for message in result["issues"]))
        self.assertTrue(any("tools/incomplete.ouro" in message for message in result["issues"]))

    def test_escaping_import_and_size_limit_are_reported(self):
        with patch.object(impact, "MAX_FILE_BYTES", 40):
            result = self.graph({"std/large.ouro": "x" * 41}, {"std/main.ouro": 'import "../../secret.ouro";'},
                                ["std/main.ouro"])
        self.assertTrue(any("std/large.ouro" in message for message in result["issues"]))
        self.assertTrue(any("std/main.ouro" in message for message in result["issues"]))

    def test_invalid_input_and_absence_of_source_edits(self):
        with patch.object(impact, "_listing", side_effect=AssertionError):
            self.assertEqual(impact.import_impact(self.root, "1" * 40, ["README.md"]), {"roots": [], "issues": []})
            self.assertTrue(impact.import_impact(self.root, "1" * 40, ["../bad.ouro"])["issues"])

    def test_partial_base_preserves_known_worktree_impact(self):
        source = self.root / "std/main.ouro"
        source.parent.mkdir()
        source.write_bytes(b"")
        with patch.object(impact, "_listing", side_effect=[ValueError("tree missing"), b"std/main.ouro\0"]):
            self.assertEqual(impact.import_impact(self.root, "1" * 40, ["std/main.ouro"]),
                             {"roots": ["std/main.ouro"], "issues": ["base: tree missing"]})

    def test_edge_budget_is_reported_before_building_reverse_closure(self):
        with patch.object(impact, "MAX_EDGES", 1):
            result = self.graph({}, {"std/main.ouro": 'import "one.ouro", "two.ouro";'}, ["std/main.ouro"])
        self.assertEqual(result, {"roots": [], "issues": ["worktree: import graph exceeds edge limit"]})

    def test_batch_checks_object_identity_size_and_delimiter(self):
        oid = b"f" * 40
        data = b"abc"
        header = oid + b" blob 3\n"
        stream = SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(header + data + b"\n"))
        self.assertEqual(_read_blob(stream, oid, 3), data)
        self.assertEqual(stream.stdin.getvalue(), oid + b"\n")
        for raw in (header + b"ab", header + b"abcd", oid + b" blob 8\n" + data, b"missing\n"):
            with self.subTest(raw=raw):
                stream.stdout = io.BytesIO(raw)
                with self.assertRaises(ValueError):
                    _read_blob(stream, oid, 3)


if __name__ == "__main__":
    unittest.main()
