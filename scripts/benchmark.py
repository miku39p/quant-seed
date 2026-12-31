"""Benchmark research, simulation and queue polling without using the working state."""

import argparse
import hashlib
from contextlib import chdir
from datetime import date
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace

from ashare_quant import backtest, signals
from ashare_quant.config import DEFAULT_BENCHMARK, TRADING_DEFAULTS, parse_config
from ashare_quant.research import evaluate_correlation, evaluate_factor
from ashare_quant.web import jobs


def measure(name, run, repeats):
    elapsed = []
    digests = set()
    for _ in range(repeats):
        start = perf_counter()
        result = run()
        elapsed.append((perf_counter() - start) * 1000)
        # Fingerprint outside the timed section. Compare using the same Python and dependencies.
        digests.add(hashlib.sha256(repr(result).encode()).hexdigest()[:16])
    if len(digests) != 1:
        raise RuntimeError(f"{name} 的重复运行结果不同")
    digest = digests.pop()
    print(f"{name:16s} {median(elapsed):9.2f} ms  {digest}", flush=True)
    return digest


def benchmark(data, start, end, repeats, config=None):
    snapshot = data.resolve()
    cases = parse_config(config.read_text())[1] if config else None
    with TemporaryDirectory() as temp, chdir(temp):
        _run(snapshot, start, end, repeats, cases)


def _run(data, start, end, repeats, cases):
    window = dict(start=start, end=end)
    args = SimpleNamespace(data=data, **window, benchmark=DEFAULT_BENCHMARK, cash=1_000_000, **TRADING_DEFAULTS)
    case, _ = signals.build_case(strategy="momentum", params={"lookback": 20}, topk=10)
    backtest.prepare_period(args)  # Warm up Qlib and its imports.

    def simulate(case, period):
        inputs, daily, _, strategy, contributions, coverage = backtest.simulate(args, case, period)
        return (inputs, daily.to_csv(), strategy.orders, strategy.actions, contributions, coverage.to_csv())

    items = ["momentum", "reversal", "double_ma"]
    measure("factor", lambda: evaluate_factor(data, key="momentum", **window), repeats)
    measure("correlation", lambda: evaluate_correlation(data, items=items, **window), repeats)
    measure("simulation", lambda: simulate(case, backtest.prepare_period(args)), repeats)

    if cases:
        def compare(shared):
            period = backtest.prepare_period(args)
            if shared:
                period = period.with_cache()
            return [simulate(item, period) for item in cases.values()]

        independent = measure("independent", lambda: compare(False), repeats)
        shared = measure("shared", lambda: compare(True), repeats)
        if independent != shared:
            raise RuntimeError("复用行情前后的回测结果不同")

    jobs.initialize()
    with jobs.database() as db:
        active = {1: "queued", 5: "running", 10: "queued", 20: "queued"}
        db.executemany("INSERT INTO jobs(id,status,payload) VALUES (?,?,?)",
                       ((str(i), active.get(i, "success"), "x" * 1024) for i in range(50_000)))
    measure("jobs.recent", jobs.recent, 21)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--config", type=Path, help="额外对比多方案独立加载和复用行情的耗时")
    options = parser.parse_args()
    if options.repeats < 1:
        parser.error("--repeats 必须为正整数")
    benchmark(options.data, options.start, options.end, options.repeats, options.config)
