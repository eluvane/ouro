#!/usr/bin/env python3
"""Negative archive fixtures and exact reproduction for C-bootstrap inputs."""
from __future__ import annotations

import copy
import gzip
import io
import json
from pathlib import Path
import shutil
import tarfile
import tempfile
import unittest

import bootstrap_inputs as inputs
import refresh_bridge2 as bridge2
from repo_support import hash_json, sha256_bytes


class BootstrapInputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest, cls.contents = inputs.read_bundle()
        cls.archive = (inputs.ROOT / inputs.ARCHIVE).read_bytes()

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="ouro-bootstrap-inputs-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "fixture"
        (self.root / "compiler/bootstrap").mkdir(parents=True)

    def write_fixture(self, entries, *, manifest=None):
        buffer = io.BytesIO()
        with gzip.GzipFile(filename="", fileobj=buffer, mode="wb", mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode="w", format=tarfile.USTAR_FORMAT) as package:
                for entry, data in entries:
                    package.addfile(entry, io.BytesIO(data) if entry.isfile() else None)
        archive = buffer.getvalue()
        data = copy.deepcopy(self.manifest if manifest is None else manifest)
        # Repin only the outer archive to exercise the inner inventory guards.
        data.update(archive_sha256=inputs.digest(archive), archive_bytes=len(archive))
        (self.root / inputs.ARCHIVE).write_bytes(archive)
        (self.root / inputs.MANIFEST).write_text(json.dumps(data), encoding="utf-8")

    def entries(self):
        rows = []
        for name, data in sorted(self.contents.items()):
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            rows.append((entry, data))
        return rows

    def rejected_before_extraction(self, entries, message):
        self.write_fixture(entries)
        output = self.root / "unpacked"
        with self.assertRaisesRegex(ValueError, message):
            inputs.unpack(output, self.root)
        self.assertFalse(output.exists(), "invalid input must fail before writing any member")

    def test_exact_inventory_unpacks_and_reproduces_archive(self):
        output = self.root / "unpacked"
        actual = inputs.unpack(output)
        self.assertEqual(actual, self.manifest)
        self.assertEqual({path.relative_to(output).as_posix(): path.read_bytes()
                          for path in output.rglob("*") if path.is_file()}, self.contents)
        reproduced = self.root / "reproduced.tar.gz"
        inputs.repack(output, reproduced)
        self.assertEqual(reproduced.read_bytes(), self.archive)
        with self.assertRaises(FileExistsError):
            inputs.unpack(output)
        self.assertEqual((output / next(iter(self.contents))).read_bytes(), next(iter(self.contents.values())))

    def test_second_bridge_provenance_replays_in_an_empty_directory(self):
        work = self.root / "original"
        destination = self.root / "retained"
        units = self.manifest["ordered_roots"]
        graph = {name: [name] for name in units}
        sources = {name: sha256_bytes(name.encode()) for name in units}

        def write(path, data):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

        for name in units:
            write(work / "o" / name, name.encode())
        manifest_bytes = (inputs.ROOT / inputs.MANIFEST).read_bytes()
        selected = {"kind": "test.bootstrap", "archive_sha256": self.manifest["archive_sha256"],
                    "stage0": {name: row["sha256"] for name, row in self.manifest["stage0"].items()},
                    "manifest_sha256": sha256_bytes(manifest_bytes), "source_form": "original",
                    "roots": units, "unit_graph": graph, "sources": sources}
        snapshot = {"selected": selected, "key": hash_json(selected), "roots": {"p2": "o"},
                    "bridge_graph": self.manifest["ordered_unit_graph"], "inputs": {"o/" + name: value for name, value in sources.items()}}
        frozen = json.dumps(snapshot).encode()
        write(work / "inputs.json", frozen)
        phases = []
        prior = None
        for phase, binary in zip(("c0", "bridge", "p1", "p2"), bridge2.PHASE_BINARIES, strict=True):
            blob = phase.encode()
            write(work / binary, blob)
            digest = sha256_bytes(blob)
            phases.append({"phase": phase, "pass": True, "binary": binary, "binary_sha256": digest,
                           "producer_sha256": prior, "all_current_roots_strictly_checked_before_use": True})
            prior = digest
        comparison = {}
        for name in bridge2.GENERATED_C:
            for phase in ("p1", "p2"):
                write(work / "out" / phase / name, name.encode())
            comparison[name] = {phase + "_sha256": sha256_bytes(name.encode()) for phase in ("p1", "p2")}
        report = {"pass": True, "kind": selected["kind"], "changed_inputs": [], "inputs_sha256": sha256_bytes(frozen),
                  "key": snapshot["key"], "phases": phases, "complete_generated_c_comparison": comparison}
        write(work / "report.json", json.dumps(report).encode())
        write(work / "unrelated.log", b"private host log")

        manifest, archive = bridge2.candidate(work, inputs.ROOT)
        bridge2.export_provenance(destination, work, inputs.ROOT, manifest, archive)
        shutil.rmtree(work)
        self.assertFalse((destination / "work/unrelated.log").exists())
        bridge2.verify_provenance(destination, manifest, archive)
        with self.assertRaisesRegex(ValueError, "destination already exists"):
            bridge2.export_provenance(destination, work, inputs.ROOT, manifest, archive)
        with self.assertRaisesRegex(ValueError, "differs from the selected bridge"):
            bridge2.verify_provenance(destination, manifest, archive + b"x")
        image = destination / "work" / bridge2.PHASE_BINARIES[-1]
        image.write_bytes(b"other image")
        with self.assertRaisesRegex(ValueError, "compiler image changed"):
            bridge2.verify_provenance(destination, manifest, archive)
        image.unlink()
        with self.assertRaisesRegex(ValueError, "provenance members"):
            bridge2.verify_provenance(destination, manifest, archive)

    def test_bridge2_reproduces_separately_and_rejects_a_legacy_member(self):
        output = self.root / "next"
        manifest, contents = inputs.read_bundle(bridge2=True)
        self.assertEqual(manifest["stage0"], self.manifest["stage0"])
        self.assertEqual(inputs.unpack(output, bridge2=True), manifest)
        self.assertEqual({path.relative_to(output).as_posix(): path.read_bytes()
                          for path in output.rglob("*") if path.is_file()}, contents)
        reproduced = self.root / "bridge2.tar.gz"
        inputs.repack(output, reproduced, bridge2=True)
        self.assertEqual(reproduced.read_bytes(), (inputs.ROOT / inputs.BRIDGE2_ARCHIVE).read_bytes())

        name, row = manifest["files"].popitem()
        manifest["files"][name.replace("bridge2/", "bridge/", 1)] = row
        (self.root / inputs.BRIDGE2_MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "unexpected member role"):
            inputs.unpack(self.root / "invalid", self.root, bridge2=True)
        self.assertFalse((self.root / "invalid").exists())

    def test_symlink_member_rejected_before_any_write(self):
        rows = self.entries()
        rows[0][0].type = tarfile.SYMTYPE
        rows[0][0].size = 0
        rows[0][0].linkname = "../../outside"
        self.rejected_before_extraction(rows, "non-file archive member")

    def test_hardlink_member_rejected_before_any_write(self):
        rows = self.entries()
        rows[0][0].type = tarfile.LNKTYPE
        rows[0][0].size = 0
        rows[0][0].linkname = rows[1][0].name
        self.rejected_before_extraction(rows, "non-file archive member")

    def test_traversal_absolute_and_windows_paths_rejected(self):
        for name in ("bridge/../../outside", "/outside", "C:/outside", "bridge\\compiler\\outside", "bridge/./compiler/outside"):
            with self.subTest(member=name):
                rows = self.entries()
                rows[0][0].name = name
                self.rejected_before_extraction(rows, "unsafe member path")

    def test_duplicate_member_rejected_even_if_bytes_match(self):
        rows = self.entries()
        self.rejected_before_extraction([*rows, rows[0]], "duplicate archive member")

    def test_missing_member_rejected(self):
        self.rejected_before_extraction(self.entries()[1:], "missing archive members")

    def test_unexpected_member_rejected(self):
        rows = self.entries()
        extra = tarfile.TarInfo("bridge/compiler/undeclared.ouro")
        extra.size = 1
        self.rejected_before_extraction([*rows, (extra, b"x")], "unexpected archive member")

    def test_member_hash_mismatch_rejected(self):
        rows = self.entries()
        entry, data = rows[0]
        rows[0] = (entry, bytes([data[0] ^ 1]) + data[1:])
        self.rejected_before_extraction(rows, "member hash or size mismatch")

    def test_member_size_mismatch_rejected(self):
        rows = self.entries()
        entry, data = rows[0]
        entry.size += 1
        rows[0] = (entry, data + b"x")
        self.rejected_before_extraction(rows, "member size mismatch")

    def test_archive_hash_mismatch_rejected(self):
        self.write_fixture(self.entries())
        path = self.root / inputs.ARCHIVE
        path.write_bytes(path.read_bytes() + b"foreign")
        with self.assertRaisesRegex(ValueError, "archive hash or size mismatch"):
            inputs.read_bundle(self.root)

    def test_incomplete_declared_closure_rejected(self):
        manifest = copy.deepcopy(self.manifest)
        del manifest["ordered_unit_graph"][manifest["ordered_roots"][-1]]
        self.write_fixture(self.entries(), manifest=manifest)
        with self.assertRaisesRegex(ValueError, "incomplete bridge root graph"):
            inputs.read_bundle(self.root)

    def test_historical_stage0_pair_must_match_both_hashes(self):
        manifest = {"stage0": {}}
        for name in inputs.STAGE0:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            data = name.encode()
            path.write_bytes(data)
            manifest["stage0"][name] = {"bytes": len(data), "sha256": inputs.digest(data)}
        inputs.verify_stage0(self.root, manifest)
        path.write_bytes(b"foreign" + data[7:])
        with self.assertRaisesRegex(ValueError, "historical stage0 mismatch"):
            inputs.verify_stage0(self.root, manifest)

    def test_reviewed_patch_texts_and_final_origins_are_hash_bound(self):
        provenance = self.manifest["provenance"]
        for row in provenance["reviewed_source_changes"]:
            self.assertEqual(inputs.digest(row["reviewed_patch"].encode()), row["reviewed_patch_sha256"])
            for name, change in row["files"].items():
                self.assertEqual(inputs.digest(self.contents["bridge/" + name]), change["b6_sha256"])
        projection = provenance["historical_projection"]
        self.assertEqual(sum(len(row["blank_declarations"]) for row in projection), 4)
        self.assertTrue(provenance["transformations_are_provenance_only"])

    def test_syntax_refresh_preserves_the_historical_seed_and_tracks_every_patch(self):
        provenance = self.manifest["provenance"]
        refresh = provenance["syntax_refresh"]
        self.assertEqual(inputs.digest(refresh["reviewed_patch"].encode()),
                         refresh["reviewed_patch_sha256"])
        expected = {"bridge/compiler/" + name for name in
                    ("parse_a.ouro", "parse_b.ouro", "parser_file.ouro", "preprocess_import.ouro")}
        self.assertEqual(set(refresh["files"]), expected)
        for name, row in refresh["files"].items():
            with self.subTest(member=name):
                actual = inputs.digest(self.contents[name])
                self.assertEqual(actual, row["sha256"])
                self.assertEqual(actual, provenance["source_origins"][name]["syntax_refresh_sha256"])
                self.assertNotEqual(actual, row["previous_sha256"])
                self.assertIn("--- a/" + name + "\n", refresh["reviewed_patch"])
                self.assertIn("+++ b/" + name + "\n", refresh["reviewed_patch"])
        inputs.verify_stage0(inputs.ROOT, self.manifest)


def run() -> None:
    result = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromTestCase(BootstrapInputTests))
    if not result.wasSuccessful():
        raise AssertionError("bootstrap input contract tests failed")


if __name__ == "__main__":
    unittest.main()
