#!/usr/bin/env python3
"""Real filesystem contracts for proven Python work rewrites; no source execution."""
from __future__ import annotations

import copy
import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import redundant_work_fix as fixer
from redundant_work_fix import _check_source
from structural_quality_python_work import python_redundant_work


@unittest.skipUnless(sys.platform.startswith("linux"), "checked source metadata is Linux-specific")
class CheckedPythonFix(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.source = self.root / "source.py"
        self.bytes = b"values = [1, 2] + [3]\n"
        self.source.write_bytes(self.bytes)

    def arguments(self, *, path=None, data=None):
        path = self.source if path is None else path
        data = self.bytes if data is None else data
        encoding, _ = fixer.tokenize.detect_encoding(fixer.io.BytesIO(data).readline)
        source = data.decode(encoding)
        return path, self.root, hashlib.sha256(data).hexdigest(), python_redundant_work(path.name, source)

    def test_validated_fix_is_applied_and_idempotent(self):
        result = fixer.apply_python_fixes(*self.arguments())
        self.assertEqual(result["status"], "ok", result)
        self.assertTrue(result["changed"])
        self.assertEqual(self.source.read_bytes(), b"values = [1, 2, 3]\n")
        self.assertEqual(len(result["fixes"]), 1)
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["sha256"], hashlib.sha256(self.source.read_bytes()).hexdigest())
        repeated = fixer.apply_python_fixes(*self.arguments(data=self.source.read_bytes()))
        self.assertEqual(repeated["status"], "ok", repeated)
        self.assertFalse(repeated["changed"])
        self.assertEqual(list(self.root.iterdir()), [self.source])

    def test_unicode_crlf_and_cookie_encoding_are_preserved(self):
        for data in ('label = "ёж"; values = [1] + ["漢"]\r\n'.encode(),
                     b'\xef\xbb\xbfvalues = [1] + [2]\r\n',
                     b'# coding: latin-1\r\nlabel = "\xe9"; values = [1] + [2]\r\n'):
            with self.subTest(data=data):
                self.source.write_bytes(data)
                result = fixer.apply_python_fixes(*self.arguments(data=data))
                self.assertEqual(result["status"], "ok", result)
                installed = self.source.read_bytes()
                self.assertTrue(installed.endswith(b"\r\n"))
                self.assertEqual(installed.startswith(b"\xef\xbb\xbf"), data.startswith(b"\xef\xbb\xbf"))
                self.assertEqual(installed.split(b"values = ")[0], data.split(b"values = ")[0])

    def test_ownership_mode_attributes_preserved_and_mtime_advances(self):
        self.source.chmod(0o640)
        os.utime(self.source, ns=(123000000000, 456000000000))
        os.setxattr(self.source, "user.redundant-work-test", b"attribute\0\xff")
        previous = self.source.stat()
        result = fixer.apply_python_fixes(*self.arguments())
        current = self.source.stat()
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual((current.st_mode, current.st_uid, current.st_gid),
                         (previous.st_mode, previous.st_uid, previous.st_gid))
        self.assertGreater(current.st_mtime_ns, previous.st_mtime_ns)
        self.assertEqual(os.getxattr(self.source, "user.redundant-work-test"), b"attribute\0\xff")

    def test_stale_hash_and_readonly_source_refuse_without_writes(self):
        args = list(self.arguments())
        args[2] = "0" * 64
        result = fixer.apply_python_fixes(*args)
        self.assertEqual(result["status"], "refused")
        self.assertFalse(result["changed"])
        self.assertEqual(self.source.read_bytes(), self.bytes)
        self.source.chmod(0o444)
        result = fixer.apply_python_fixes(*self.arguments())
        self.assertEqual(result["status"], "refused")
        self.assertEqual(self.source.read_bytes(), self.bytes)

    def test_existing_hardlink_and_symlink_are_refused(self):
        alias = self.root / "alias.py"
        os.link(self.source, alias)
        result = fixer.apply_python_fixes(*self.arguments())
        self.assertEqual(result["status"], "refused")
        self.assertEqual(alias.read_bytes(), self.bytes)
        alias.unlink()
        alias.symlink_to(self.source)
        result = fixer.apply_python_fixes(*self.arguments(path=alias))
        self.assertEqual(result["status"], "refused")
        self.assertEqual(self.source.read_bytes(), self.bytes)

    def test_parent_symlink_and_outside_root_are_refused(self):
        real = self.root / "real"
        real.mkdir()
        source = real / "source.py"
        source.write_bytes(self.bytes)
        alias = self.root / "alias"
        alias.symlink_to(real, target_is_directory=True)
        result = fixer.apply_python_fixes(*self.arguments(path=alias / "source.py"))
        self.assertEqual(result["status"], "refused")
        result = fixer.apply_python_fixes(self.source, real, self.arguments()[2], self.arguments()[3])
        self.assertEqual(result["status"], "refused")
        self.assertEqual(source.read_bytes(), self.bytes)

    def test_serialized_replacement_cannot_inject_an_edit(self):
        args = list(self.arguments())
        args[3] = copy.deepcopy(args[3])
        args[3][0]["safe_fix"]["replacement"] = "dangerous()"
        result = fixer.apply_python_fixes(*args)
        self.assertEqual(result["status"], "refused")
        self.assertEqual(self.source.read_bytes(), self.bytes)
        args = list(self.arguments())
        args[3][0]["rule_id"] = "UNKNOWN"
        self.assertEqual(fixer.apply_python_fixes(*args)["status"], "refused")

    def test_malformed_serialized_location_is_a_refusal(self):
        for field, value in (("snippet", []), ("file", {}), ("line", True), ("column", None)):
            with self.subTest(field=field):
                args = list(self.arguments())
                args[3][0][field] = value
                result = fixer.apply_python_fixes(*args)
                self.assertEqual(result["status"], "refused", result)
                self.assertEqual(self.source.read_bytes(), self.bytes)

    def test_nested_concatenations_have_one_fix_and_duplicates_are_deduplicated(self):
        data = b"values = ([1] + [2]) + [3] + [4]\nother = [5] + [6]\n"
        self.source.write_bytes(data)
        args = list(self.arguments(data=data))
        self.assertEqual(len(args[3]), 2)
        args[3].append(copy.deepcopy(args[3][0]))
        result = fixer.apply_python_fixes(*args)
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(len(result["fixes"]), 2)
        self.assertEqual(self.source.read_bytes(), b"values = [1, 2, 3, 4]\nother = [5, 6]\n")

    def test_malformed_or_oversize_source_is_preserved(self):
        data = b"def invalid(:\n"
        self.source.write_bytes(data)
        result = fixer.apply_python_fixes(self.source, self.root, hashlib.sha256(data).hexdigest(), [])
        self.assertEqual(result["status"], "error")
        self.assertEqual(self.source.read_bytes(), data)
        self.source.write_bytes(self.bytes)
        result = fixer.apply_python_fixes(*self.arguments(), max_source_bytes=5)
        self.assertEqual(result["status"], "refused")
        self.assertEqual(self.source.read_bytes(), self.bytes)

    def test_concurrent_change_before_replace_is_preserved(self):
        check = _check_source
        calls = []

        def mutate_then_check(*args):
            calls.append(True)
            if len(calls) == 2:
                self.source.write_bytes(b"concurrent = 'before'\n")
            return check(*args)

        with patch.object(fixer, "_check_source", side_effect=mutate_then_check):
            result = fixer.apply_python_fixes(*self.arguments())
        self.assertEqual(result["status"], "refused", result)
        self.assertFalse(result["changed"])
        self.assertEqual(self.source.read_bytes(), b"concurrent = 'before'\n")
        self.assertEqual(list(self.root.iterdir()), [self.source])

    def test_unexpected_postreplace_content_is_preserved_with_recovery(self):
        replace = os.replace

        def mutate_after_replace(source, destination):
            replace(source, destination)
            if Path(destination) == self.source:
                self.source.write_bytes(b"concurrent = 'after'\n")

        with patch.object(fixer.os, "replace", side_effect=mutate_after_replace):
            result = fixer.apply_python_fixes(*self.arguments())
        self.assertIn(result["status"], {"error", "refused"}, result)
        self.assertEqual(self.source.read_bytes(), b"concurrent = 'after'\n")
        self.assertTrue(any(issue["phase"] == "fix-recovery" for issue in result["issues"]))
        recovery = [path for path in self.root.iterdir() if path != self.source]
        self.assertEqual(len(recovery), 1)
        self.assertEqual(recovery[0].read_bytes(), self.bytes)

    def test_failed_recheck_rolls_back_only_our_unchanged_candidate(self):
        open_file = os.open
        calls = []

        def fail_one_recheck(path, flags, *args, **kwargs):
            if Path(path) == self.source:
                calls.append(True)
                if len(calls) == 2:
                    raise OSError("simulated installed-source open failure")
            return open_file(path, flags, *args, **kwargs)

        with patch.object(fixer.os, "open", side_effect=fail_one_recheck):
            result = fixer.apply_python_fixes(*self.arguments())
        self.assertEqual(result["status"], "error", result)
        self.assertFalse(result["changed"])
        self.assertEqual(self.source.read_bytes(), self.bytes)
        self.assertEqual(list(self.root.iterdir()), [self.source])

    def test_edit_to_old_inode_at_replace_is_recovered(self):
        replace = os.replace
        calls = []

        def edit_old_inode(source, destination):
            calls.append(True)
            if len(calls) == 1:
                self.source.write_bytes(b"concurrent = 'old inode'\n")
            replace(source, destination)

        with patch.object(fixer.os, "replace", side_effect=edit_old_inode):
            result = fixer.apply_python_fixes(*self.arguments())
        self.assertEqual(result["status"], "error", result)
        self.assertFalse(result["changed"])
        self.assertEqual(self.source.read_bytes(), b"concurrent = 'old inode'\n")

    def test_comments_prevent_autofix_and_keep_source_bytes(self):
        data = b"values = ([1,  # retain this reason\n] + [2])\n"
        self.source.write_bytes(data)
        result = fixer.apply_python_fixes(*self.arguments(data=data))
        self.assertEqual(result["status"], "ok", result)
        self.assertFalse(result["changed"])
        self.assertEqual(self.source.read_bytes(), data)


class UnsupportedHost(unittest.TestCase):
    def test_unsupported_metadata_host_is_refused(self):
        with patch.object(fixer.sys, "platform", "win32"):
            result = fixer.apply_python_fixes(Path("source.py"), Path("."), "", [])
        self.assertEqual(result["status"], "refused")


if __name__ == "__main__":
    unittest.main()
