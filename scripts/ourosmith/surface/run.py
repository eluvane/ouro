"""Surface/tool differential properties, executed through bounded native tools."""
from __future__ import annotations

import json
import re
import shutil
import sys
import time
from functools import partial
from pathlib import Path

from local_scheduler import Allocation, Task, available_memory_mib, run_tasks
from ourosmith import ROOT, host
from ourosmith.host import binary, environment, job_count
from ourosmith.limits import RunResult, run_limited
from ourosmith.report import Finding, Report, finding_size
from ourosmith.surface import gen
from ourosmith.surface.mutate import Mutation, mutations
from ourosmith.surface.recipe_pool import LARGE_RECIPES, measure_recipe_pool, overlap_enabled

_SNAPSHOT_HEADER = "ouro.checked-program.v1\n"
_SNAPSHOT_TOKENS = re.compile(r"(?:(?:0|[1-9][0-9]*) )+")


def checked_program_snapshot(path: Path) -> str:
    """Read the compiler's complete, alpha-stable diagnostic snapshot.

    Ouro serializes checked declarations and resolves global IDs to names.
    This host checks framing only; there is no JSON replay or host type synthesis.
    """
    text = path.read_text(encoding="ascii")
    if not text.startswith(_SNAPSHOT_HEADER) or not text.endswith(" \n"):
        raise ValueError("invalid checked-program snapshot")
    start = len(_SNAPSHOT_HEADER)
    end = len(text) - 1
    # Bound the regex backtracking stack by the number of tokens per match.
    # A decimal numeral may cross 64 KiB, so split only after a space.
    while start < end:
        space = text.find(" ", start + 64 * 1024, end)
        stop = end if space < 0 else space + 1
        if _SNAPSHOT_TOKENS.fullmatch(text, start, stop) is None:
            raise ValueError("invalid checked-program snapshot")
        start = stop
    return text


class StepFailure(Exception):
    def __init__(self, prop, expected, actual, classification="property-violation"):
        self.prop, self.expected, self.actual, self.classification = prop, expected, actual, classification
        super().__init__(prop)


def _checked_emit_accepted(stderr: str) -> bool:
    return stderr.split("\n")[:-1].count("CHECK_OK") == 1


class _SurfaceHost:
    def __init__(self):
        self.config = host.build_config()
        self.env = environment(config=self.config)
        self.cc = shutil.which("gcc") or shutil.which("cc")


class SurfaceRunner:
    def __init__(self, report: Report, work: Path, seeds: list[int], *, depth=4, timeout=20, memory_mb=1024, shrink_budget=40,
                 overrides=None, native_work=None, bound_tools_only=False, allocation=None, import_parser=None,
                 host_setup: _SurfaceHost | None = None):
        self.report, self.work, self.seeds = report, work.resolve(), seeds
        self.depth, self.timeout, self.memory_mb = depth, timeout, memory_mb
        self.allocation = allocation
        self.memory_budget_mib = (allocation.memory_mib if allocation is not None
                                  else available_memory_mib(minimum_mib=memory_mb))
        if self.memory_budget_mib is not None and memory_mb > self.memory_budget_mib:
            raise ValueError(f"surface command needs {memory_mb} MiB, budget is {self.memory_budget_mib} MiB")
        self.shrink_budget = shrink_budget
        self.summary = report.layer("surface")
        self.coverage = {"features": {}, "negative_kinds": {}, "properties": {}, "seed_cases": {}}
        self.summary.coverage = self.coverage
        self._host = _SurfaceHost() if host_setup is None else host_setup
        self.env = self._host.env.copy()
        if allocation is not None:
            self.env.update(allocation.environment())
        self.overrides = overrides or {}
        self.bound_tools_only = bound_tools_only
        self.native_work = Path(native_work) if native_work is not None else self.work / "native-objects"
        self.import_parser = import_parser
        self.compiler = self.tool("ouro1")
        # Hosted checks must use the prepared producer and collector rather
        # than starting a shared tool build inside the runtime deadline.
        self.env["OURO1_COMPILER"] = self.compiler.as_posix()
        if "ouro-collect" in self.overrides:
            self.env["OURO_C_BUILD_DIR"] = self.overrides["ouro-collect"].parent.as_posix()
        if "ouro-fmt" in self.overrides:
            self.env["OURO_HOSTED_FMT"] = self.overrides["ouro-fmt"].as_posix()
        self.runtime_printer = self.overrides.get("runtime-printer", ROOT / "runtime/ouro_eval_main.c")
        self.module_cache = self.overrides.get("module-cache", ROOT / "scripts/selfhost_module_cache.py")
        self.cc = self._host.cc
        self.sequence = 0
        self.seed = 0
        self.case_id = ""
        self.input = None

    def tool(self, name):
        if name in self.overrides:
            return self.overrides[name]
        if self.bound_tools_only:
            raise StepFailure("surface-tool", "prepared tool", name, "oracle-unavailable")
        return binary(name, directory=self._host.config.path("c_build_dir"))

    def count(self, group, name):
        counts = self.coverage[group]
        counts[name] = counts.get(name, 0) + 1

    def command(self, argv, directory: Path, prop: str, *, env=None, stdin=None, timeout=None) -> RunResult:
        argv = [arg.as_posix() if isinstance(arg, Path) else str(arg) for arg in argv]
        timeout = self.timeout if timeout is None else timeout
        if env and self.allocation is not None:
            env = {**env, **self.allocation.environment()}
        result = run_limited(argv, cwd=directory, env=env or self.env,
                             stdin_text=stdin, timeout_s=timeout, memory_mb=self.memory_mb)
        self.sequence += 1
        logs = self.work / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        header = json.dumps({"argv": list(map(str, argv)), "status": result.classify(), "exit_code": result.returncode,
                             "timeout_s": timeout, "elapsed_s": result.elapsed_s, "peak_rss_mb": result.peak_rss_mb})
        with (logs / f"{self.sequence:05}-{prop}.log").open("w", encoding="utf-8") as log:
            log.writelines((header, "\n", result.stdout, result.stderr))
        if result.classify() not in {"ok", "nonzero"}:
            raise StepFailure(prop, "normal process termination", self.output(result), result.classify())
        return result

    def output(self, result: RunResult):
        return {"status": result.classify(), "exit_code": result.returncode,
                "stdout": result.stdout.replace(str(self.work), "$WORK").replace(self.work.as_posix(), "$WORK"),
                "stderr": result.stderr.replace(str(self.work), "$WORK").replace(self.work.as_posix(), "$WORK")}

    def require(self, condition, prop, expected, actual, classification="property-violation"):
        self.summary.property_checks += 1
        self.count("properties", prop)
        if not condition:
            raise StepFailure(prop, expected, actual, classification)

    def record(self, failure: StepFailure, expr=None):
        original_size = finding_size(self.input)
        attempts = 0
        if expr is not None and self.shrink_budget:
            probe_report = Report(profile=self.report.profile, generator_hash=self.report.generator_hash, seeds=[self.seed], command="shrink")
            probe = SurfaceRunner(probe_report, self.work / "shrink", [self.seed], depth=self.depth,
                                  timeout=self.timeout, memory_mb=self.memory_mb, shrink_budget=0, overrides=self.overrides,
                                  native_work=self.native_work, bound_tools_only=self.bound_tools_only,
                                  allocation=self.allocation, host_setup=self._host)
            probe.seed, probe.case_id = self.seed, self.case_id

            def still_fails(candidate):
                try:
                    probe.positive(candidate)
                except StepFailure as result:
                    return (result.prop, result.classification) == (failure.prop, failure.classification)
                return False

            expr, attempts = gen.shrink(expr, still_fails, self.shrink_budget)
            self.input = {"ast": expr.json(), "source": gen.program(expr), "expected": gen.evaluate(expr)}
        self.report.add(Finding("surface", failure.prop, failure.classification, self.seed,
                                self.report.profile, self.report.generator_hash, self.case_id,
                                failure.prop, failure.expected, failure.actual, self.input,
                                f"python scripts/anvil.py replay --layer surface --seed {self.seed} --profile {self.report.profile} --depth {self.depth}",
                                original_size=original_size, shrunk_size=finding_size(self.input),
                                notes=[f"shrink attempts={attempts}"] if expr is not None else []))

    def check(self, path: Path, *, artifact=True, units=(), fuel=999999, env=None, timeout=None):
        target = path.with_suffix(".checked")
        target.unlink(missing_ok=True)
        args = [self.compiler.as_posix(), "check", path.as_posix(), str(fuel)]
        for unit in units:
            args += ["--unit", Path(unit).as_posix()]
        if artifact:
            args += ["--emit-checked-program", target.as_posix()]
        result = self.command(args, path.parent, "check", env=env, timeout=timeout)
        if not artifact or not result.ok:
            return result, None
        self.require(target.is_file(), "core-emitted", "fresh artifact", self.output(result))
        try:
            self.summary.property_checks += 1
            self.count("properties", "core-protocol")
            return result, checked_program_snapshot(target)
        except (OSError, UnicodeError, ValueError) as exc:
            raise StepFailure("core-protocol", "complete checked-program snapshot", str(exc)) from exc

    def accepts(self, path: Path, **kwargs):
        result, core = self.check(path, **kwargs)
        self.require(result.ok and "CHECK_OK" in result.stdout, "accepts-typed-source", "CHECK_OK and exit 0", self.output(result), "wrong-reject")
        return core

    def _emit_c(self, path: Path, units, check_source: bool, timeout, emit_env) -> RunResult:
        args = [self.compiler, path, "999999"]
        for unit in units:
            args += ["--unit", unit]
        if check_source:
            checked_args = [self.compiler, "check", *args[1:], "--emit-c"]
            try:
                result = self.command(checked_args, path.parent, "check-emit-c", env=emit_env, timeout=timeout)
            except StepFailure as failure:
                phase = "emit-c" if _checked_emit_accepted(failure.actual["stderr"]) else "check"
                raise StepFailure(phase, failure.expected, failure.actual, failure.classification) from None
            # The older CLI rejects unknown flags before reading source.
            if (result.returncode == 2 and not result.stdout
                    and result.stderr == "ouro1: unknown flag --emit-c\n"):
                self.accepts(path, artifact=False, units=units, timeout=timeout)
            else:
                self.require(_checked_emit_accepted(result.stderr), "accepts-typed-source", "CHECK_OK",
                             self.output(result), "wrong-reject")
                return result
        return self.command(args, path.parent, "emit-c", env=emit_env, timeout=timeout)

    def native(self, path: Path, *, units=(), io=False, arguments=(), env=None, stdin=None, compile_timeout=None,
               check_source=False, optimize_generated=True):
        units = tuple(units)
        if self.cc is None:
            if check_source:
                self.accepts(path, artifact=False, units=units, timeout=compile_timeout)
            raise StepFailure("native-compile", "installed C compiler", "unavailable", "oracle-unavailable")
        emit_env = {**self.env, "OURO_EMIT_IO_SHIMS": "1"}
        source_root = self.overrides.get("source-root", ROOT).resolve()
        paths = [(path.parent / unit).resolve() for unit in units]
        crypto_owner = "std/crypto.ouro"
        crypto = io and source_root / crypto_owner in paths
        if crypto:
            from frontend_regen import collect_units_many
            from native_tool_build import emission_environment, hook_named_getter
            from pack_frontend import hook_prelude_arithmetic, scoped_host_export_getters
            from repo_support import decode_source_text, relative_path
            from scoped_host_exports import ScopedExportIndex

            captured = {}

            def read_source(unit):
                data = unit.read_bytes()
                captured[unit.resolve()] = data
                return data

            entry = path.resolve().as_posix()
            closure = collect_units_many([entry], parse_bytes=self.import_parser, read_source=read_source)[entry]
            if [Path(unit).resolve() for unit in closure] != paths:
                raise StepFailure("emit-c", "ordered source closure", closure)
            labels = [relative_path(source_root, unit, resolve=False) for unit in paths]
            if not path.resolve().is_relative_to(source_root):
                labels[-1] = "_build/smith/generated-entry.ouro"
            sources = {label: decode_source_text(captured[unit]) for label, unit in zip(labels, paths, strict=True)}
            emit_env.update(emission_environment())

        emitted = path.with_suffix(".c")
        result = self._emit_c(path, units, check_source, compile_timeout, emit_env)
        self.require(result.ok and (not check_source or bool(result.stdout)), "emit-c",
                     "exit 0 and C source" if check_source else "exit 0", self.output(result))
        generated = result.stdout
        if crypto:
            if any(unit.read_bytes() != data for unit, data in captured.items()):
                raise StepFailure("emit-c", "unchanged source closure", "source changed during emission")
            try:
                generated = hook_prelude_arithmetic(generated, labels, labels, labels[-1], sources)
                export_index = ScopedExportIndex()
                bindings = scoped_host_export_getters(
                    generated, labels, labels, labels[-1], sources,
                    (("sha_compress", "sha_compress", (crypto_owner,)),), export_index=export_index)
                if "sha_compress_words" in export_index.declarations_for(crypto_owner, sources[crypto_owner]):
                    bindings.update(scoped_host_export_getters(
                        generated, labels, labels, labels[-1], sources,
                        (("sha_compress_words", "sha_compress_words", (crypto_owner,)),),
                        export_index=export_index, private_getters=True))
                for name, getter in bindings.items():
                    generated = hook_named_getter(generated, name, "ouro_wrap_quality_pure", scoped_getter=getter)
            except RuntimeError as error:
                raise StepFailure("emit-c", "source-owned crypto bindings", str(error)) from error
        emitted.write_text(generated, encoding="utf-8")
        exe = path.with_suffix(".exe")
        main = ROOT / "runtime/ouro_prog_main.c" if io else self.runtime_printer
        options = [] if self._host.config.get_bool("cache_enabled") else ["--no-cache"]
        if not optimize_generated:
            options.append("--no-optimize-generated")
        # The SHA-256 vectors must finish within the same runtime deadline as other recipes.
        if crypto:
            options.extend(("--opt-level", "O2"))
        result = self.command([sys.executable, ROOT / "scripts/ourosmith/surface/native_compile.py", emitted,
                               "--cc", self.cc, "--main", main, "--output", exe,
                               "--object-dir", self.native_work, "--report", path.with_suffix(".native-build.json"),
                               *options], path.parent, "native-compile", timeout=compile_timeout)
        self.require(result.ok, "native-compile", "exit 0", self.output(result))
        return self.command([exe, *arguments], path.parent, "native-run", env=env, stdin=stdin)

    def positive(self, expr: gen.Expr):
        directory = self.work / "cases" / self.case_id
        directory.mkdir(parents=True, exist_ok=True)
        source = gen.program(expr)
        path = directory / "main.ouro"
        path.write_text(source, encoding="utf-8", newline="\n")
        core = self.accepts(path)
        self.summary.positive_checks += 1
        self.count("features", "prelude")
        for feature in gen.features(expr):
            self.count("features", feature)
        lint = self.command([self.tool("ouro-lint"), path], directory, "lint-clean")
        self.require(lint.ok and not lint.stdout.strip() and not lint.stderr.strip(), "lint-clean", "no diagnostics", self.output(lint))
        # Printer bytes are an independent layout oracle for this subset.
        fmt = self.command([self.tool("ouro-fmt"), path], directory, "fmt-layout")
        self.require(fmt.ok and fmt.stdout == source, "fmt-layout", source, self.output(fmt))
        result = self.command([self.tool("ouro-fmt"), "--check", path], directory, "fmt-check-clean")
        self.require(result.ok, "fmt-check-clean", "exit 0", self.output(result))
        messy = directory / "messy.ouro"
        messy.write_bytes((source.rstrip() + "  \n\n\n").replace("\n", "\r\n").encode())
        result = self.command([self.tool("ouro-fmt"), "--check", messy], directory, "fmt-check-dirty")
        self.require(result.returncode == 1, "fmt-check-dirty", "exit 1", self.output(result))
        result = self.command([self.tool("ouro-fmt"), messy], directory, "fmt-roundtrip")
        self.require(result.ok and result.stdout == source, "fmt-roundtrip", source, self.output(result))
        messy.write_text(result.stdout, encoding="utf-8", newline="\n")
        again = self.command([self.tool("ouro-fmt"), messy], directory, "fmt-idempotent")
        self.require(again.ok and again.stdout == result.stdout, "fmt-idempotent", result.stdout, self.output(again))
        self.require(self.accepts(messy) == core, "fmt-core-equality", core, "core differs")
        commented = directory / "commented.ouro"
        commented.write_text("-- leading generated trivia\n\n" + source + "-- trailing generated trivia\n", encoding="utf-8", newline="\n")
        self.require(self.accepts(commented) == core, "comment-core-equality", core, "core differs")
        renamed = directory / "renamed.ouro"
        renamed.write_text(gen.program(gen.alpha_rename(expr)), encoding="utf-8", newline="\n")
        self.require(self.accepts(renamed) == core, "alpha-core-equality", core, "core differs")
        actual = self.native(path)
        expected = gen.nat_output(gen.evaluate(expr))
        self.require(actual.ok and actual.stdout == expected, "runtime-reference", expected, self.output(actual))

    def negative(self, mutation):
        self.case_id = f"surface-{self.seed}-{mutation.name}"
        self.input = {"source": mutation.source, "mutation": mutation.name, "diagnostics": mutation.diagnostics,
                      "tool": mutation.tool, "fuel": mutation.fuel, "dependencies": mutation.dependencies}
        directory = self.work / "cases" / self.case_id
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "bad.ouro"
        path.write_text(mutation.source, encoding="utf-8", newline="\n")
        units = []
        for name, source in mutation.dependencies:
            dep = directory / name
            dep.write_text(source, encoding="utf-8", newline="\n")
            units.append(dep)
        if units:
            units.append(path)
        if mutation.tool == "lint":
            result = self.command([self.tool("ouro-lint"), path], directory, "lint-negative")
        else:
            result, _ = self.check(path, units=units, fuel=mutation.fuel)
        self.summary.negative_checks += 1
        self.count("negative_kinds", mutation.name)
        output = result.stderr + result.stdout
        # Token boundaries keep code=1 from accidentally matching code=11.
        found = any(re.search(re.escape(code) + r"(?![0-9A-Za-z_-])", output) for code in mutation.diagnostics)
        if result.returncode == 0:
            raise StepFailure(mutation.name, list(mutation.diagnostics), self.output(result), "wrong-accept")
        self.require(found, mutation.name, list(mutation.diagnostics), self.output(result))
        if mutation.tool == "check":
            self.require(not path.with_suffix(".checked").exists(), "negative-no-artifact", "no accepted artifact", "artifact emitted")

    def replay_input(self, value):
        from ourosmith.surface.corpus import validate_input
        from ourosmith.surface.forms import run_forms
        from ourosmith.surface.tools import run_tools

        validate_input(value)
        self.summary.cases += 1
        self.input = value
        try:
            if "ast" in value:
                self.positive(gen.Expr.from_json(value["ast"]))
            elif "mutation" in value:
                original = next((m for m in mutations(self.seed) if m.name == value["mutation"]), None)
                self.negative(Mutation(value["mutation"], value["source"], tuple(value["diagnostics"]),
                                       value.get("tool", original.tool if original else "check"),
                                       value.get("fuel", original.fuel if original else 999999),
                                       tuple(tuple(dep) for dep in value.get("dependencies", ()))))
            elif value["recipe"].startswith("form-"):
                run_forms(self, only=value["recipe"][5:], saved=value)
            else:
                run_tools(self, only=value["recipe"], saved=value)
        except StepFailure as failure:
            self.record(failure)

    def run_seed(self, index, seed):
        from ourosmith.surface.inventory import seed_mutations

        self.seed, self.case_id = seed, f"surface-{seed}"
        expr = gen.generate(seed, self.depth)
        self.input = {"ast": expr.json(), "source": gen.program(expr), "expected": gen.evaluate(expr)}
        self.summary.cases += 1
        try:
            self.positive(expr)
        except StepFailure as failure:
            self.record(failure, expr)
        else:
            self.count("seed_cases", f"{index}/surface-{seed}")
        for mutation in seed_mutations(self.report.profile, index, seed):
            try:
                self.negative(mutation)
            except StepFailure as failure:
                self.record(failure)
            else:
                self.count("seed_cases", f"{index}/surface-{seed}-{mutation.name}")

    def seed_report(self, item, allocation=None):
        index, seed = item
        report = Report(profile=self.report.profile, generator_hash=self.report.generator_hash,
                        seeds=[seed], command=self.report.command)
        worker = SurfaceRunner(report, self.work / "seeds" / f"{index}-{seed}", [seed], depth=self.depth,
                               timeout=self.timeout, memory_mb=self.memory_mb, shrink_budget=self.shrink_budget,
                               overrides=self.overrides, native_work=self.native_work, bound_tools_only=self.bound_tools_only,
                               allocation=allocation, host_setup=self._host)
        worker.run_seed(index, seed)
        return report

    def recipe_report(self, item, allocation=None, *, import_parser=None):
        from ourosmith.surface.tools import run_tools

        index, name = item
        report = Report(profile=self.report.profile, generator_hash=self.report.generator_hash,
                        seeds=[self.seed], command=self.report.command)
        worker = SurfaceRunner(report, self.work / "recipes" / str(index), [self.seed], depth=self.depth,
                               timeout=self.timeout, memory_mb=self.memory_mb, shrink_budget=self.shrink_budget,
                               overrides=self.overrides, native_work=self.native_work, bound_tools_only=self.bound_tools_only,
                               allocation=allocation, import_parser=import_parser, host_setup=self._host)
        worker.seed = self.seed
        started = time.perf_counter()
        run_tools(worker, only=name)
        report.timing["surface.recipe." + name + "_s"] = time.perf_counter() - started
        return report

    def merge_seed(self, report):
        layer = report.layer("surface")
        for key in ("cases", "positive_checks", "negative_checks", "property_checks"):
            setattr(self.summary, key, getattr(self.summary, key) + getattr(layer, key))
        for group, counts in layer.coverage.items():
            for name, count in counts.items():
                self.coverage[group][name] = self.coverage[group].get(name, 0) + count
        for reason, count in layer.abstentions.items():
            self.summary.abstain(reason, count)
        self.summary.notes.extend(layer.notes)
        for finding in report.findings:
            self.report.add(finding)
        self.report.gaps.extend(report.gaps)
        self.report.skips.extend(report.skips)
        for name, value in report.sections.items():
            if name in self.report.sections and self.report.sections[name] != value:
                raise ValueError(f"conflicting surface report section: {name}")
            self.report.sections[name] = value
        self.report.timing.update(report.timing)

    def worker_jobs(self):
        jobs = job_count()
        return min(jobs, self.allocation.jobs) if self.allocation else jobs

    def _parallel_reports(self, phase, items, run, *, large_recipes=()):
        tasks = []
        for index, (_, value) in enumerate(items):
            large = value in large_recipes
            tasks.append(Task(str(index), max_jobs=1, memory_mib=self.memory_mb,
                              base_memory_mib=self.memory_mb if large else 0,
                              resource_group="large-compile" if large else None))

        def execute(task, allocation):
            # The extra reservation covers compiler descendants. Child limits stay at one command budget.
            return run(items[int(task.name)], Allocation(allocation.jobs, self.memory_mb))

        results, stats = run_tasks(tasks, jobs=self.worker_jobs(), memory_mib=self.memory_budget_mib, run=execute)
        self.report.timing.update({f"surface.{phase}.scheduler.{name}": value
                                   for name, value in stats.items() if value is not None})
        return {item: results[task.name] for item, task in zip(items, tasks, strict=True)}

    def run_recipes(self):
        from ourosmith.surface.tools import PROPERTIES
        from selfhost_module_cache import cached_import_parser

        serial = {"user_test_runner", "compiler_parity", "selftest_missing_golden", "import_modules", "module_cache"}
        items = [(index, test.__name__) for index, test in enumerate(PROPERTIES)]
        overlap = overlap_enabled(self.worker_jobs(), self.memory_budget_mib, self.memory_mb)
        if not overlap:
            serial.update(LARGE_RECIPES)
        independent = [item for item in items if item[1] not in serial]
        independent.sort(key=lambda item: item[1] not in LARGE_RECIPES)
        run_recipe = partial(self.recipe_report, import_parser=cached_import_parser())
        schedule = partial(self._parallel_reports, "recipes", independent, large_recipes=LARGE_RECIPES)
        reports = measure_recipe_pool(schedule, run_recipe, self.report.timing) if overlap else schedule(run_recipe)
        self.report.timing["surface.recipes.scheduler.overlap_enabled"] = int(overlap)
        for item in items:
            report = run_recipe(item, self.allocation) if item[1] in serial else reports[item]
            self.merge_seed(report)

    def run(self):
        started = time.perf_counter()
        if self.seeds:
            self.run_seed(0, self.seeds[0])
            from ourosmith.surface.forms import run_forms

            run_forms(self)
            self.run_recipes()
        reports = self._parallel_reports("seeds", list(enumerate(self.seeds[1:], 1)), self.seed_report)
        for report in reports.values():
            self.merge_seed(report)
        from ourosmith.surface.corpus import load

        for record in load():
            self.seed, self.case_id = record["seed"], "regression-" + record["name"]
            self.replay_input(record["input"])
        self.report.timing["surface.total_s"] = time.perf_counter() - started
