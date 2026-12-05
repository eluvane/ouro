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
    required = 3 * command_mib
    if mode == "0" or jobs < 2 or budget is None or budget < required:
        return False
    current = available_memory_mib(minimum_mib=command_mib)
    return current is not None and current >= required


def measure_recipe_pool(schedule, run_recipe, timing):
    def timed(item, allocation):
        started = time.perf_counter()
        report = run_recipe(item, allocation)
        return report, started, time.perf_counter()

    samples = []
    if sys.platform == "linux":
        pid = os.getpid()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(schedule, timed)
            while not future.done():
                before = time.perf_counter()
                try:
                    rss_kib = tree_rss_kb(pid)
                except OSError:
                    rss_kib = None
                samples.append((before, time.perf_counter(), rss_kib))
                wait((future,), timeout=0.1)
            results = future.result()
    else:
        results = schedule(timed)

    ordinary = [(start, end) for (_, name), (_, start, end) in results.items() if name not in LARGE_RECIPES]
    for (_, name), (_, start, end) in results.items():
        if name not in LARGE_RECIPES:
            continue
        peers = [(max(start, left), min(end, right)) for left, right in ordinary if start < right and left < end]
        # The same two recipes must be active throughout the process-tree scan.
        paired = [rss for before, after, rss in samples
                  if any(left <= before and after <= right for left, right in peers)]
        known = [rss for rss in paired if rss is not None and rss > 0]
        prefix = f"surface.recipe.{name}."
        timing[prefix + "overlapping_recipes"] = len(peers)
        timing[prefix + "paired_rss_samples"] = len(known)
        timing[prefix + "paired_rss_unavailable_samples"] = len(paired) - len(known)
        if known:
            timing[prefix + "paired_peak_tree_rss_mib"] = max(known) / 1024
    return {item: report for item, (report, _, _) in results.items()}
