"""Generated host/direct/stage and eval contracts."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile

from local_scheduler import Task, run_tasks
from ourosmith import ROOT
from ourosmith.host import environment, job_count, shell
from ourosmith.limits import run_limited
from ourosmith.native import save_result
from ourosmith.surface.gen import PRELUDE, evaluate, generate, nat_output, program
from ourosmith.surface.forms import programs as form_programs
from ourosmith.surface.mutate import mutations
from ourosmith.surface.run import StepFailure, checked_program_snapshot
from repo_support import sha256_file


def programs(seed):
    expr = generate(seed, 3)
    yield {"name": "expression", "source": program(expr), "expected": evaluate(expr), "dependencies": []}
    text = "x" * (seed % 5) + "a\nb"
    yield {"name": "string-primitive", "source": PRELUDE + f"def result : Nat := prim_string_length {json.dumps(text)};\n",
           "expected": len(text.encode("utf-8")), "dependencies": []}
    n, m = seed % 7, (seed // 7) % 5
    yield {"name": "imports", "source": f'import "leaf.ouro" as L;\ndef result : L.Nat := L.add L.value {m};\n',
           "expected": n + m, "dependencies": [["leaf.ouro", PRELUDE + f"def value : Nat := {n};\n"]]}
    for name, imports, declarations in (
        ("imports-open-decl", 'import "leaf.ouro" as L;\nopen L;\n', f"def result : Nat := add value {m};\n"),
        ("imports-open-local", 'import "leaf.ouro" as L;\n', f"def result : Nat := open L in add value {m};\n"),
        ("imports-plain-alias", 'import "leaf.ouro" as L;\nimport "leaf.ouro";\n', f"def result : Nat := L.add value {m};\n"),
        ("imports-selective", 'import "leaf.ouro" as L exposing (Nat, Z, S, add, value as chosen);\n',
         f"def result : L.Nat := L.add chosen {m};\n"),
        ("imports-record", 'import "leaf.ouro" as L;\n', f"record Point : Type where x : L.Nat; y : L.Nat; end;\ndef point : Point := {{x := L.value, y := {m}}};\ndef result : L.Nat := L.add (point.x) (point.y);\n"),
    ):
        yield {"name": name, "source": imports + declarations, "expected": n + m,
               "dependencies": [["leaf.ouro", PRELUDE + f"def value : Nat := {n};\n"]]}
    yield {"name": "imports-selective-transitive",
           "source": f'import "middle.ouro";\ndef result : Number := plus chosen {m};\n',
           "expected": n + m, "type_name": "Number", "successor": "S",
           "dependencies": [["leaf.ouro", PRELUDE + f"def value : Nat := {n};\n"],
                            ["middle.ouro", 'import "leaf.ouro" exposing (Nat as Number, S, add as plus, value as chosen);\n']]}
    yield {"name": "imports-private",
           "source": 'import "leaf.ouro" as L;\ndef result : L.Nat := L.value;\n',
           "expected": n,
           "dependencies": [["leaf.ouro", PRELUDE + f"private def helper : Nat := {n};\ndef value : Nat := helper;\n"]]}
    for name, source, expected, units in form_programs(seed):
        if name in {"record", "list", "list-spread", "do-case-binding", "do-pure-let", "handler"}:
            yield {"name": name, "source": source, "expected": expected, "dependencies": [], "units_needed": units}
    for mutation in mutations(seed):
        if mutation.name in {"pipe-missing-rhs", "list-context", "import-unknown"}:
            yield {"name": mutation.name, "source": mutation.source, "diagnostics": list(mutation.diagnostics),
                   "dependencies": list(mutation.dependencies)}


def inputs(seed):
    for case in programs(seed):
        if "expected" in case:
            case.setdefault("type_name", "L.Nat" if case["name"].startswith("imports") else "Nat")
            case.setdefault("successor", "L.S" if case["name"].startswith("imports") else "S")
        yield case


class StageBinaryMismatch(ValueError):
    """The recorded stage binary is missing or differs from its proof."""


def stage_proof_exists(root):
    try:
        (root / "_build/stage_loop/result.json").lstat()
    except FileNotFoundError:
        return False
    return True


def verified_stage(require=None, *, root=None, snapshot=None):
    """Return the source path and digest for reports. Execute the snapshot when supplied."""
    def check(condition, expected, actual, error=ValueError):
        if require is not None:
            require(condition, "stage-fixpoint-proof", expected, actual)
        if not condition:
            raise error(f"stage-fixpoint-proof: expected {expected}, got {actual}")

    directory = (ROOT if root is None else root) / "_build/stage_loop"
    proof = directory / "result.json"
    record = json.loads(proof.read_text(encoding="utf-8"))
    number = record.get("stages") if isinstance(record, dict) else None
    check(type(number) is int and 2 <= number <= 32 and record.get("gate") == "stage_loop"
          and all(record.get(key) is True for key in ("pass", "fixpoint", "frontend_eq", "backend_eq"))
          and isinstance(record.get("artifacts"), dict), "valid recorded FE+BE fixpoint", str(proof))
    path = directory / f"ouro1_stage{number}"
    digest = record["artifacts"].get("binary_sha256")
    valid = path.is_file() and path.resolve().is_relative_to(directory)
    if valid:
        image = shutil.copy(path, snapshot) if snapshot is not None else path
        valid = sha256_file(image) == digest
    check(valid, "binary matches recorded FE+BE fixpoint", str(path), StageBinaryMismatch)
    return path, digest


def stage(run, snapshot=None):
    try:
        if not stage_proof_exists(ROOT):
            run.report.sections["stage_parity"] = {"status": "unavailable", "reason": "no recorded stage fixpoint"}
            run.require(run.report.profile != "nightly", "stage-fixpoint-required", "recorded nightly fixpoint", "unavailable")
            return None
        path, digest = verified_stage(run.require, snapshot=snapshot)
    except (ValueError, OSError) as exc:
        raise StepFailure("stage-fixpoint-proof", "readable stage result and binary", str(exc)) from exc
    run.report.sections["stage_parity"] = {"status": "exercised", "binary": path.relative_to(ROOT).as_posix(),
                                          "sha256": digest}
    return path if snapshot is None else snapshot


def _eval_environment(run, shell_path, *, jobs=None):
    # A prepared collector can live outside the configured C build directory.
    bindings = {key: run.env[key] for key in ("OURO1_COMPILER", "OURO_C_BUILD_DIR") if key in run.env}
    return {**environment(jobs=jobs, build=True, shell_path=shell_path), **bindings}


def eval_pair(run, directory, wrapper, path, first):
    modes = {"print": ("--print", "result"), "expr": ("--eval", first["successor"] + " result")}
    tasks = [Task(name, max_jobs=1, memory_mib=run.memory_mb) for name in modes]
    env = _eval_environment(run, wrapper[0], jobs=1)

    def execute(task, allocation):
        argv = [*(part.as_posix() for part in wrapper), "eval", path.as_posix(), *modes[task.name],
                "--type", first["type_name"], "--fuel", "999999"]
        return run_limited(argv, cwd=directory, env={**env, **allocation.environment()},
                           timeout_s=60, memory_mb=allocation.memory_mib)

    jobs = run.allocation.jobs if run.allocation is not None else job_count()
    results, stats = run_tasks(tasks, jobs=jobs, memory_mib=run.memory_budget_mib, run=execute)
    run.report.timing.update({f"surface.eval-pair.scheduler.{name}": value for name, value in stats.items() if value is not None})
    ordered = [results[name] for name in modes]
    for name, result in zip(modes, ordered, strict=True):
        save_result(directory / f"parallel-{name}", result)
    actual = {name: run.output(results[name]) for name in modes}
    for result in ordered:
        if result.classify() not in {"ok", "nonzero"}:
            raise StepFailure("eval-parallel", "normal process termination", actual, result.classify())
    expected = {"print": nat_output(first["expected"]), "expr": nat_output(first["expected"] + 1)}
    run.require(all(results[name].ok and results[name].stdout == expected[name] for name in modes),
                "eval-parallel", expected, actual)


def run_checks(run, directory, saved=None):
    cases = saved["cases"] if saved is not None else list(inputs(run.seed))
    run.input = {"recipe": "compiler_parity", "cases": cases}
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory) as work:
        _check_cases(run, directory, cases, stage(run, Path(work) / "ouro1"))


def _check_cases(run, directory, cases, staged):
    sh = shell()
    wrapper = [sh, run.overrides.get("ouro-wrapper", ROOT / "scripts/ouro1.sh")]
    for case in cases:
        work = directory / case["name"]
        work.mkdir(parents=True, exist_ok=True)
        path = work / "main.ouro"
        path.write_text(case["source"], encoding="utf-8", newline="\n")
        units = []
        for name, source in case["dependencies"]:
            dep = work / name
            dep.write_text(source, encoding="utf-8", newline="\n")
            units.append(dep)
        if units or case.get("units_needed", False):
            units.append(path)
        if "diagnostics" in case:
            for compiler, direct in ((wrapper, False), ([run.compiler], True), *([([staged], True)] if staged is not None else [])):
                args = [*compiler, "check", path, "999999"]
                if direct:
                    for unit in units:
                        args += ["--unit", unit]
                result = run.command(args, work, "parity-reject")
                run.require(result.returncode == 1 and any(code in result.stdout + result.stderr for code in case["diagnostics"]),
                            "parity-reject", case["diagnostics"], run.output(result))
            continue
        core = run.accepts(path, units=units)
        artifact = work / "host.checked"
        artifact.unlink(missing_ok=True)
        host = run.command([*wrapper, "check", path, "999999", "--emit-checked-program", artifact], work, "parity-host")
        run.require(host.ok and "CHECK_OK" in host.stdout and artifact.is_file(), "parity-host-accept", "CHECK_OK and artifact", run.output(host))
        host_core = checked_program_snapshot(artifact)
        run.require(host_core == core, "parity-host-core", core, host_core)
        if staged is not None:
            artifact = work / "stage.checked"
            artifact.unlink(missing_ok=True)
            args = [staged, "check", path, "999999", "--emit-checked-program", artifact]
            for unit in units:
                args += ["--unit", unit]
            result = run.command(args, work, "parity-stage")
            run.require(result.ok and "CHECK_OK" in result.stdout and artifact.is_file(), "parity-stage-accept", "CHECK_OK and artifact", run.output(result))
            stage_core = checked_program_snapshot(artifact)
            run.require(stage_core == core, "parity-stage-core", core, stage_core)
        expected = nat_output(case["expected"])
        native = run.native(path, units=units)
        run.require(native.ok and native.stdout == expected, "parity-native-reference", expected, run.output(native))
        for mode, expression, value in (("--print", "result", case["expected"]),
                                         ("--eval", case["successor"] + " result", case["expected"] + 1)):
            result = run.command([*wrapper, "eval", path, mode, expression, "--type", case["type_name"], "--fuel", "999999"],
                                 work, "eval-reference", env=_eval_environment(run, sh), timeout=60)
            run.require(result.ok and result.stdout == nat_output(value), "eval-reference", nat_output(value), run.output(result))
        run.count("features", "parity:" + case["name"])
    first = next(case for case in cases if "expected" in case)
    path = directory / first["name"] / "main.ouro"
    switch = directory / "switch.ouro"
    switch.write_text("inductive Switch : Type := | Off : Switch | On : Switch -> Switch;\n"
                      "def off : Switch := Off;\n", encoding="utf-8")
    for mode, term, expected in (("--print", "off", "{t:0,a:[]}\n"),
                                 ("--eval", "On off", "{t:1,a:[{t:0,a:[]}]}\n")):
        result = run.command([*wrapper, "eval", switch, "--type", "Switch", mode, term], directory,
                             "eval-constructor", env=_eval_environment(run, sh), timeout=60)
        run.require(result.ok and result.stdout == expected, "eval-constructor", expected, run.output(result))
    switch.write_text("inductive Nat : Type := | Off : Nat | On : Nat;\n", encoding="utf-8")
    result = run.command([*wrapper, "eval", switch, "--eval", "Off"], directory, "eval-homonym",
                         env=_eval_environment(run, sh), timeout=60)
    run.require(result.ok and result.stdout == "{t:0,a:[]}\n", "eval-homonym", "{t:0,a:[]}", run.output(result))
    failures = [([path], 2, "EVAL_FAIL: require exactly one of --eval / --print"),
                ([path, "--print", "result", "--eval", "result"], 2, "EVAL_FAIL: require exactly one of --eval / --print"),
                ([directory / "missing.ouro", "--print", "result"], 2, "EVAL_FAIL: missing"),
                # The emit-C frontend reports its generic elaboration code;
                # detailed check-mode diagnostics use the separate 41+ range.
                ([path, "--eval", "missing_symbol", "--fuel", "999999"], 1, "CErr code=2")]
    for args, code, diagnostic in failures:
        result = run.command([*wrapper, "eval", *args], directory, "eval-negative",
                             env=_eval_environment(run, sh), timeout=60)
        run.require(result.returncode == code and diagnostic in result.stderr and not result.stdout,
                    "eval-negative", {"exit_code": code, "diagnostic": diagnostic}, run.output(result))

    search_cases = run.overrides.get("source-root", ROOT) / "tests/string_search_cases.ouro"
    result = run.command([*wrapper, "eval", search_cases, "--eval", "if string_search_runtime_cases then 1 else 0",
                          "--type", "Nat", "--fuel", "999999"], directory, "eval-byte-search",
                         env=_eval_environment(run, sh), timeout=60)
    run.require(result.ok and result.stdout == nat_output(1), "eval-byte-search", nat_output(1), run.output(result))

    eval_pair(run, directory, wrapper, path, first)
