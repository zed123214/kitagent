"""Summarize paired JSONL files; retain failures in every denominator."""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median


def summarize(paths):
    groups = defaultdict(list)
    pairs = defaultdict(set)
    for path in paths:
        for line in path.read_text().splitlines():
            row = json.loads(line)
            key = row["model"], row["task"], row["repeat"], row["fault"]
            if row["arm"] in pairs[key]:
                raise ValueError(f"duplicate trial {key} {row['arm']}")
            pairs[key].add(row["arm"])
            groups[row["fault"], row["arm"]].append(row)
    if not pairs or any(arms != {"loop", "graph"} for arms in pairs.values()):
        raise ValueError("no trials or incomplete pairs")
    print(
        "| fault | engine | run+hidden | hidden | injected | writes | "
        "input | uncached* | output | median s | status |"
    )
    print("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    for (fault, arm), rows in sorted(groups.items()):
        n = len(rows)
        usage = [u for row in rows for u in row["usage"]]
        uncached = sum(u["input_tokens"] for u in usage)
        total = uncached + sum(
            u["cache_read_input_tokens"] + u["cache_creation_input_tokens"] for u in usage
        )
        output = sum(u["output_tokens"] for u in usage)
        counts = " ".join(f"{s}={k}" for s, k in Counter(r["status"] for r in rows).items())
        passed = sum(r["passed"] for r in rows)
        hidden = sum(r["hidden_pass"] for r in rows)
        writes = sum(r["writes"] for r in rows)
        injected = sum(r["injected"] for r in rows)
        seconds = median(r["seconds"] for r in rows)
        print(
            f"| {fault} | {arm} | {passed}/{n} | {hidden}/{n} | {injected}/{n} | {writes} | "
            f"{total / n:.1f} | {uncached / n:.1f} | {output / n:.1f} | {seconds:.2f} | {counts} |"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("files", nargs="+", type=Path)
    summarize(parser.parse_args().files)
