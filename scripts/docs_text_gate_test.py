#!/usr/bin/env python3

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import docs_text_gate as gate
from ourosmith.limits import clean_env


class RoutingTests(unittest.TestCase):
    def test_existing_readme_prose_with_badges_unicode_and_example(self):
        body = (gate.ROOT / "README.md").read_text(encoding="utf-8")
        self.assertTrue(gate.text_only_change("README.md", body, body + "\nSupporting prose.\n"))
        for before, after in (
            ("©", "(c)"),
            ("<picture>", "<picture class='new'>"),
            ("readme-example:", "sample:"),
            ("```ouro\n", "```ouro\n-- Example edit.\n"),
        ):
            with self.subTest(before=before):
                self.assertIn(before, body)
                self.assertFalse(gate.text_only_change("README.md", body, body.replace(before, after)))

    def test_fences_and_indented_code(self):
        before = "Heading\n\n````ouro\nold\n```\n````\n\nPlain prose.\n"
        self.assertTrue(gate.text_only_change("docs/tcb.md", before, before.replace("Plain", "New")))
        for old, new in (
            (before, before.replace("old", "new")),
            (before, before.replace("````ouro", "````sh")),
            (before, "Heading\n\nPlain prose.\n"),
            (before, before.replace("\n````\n", "\n")),
            ("\n~~~ouro\nold\n~~~\n", "\n~~~ouro\nnew\n~~~\n"),
            ("\n      old\n", "\n      new\n"),
            ("\n>     old\n", "\n>     new\n"),
            ("\n-     old\n", "\n-     new\n"),
            ("> ```ouro\n> old\n> ```\n", "> ```ouro\n> new\n> ```\n"),
        ):
            with self.subTest(old=old, new=new):
                self.assertFalse(gate.text_only_change("docs/tcb.md", old, new))

    def test_uncertain_changes_keep_the_compiled_route(self):
        for path in (
            "docs/api/std_io.md", "docs/ci.md", "docs/releasing.md", "RELEASE_HISTORY.md",
            "docs/../compiler/README.md", "compiler/elab.ouro", "compiler/README.md",
        ):
            with self.subTest(path=path):
                self.assertFalse(gate.text_only_change(path, "old", "new"))
        self.assertFalse(gate.text_only_change("AGENTS.md", None, "new"))
        self.assertFalse(gate.text_only_change("AGENTS.md", "old", None))
        self.assertFalse(gate.text_only_change("AGENTS.md", "old", "[link](unknown:target)"))
        self.assertFalse(gate.text_only_change("AGENTS.md", "old", "[link](https:target)"))
        self.assertFalse(gate.text_only_change("AGENTS.md", "old", "[link](docs%5ctarget)"))
        self.assertFalse(gate.text_only_change("AGENTS.md", "old", "[link](\n target.md)"))
        self.assertFalse(gate.text_only_change("AGENTS.md", "old", "plain\rafter"))

    def test_exact_git_diff_requires_only_existing_regular_docs(self):
        old_commit, new_commit = "1" * 40, "2" * 40
        old_blob, new_blob = "3" * 40, "4" * 40
        old_path, new_path = old_blob.encode("ascii"), new_blob.encode("ascii")
        root = Path("test-root")
        modified = b":100644 100644 %s %s M\x00AGENTS.md\x00" % (old_path, new_path)
        with patch.object(gate, "_git", side_effect=[modified, b"Before", b"After"]) as git:
            self.assertTrue(gate.text_only_git_changes(root, old_commit, new_commit, ["AGENTS.md"]))
        self.assertIn("--no-renames", git.call_args_list[0].args)
        self.assertEqual(git.call_args_list[0].args[-3:], (old_commit, new_commit, "--"))
        self.assertEqual(git.call_args_list[1].args, (root, "cat-file", "blob", old_blob))
        self.assertEqual(git.call_args_list[2].args, (root, "cat-file", "blob", new_blob))

        for diff in (
            b":000000 100644 %s %s A\x00AGENTS.md\x00" % (b"0" * 40, new_path),
            b":100644 000000 %s %s D\x00AGENTS.md\x00" % (old_path, b"0" * 40),
            b":100644 120000 %s %s T\x00AGENTS.md\x00" % (old_path, new_path),
            b":100644 100755 %s %s M\x00AGENTS.md\x00" % (old_path, new_path),
            b":100644 100644 %s %s R100\x00old.md\x00AGENTS.md\x00" % (old_path, new_path),
            modified + modified.replace(b"AGENTS.md", b"compiler/elab.ouro"),
        ):
            with self.subTest(diff=diff), patch.object(gate, "_git", return_value=diff) as git:
                self.assertFalse(gate.text_only_git_changes(root, old_commit, new_commit, ["AGENTS.md"]))
                self.assertEqual(git.call_count, 1)

        with patch.object(gate, "_git", side_effect=subprocess.TimeoutExpired("git", 15)):
            self.assertFalse(gate.text_only_git_changes(root, old_commit, new_commit, ["AGENTS.md"]))
        with patch.object(gate, "_git") as git:
            self.assertFalse(gate.text_only_git_changes(root, "main", new_commit, ["AGENTS.md"]))
            git.assert_not_called()


class DocumentationTests(unittest.TestCase):
    def test_broken_links_and_documented_paths_before_and_after_staging(self):
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, clean_env(), clear=True):
            root = Path(work).resolve()
            subprocess.run(["git", "init", "--quiet", "--template="], cwd=root, check=True, timeout=15)
            policy = root / gate.POLICY
            policy.parent.mkdir(parents=True)
            policy.write_bytes((gate.ROOT / gate.POLICY).read_bytes())
            (root / "present.md").write_text("# Present\n", encoding="utf-8")
            (root / ".gitignore").write_text("ignored.md\n", encoding="utf-8")
            (root / "ignored.md").write_text("[ignored](missing.md)\n", encoding="utf-8")
            lines = [
                "[Valid](../present.md#present)",
                "[External](https://ouro.example/a)",
                "[Broken](../missing.md)",
                "[Escape](../../outside.md)",
                "[Reference]: ../ref.md",
                "Path `runtime/missing.c`.",
                "Path `runtime/missing.c`",
            ]
            page = root / "docs/page.md"
            page.parent.mkdir()
            generated = root / "docs/api/generated.md"
            generated.parent.mkdir()
            generated.write_text("[generated](missing.md)\n", encoding="utf-8")
            page.write_text("\n".join(lines) + "\n", encoding="utf-8")
            expected = [
                "docs/page.md:3: broken Markdown link: ../missing.md",
                "docs/page.md:4: relative Markdown link escapes repository: ../../outside.md",
                "docs/page.md:5: broken Markdown link: ../ref.md",
                "docs/page.md:7: documented path does not exist: runtime/missing.c",
            ]
            for staged in (False, True):
                with self.subTest(staged=staged):
                    if staged:
                        subprocess.run(["git", "add", "--", "docs/page.md"], cwd=root, check=True, timeout=15)
                    checked = ("docs/page.md:", "ignored.md:", "docs/api/generated.md:")
                    self.assertEqual([issue for issue in gate.documentation_issues(root) if issue.startswith(checked)], expected)
            page.write_text("[Valid](../present.md)\n", encoding="utf-8")
            self.assertFalse(any(issue.startswith("docs/page.md:") for issue in gate.documentation_issues(root)))
            page.unlink()
            with self.assertRaises(FileNotFoundError):
                list(gate.documentation_issues(root))

    def test_canonical_contracts_fail_when_only_prose_or_markers_change(self):
        changes = {
            "README.md": [("readme-example:", "sample:")],
            "docs/README.md": [("## Getting started", "## First steps"), ("](syntax.md)", "](syntax.md#syntax)")],
            "docs/stability.md": [("pre-1.0", "version 1")],
            "docs/syntax.md": [("list literals", "lists")],
        }
        read_text = Path.read_text

        def altered_content(path, *args, **kwargs):
            body = read_text(path, *args, **kwargs)
            rel = path.relative_to(gate.ROOT).as_posix()
            for old, new in changes.get(rel, ()):
                body = re.sub(re.escape(old), new, body, flags=re.IGNORECASE)
            return body

        with patch.object(Path, "read_text", altered_content):
            issues = list(gate.documentation_issues(gate.ROOT))
        self.assertIn("README.md: synchronized Ouro example marker or block is missing", issues)
        self.assertIn("docs/README.md: missing public contract phrase: ## Getting started", issues)
        self.assertIn("docs/README.md: missing canonical index link: syntax.md", issues)
        self.assertIn("docs/stability.md: missing public contract phrase: pre-1.0", issues)
        self.assertIn("docs/syntax.md: syntax documentation missing active form: list literals", issues)


if __name__ == "__main__":
    unittest.main()
