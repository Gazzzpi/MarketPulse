"""Локальный замер синтетических отчётов без сети и ключей."""
import asyncio
import platform
from math import ceil
from statistics import median
from time import perf_counter

from analytics import analyze
from providers import recommend
from settings import ROOT
from tables import parse
from views import render

RUNS = 50


async def benchmark():
    print(platform.system(), platform.python_version())
    for extension in ("csv", "xlsx"):
        data = (ROOT / f"example.{extension}").read_bytes()
        times = []
        for iteration in range(RUNS + 1):
            start = perf_counter()
            report = analyze(parse(data, extension))
            await recommend(report, env={"AI_PROVIDER": "demo"})
            report["id"] = "benchmark"
            render(report)
            if iteration:
                times.append(1000 * (perf_counter() - start))
        p95 = sorted(times)[ceil(0.95 * RUNS) - 1]
        print(f"{extension.upper()}  n={RUNS}  median={median(times):.2f} ms  p95={p95:.2f} ms")


if __name__ == "__main__":
    asyncio.run(benchmark())
