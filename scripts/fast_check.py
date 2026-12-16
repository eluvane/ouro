"""Check independent Ouro roots with the installed compiler and collector."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from fast_check_graph import plan_changes
from fast_check_hints import source_hints
from fast_check_inventory import inventory_issues, native_law_issues
from local_scheduler import available_memory_mib, bounded_jobs
from ouro_seal import load_build_keys
from ourosmith.limits import RunResult, run_limited
from repo_support import configure_native_stack, sha256_file

ROOT = Path(__file__).resolve().parents[1]
PRODUCTION = ("compiler/", "std/", "runtime/", "tools/")
CHECK_MEMORY_MIB = 4096
EFFECT = re.compile(rb"(?:^|\s)(?:effect|perform|handle)\s")


def git(root: Path, *words: str) -> str:
    result = subprocess.run(["git", *words], cwd=root, capture_output=True, timeout=30, check=False)
    if result.returncode:
        raise ValueError(f"git {words[0]} failed: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout.decode("utf-8")


def changed_files(root: Path, base: str | None) -> tuple[list[str], list[str]]:
    revision = "HEAD"
    if base is not None:
        commit = git(root, "rev-parse", "--verify", "--end-of-options", base + "^{commit}").strip()
        revision = git(root, "merge-base", "HEAD", commit).strip()
    modified = git(root, "diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", revision, "--")
    extra = git(root, "ls-files", "-z", "--others", "--exclude-standard")
    tracked = git(root, "ls-files", "-z", "--cached")
    changed = sorted(set((modified + extra).split("\0")) - {""})
    visible = sorted((set((tracked + extra).split("\0")) - {""}) - {p for p in changed if not (root / p).is_file()})
    return changed, visible


def clean_path(value: str) -> str:
    if not value or value.startswith("-") or any(c in value for c in "\r\n\0") or (os.name == "posix" and "\\" in value):
        raise ValueError(f"invalid source path {value!r}")
    return value


def file_name(path: Path) -> str:
    path = path if path.is_absolute() else Path.cwd() / path
    if path.suffix != ".ouro" or not path.is_file():
        raise ValueError(f"expected a readable .ouro file: {path}")
    return clean_path((path.relative_to(ROOT) if path.is_relative_to(ROOT) else path).as_posix())


@dataclass(frozen=True)
class Selection:
    roots: list[str]
    issues: list[str]


def report_issues(issues: list[str]) -> list[str]:
    for issue in issues:
        print(f"FAST_CHECK_FAIL {issue}", file=sys.stderr, flush=True)
    return issues


def select_files(args: argparse.Namespace, scanner: Path | None) -> Selection:
    if args.files:
        sources = []
        errors = []
        for path in args.files:
            try:
                sources.append(file_name(path))
            except (OSError, ValueError) as exc:
                if args.watch:
                    raise
                errors.append(str(exc))
        sources = list(dict.fromkeys(sources))
        return Selection(sources, report_issues(errors) + preflight(sources, scanner))

    from ci_gate import compiler_fixture_roots
    from ci_sample_paths import _inventory

    changed, visible = changed_files(ROOT, args.base)
    touched = [p for p in changed if p.endswith(".ouro")]
    visible_set = set(visible)
    issues = preflight([p for p in touched if p in visible_set], scanner, changed)
    issues.extend(report_issues(inventory_issues(ROOT, visible)))
    if not touched:
        return Selection([], issues)
    fixtures = set()
    try:
        fixtures.update(compiler_fixture_roots(ROOT))
    except (OSError, ValueError) as exc:
        issues.extend(report_issues([f"compiler fixture inventory: {exc}"]))
    try:
        samples, _, _ = _inventory(ROOT)
        fixtures.update(samples)
    except (OSError, ValueError) as exc:
        issues.extend(report_issues([f"sample inventory: {exc}"]))
    changed_roots = {p for p in touched if not p.startswith("tests/") or p in fixtures}
    sources = [p for p in visible if p.endswith(".ouro") and
               (p.startswith(PRODUCTION) or p in fixtures or p in changed_roots)]
    for path in sorted(set(touched) - changed_roots):
        print(f"FIXTURE {path} (dependency only, pass explicitly to check as a root)")
    cache = None if args.no_cache else ROOT / "_cache" / "fast-check"
    plan = plan_changes(ROOT, touched, sources, cache, include_changed=False)
    print(f"FAST_PLAN changed={len(touched)} affected={len(plan.roots)} indexed_hits={plan.reused_files}", flush=True)
    for path, declarations in sorted(plan.declaration_changes.items()):
        for name, kind in sorted(declarations.items()):
            print(f"  {path} {name} {kind}")
    roots = sorted(plan.roots, key=lambda p: (p not in changed_roots, p))
    return Selection(roots, issues + report_issues(plan.issues))


def binary(directory: Path, name: str, override: str | None = None) -> Path:
    selected = os.environ.get(override) if override else None
    if selected is not None:
        candidates = [Path(selected)]
    else:
        candidates = [directory / name]
        if os.name == "nt":
            candidates.insert(0, directory / (name + ".exe"))
    for path in candidates:
        target = path if path.is_absolute() else ROOT / path
        if target.is_file() and os.access(target, os.X_OK):
            return target.resolve()
    raise ValueError(f"prepared {name} unavailable: {candidates[0]}")


def verify_tool(entry: str, executable: Path, compiler: Path) -> None:
    from native_tool_build import verify_published_tool

    logical = executable
    if os.name == "nt" and logical.suffix == ".exe":
        stem = logical.with_suffix("")
        if Path(str(stem) + ".build.json").exists() or not Path(str(logical) + ".build.json").exists():
            logical = stem
    try:
        verify_published_tool(argparse.Namespace(entry=entry, output=logical, compiler=compiler, fuel=60000))
    except (OSError, ValueError, RuntimeError, SystemExit) as exc:
        raise ValueError(f"prepared tool verification failed for {executable}: {exc}") from exc


class ToolFailure(ValueError):
    def __init__(self, tool: str, result: RunResult):
        self.result = result
        reason = "\n".join(part.strip() for part in (result.stderr, result.stdout) if part.strip())
        super().__init__(f"{tool} {result.classify()} exit={result.returncode} {reason}".strip())


@dataclass(frozen=True)
class Toolchain:
    compiler: Path
    collector: Path
    fuel: int

    def execute(self, arguments: list[str], timeout: int) -> str:
        result = run_limited(arguments, cwd=ROOT, timeout_s=timeout, memory_mb=CHECK_MEMORY_MIB,
                             env={**os.environ, "OURO_ROOT": str(ROOT)})
        if not result.ok:
            raise ToolFailure(Path(arguments[0]).name, result)
        return result.stdout

    def collect(self, path: str) -> list[str]:
        output = self.execute([str(self.collector), clean_path(path)], 60)
        rows = output.removesuffix("\n").split("\n")
        if not output or len(set(rows)) != len(rows):
            raise ValueError("empty or duplicate collector output")
        for unit in rows:
            clean_path(unit)
            if not (ROOT / unit).is_file():
                raise ValueError(f"missing unit {unit}")
        requested, returned = ROOT / path, ROOT / rows[-1]
        if not requested.samefile(returned) or not requested.parent.samefile(returned.parent):
            raise ValueError(f"collector returned a different root: {rows[-1]}")
        return rows

    def check(self, units: list[str], *, artifact: Path | None = None, timeout: int = 1800) -> None:
        entry = units[-1]
        args = [str(self.compiler), "check", entry, str(self.fuel)]
        if len(units) > 1 or EFFECT.search((ROOT / entry).read_bytes()):
            for unit in units:
                args.extend(["--unit", unit])
        if artifact is not None:
            args.extend(["--emit-checked-program", artifact.as_posix()])
        output = self.execute(args, timeout)
        if output.splitlines() != ["CHECK_OK"]:
            raise ValueError(f"expected CHECK_OK, got {output[:300]!r}")


def build_directory() -> Path:
    configured = os.environ.get("OURO_C_BUILD_DIR")
    if not configured:
        configured = str(load_build_keys(ROOT / "Ouro.seal").get("c_build_dir", "_build/c"))
    return ROOT / configured


def prepared_toolchain(directory: Path, fuel: int, compiler: Path | None = None) -> Toolchain:
    configure_native_stack()
    compiler = compiler or binary(directory, "ouro1", "OURO1_COMPILER")
    collector = binary(directory, "ouro-collect", "OURO_PREPARED_COLLECTOR")
    if "OURO_PREPARED_COLLECTOR" not in os.environ:
        verify_tool("tools/collect.ouro", collector, compiler)
    return Toolchain(compiler, collector, fuel)


def snapshot(paths: list[str]) -> dict[str, str]:
    return {path: sha256_file(ROOT / path) for path in paths}


@dataclass(frozen=True)
class Outcome:
    root: str
    error: str
    inputs: dict[str, str]


def check_root(tools: Toolchain, root: str) -> Outcome:
    inputs = {}
    try:
        units = tools.collect(root)
        inputs = snapshot(units)
        tools.check(units)
        if snapshot(units) != inputs:
            raise ValueError("input changed during compilation")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return Outcome(root, str(error) or type(error).__name__, inputs)
    return Outcome(root, "", inputs)


def production_path(path: Path) -> Path | None:
    # Lint both links into production and files imported through a production path.
    for candidate in (path.resolve(strict=True), Path(os.path.abspath(path))):
        if candidate.is_relative_to(ROOT):
            relative = candidate.relative_to(ROOT)
            if any(relative.is_relative_to(directory) for directory in PRODUCTION):
                return relative
    return None


def preflight(paths: list[str], scanner: Path | None, changed: list[str] | None = None) -> list[str]:
    issues = native_law_issues(paths if changed is None else changed)
    for path in paths:
        try:
            source = (ROOT / path).read_bytes().decode("utf-8")
            for hint in source_hints(path, source):
                print(hint, file=sys.stderr, flush=True)
            if scanner and (target := production_path(ROOT / path)) is not None:
                from strict_quality_firewall import scan_source

                for finding in scan_source(target, source, {}, "release", prepared=scanner):
                    if finding.blocking:
                        issues.append(f"{path}:{finding.line}:{finding.column}: {finding.code} {finding.message} {finding.replacement}")
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            issues.append(f"{path}: {error}")
    return report_issues(issues)


def jobs_for(n: int, requested: int) -> int:
    if n <= 1 or requested == 1:
        return 1
    available = available_memory_mib()
    maximum = max(1, available // CHECK_MEMORY_MIB) if available else 1
    return max(1, min(n, maximum, bounded_jobs(requested)))


def report(result: Outcome) -> Outcome:
    if result.error:
        print(f"CHECK_FAIL {result.root}: {result.error}", file=sys.stderr, flush=True)
    else:
        print(f"CHECK_OK {result.root}", flush=True)
    return result


def run_batch(tools: Toolchain, roots: list[str], jobs: int) -> list[Outcome]:
    count = jobs_for(len(roots), jobs)
    if count == 1:
        return [report(check_root(tools, root)) for root in roots]
    with ThreadPoolExecutor(max_workers=count) as workers:
        pending = [workers.submit(check_root, tools, root) for root in roots]
        try:
            for completed in as_completed(pending):
                report(completed.result())
        finally:
            for future in pending:
                future.cancel()
    return [future.result() for future in pending]


def recheck_paths(results: list[Outcome]) -> list[str]:
    digests = {}
    changed = []
    for result in results:
        for path, digest in result.inputs.items():
            if path not in digests:
                try:
                    digests[path] = sha256_file(ROOT / path)
                except OSError:
                    digests[path] = None
            if digest != digests[path]:
                changed.append(result.root)
                break
    return changed


def watch(tools: Toolchain, results: list[Outcome], jobs: int, scanner: Path | None, issues: list[str]) -> int:
    latest = {result.root: result for result in results}
    versions = {path: (path.stat().st_mtime_ns, sha256_file(path))
                for path in (tools.compiler, tools.collector, scanner) if path}
    while True:
        if any(not item.inputs for item in latest.values()):
            print("FAST_CHECK_FAIL incomplete import graph, restart watch after fixing it", file=sys.stderr)
            return 1
        try:
            time.sleep(1)
            if any(path.stat().st_mtime_ns != version[0] for path, version in versions.items()):
                raise ValueError("toolchain changed, restart watch")
            paths = recheck_paths(list(latest.values()))
        except KeyboardInterrupt:
            return int(bool(issues) or any(item.error for item in latest.values()))
        if not paths:
            continue
        if any(sha256_file(path) != version[1] for path, version in versions.items()):
            raise ValueError("toolchain changed, restart watch")
        if "OURO_PREPARED_COLLECTOR" not in os.environ:
            verify_tool("tools/collect.ouro", tools.collector, tools.compiler)
        if scanner:
            verify_tool("tools/strict/main.ouro", scanner, tools.compiler)
        issues = preflight(list(latest), scanner)
        for result in run_batch(tools, paths, jobs):
            latest[result.root] = result


def arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="ouro1 check --fast", allow_abbrev=False, description=__doc__)
    parser.add_argument("files", nargs="*", type=Path, help="check these roots instead of the current Git changes")
    parser.add_argument("--base", metavar="REF", help="include commits since the merge base with REF")
    parser.add_argument("--jobs", type=int, default=2, help="maximum concurrent compiler processes")
    parser.add_argument("--fuel", type=int, default=os.environ.get("OURO1_CHECK_FUEL") or "16000")
    parser.add_argument("--no-cache", action="store_true", help="do not read or write the declaration index")
    parser.add_argument("--lint", action="store_true", help="require the prepared strict quality scanner")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--plan", action="store_true", help="list selected roots and hints without compiling")
    modes.add_argument("--watch", action="store_true", help="monitor explicit files and their imports until interrupted")
    args = parser.parse_args(argv)
    if args.base is not None and args.files:
        parser.error("--base requires Git selection, without explicit files")
    if args.watch and not args.files:
        parser.error("--watch requires at least one source file")
    if args.jobs < 1 or args.fuel < 0:
        parser.error("--jobs must be positive and --fuel must be nonnegative")
    return args


def main(argv: list[str] | None = None) -> int:
    args = arguments(argv)
    try:
        directory = build_directory()
        scanner = binary(directory, "ouro-strict-quality-firewall") if args.lint else None
        compiler = None
        if scanner:
            compiler = binary(directory, "ouro1", "OURO1_COMPILER")
            verify_tool("tools/strict/main.ouro", scanner, compiler)
        selection = select_files(args, scanner)
        issues = selection.issues
        if args.plan:
            for path in selection.roots:
                print(f"PLAN {path}")
            print(f"FAST_PLAN roots={len(selection.roots)} compiler=not-run")
            return int(bool(issues))
        if not selection.roots:
            print("FAST_CHECK no affected Ouro roots, compiler not run")
            return int(bool(issues))
        tools = prepared_toolchain(directory, args.fuel, compiler)
        results = run_batch(tools, selection.roots, args.jobs)
        failures = len(issues) + sum(bool(item.error) for item in results)
        print(f"FAST_CHECK roots={len(results)} failures={failures}", flush=True)
        if args.watch:
            return watch(tools, results, args.jobs, scanner, issues)
        return int(bool(failures))
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"FAST_CHECK_FAIL {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
