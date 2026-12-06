"""Resource policy and Linux process-tree measurements for large surface recipes."""
from __future__ import annotations

import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, wait

from local_scheduler import available_memory_mib
from memory_watch import tree_rss_kb

LARGE_RECIPES = frozenset({"parser_contract", "analyzer_lines"})


def overlap_enabled(jobs: int, budget: int | None, command_mib: int) -> bool:
    mode = os.environ.get("OURO_SMITH_RECIPE_OVERLAP", "0")
    if mode not in {"0", "1"}:
        raise ValueError("OURO_SMITH_RECIPE_OVERLAP must be 0 or 1")
    required_mib = 3 * command_mib
    if mode == "0" or jobs < 2 or budget is None or budget < required_mib:
        return False
    available_mib = available_memory_mib(minimum_mib=command_mib)
    return available_mib is not None and available_mib >= required_mib


def measure_recipe_pool(schedule, run_recipe, timing):
    def timed(item, allocation):
        started = time.perf_counter()
        report = run_recipe(item, allocation)
        return report, started, time.perf_counter()

    rss_samples = []
    if sys.platform == "linux":
        pid = os.getpid()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(schedule, timed)
            while not future.done():
                scan_started = time.perf_counter()
                try:
                    rss_kib = tree_rss_kb(pid)
                except OSError:
                    rss_kib = None
                rss_samples.append((scan_started, time.perf_counter(), rss_kib))
                wait((future,), timeout=0.1)
            results = future.result()
    else:
        results = schedule(timed)

    ordinary_intervals = [
        (started, finished) for (_, name), (_, started, finished) in results.items()
        if name not in LARGE_RECIPES
    ]
    for (_, name), (_, started, finished) in results.items():
        if name not in LARGE_RECIPES:
            continue
        overlaps = [
            (max(started, ordinary_start), min(finished, ordinary_end))
            for ordinary_start, ordinary_end in ordinary_intervals
            if started < ordinary_end and ordinary_start < finished
        ]
        # The same two recipes must be active throughout the process-tree scan.
        paired_rss = [
            rss_kib for scan_started, scan_finished, rss_kib in rss_samples
            if any(start <= scan_started and scan_finished <= end for start, end in overlaps)
        ]
        measured_rss = [rss_kib for rss_kib in paired_rss if rss_kib is not None and rss_kib > 0]
        prefix = f"surface.recipe.{name}."
        timing[prefix + "overlapping_recipes"] = len(overlaps)
        timing[prefix + "paired_rss_samples"] = len(measured_rss)
        timing[prefix + "paired_rss_unavailable_samples"] = len(paired_rss) - len(measured_rss)
        if measured_rss:
            timing[prefix + "paired_peak_tree_rss_mib"] = max(measured_rss) / 1024
    return {item: report for item, (report, _, _) in results.items()}
