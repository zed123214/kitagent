"""Summarize paired JSONL files; retain failures in every denominator."""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median


def summarize(paths, recovery_only=False):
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
    loop_arm = "loop_restart" if any("loop_restart" in arms for arms in pairs.values()) else "loop"
    if not pairs or any(arms != {loop_arm, "graph"} for arms in pairs.values()):
        raise ValueError("no trials or incomplete pairs")
    if recovery_only:
        print(
            "| fault | engine | task+hidden | extra edits | identical edits | "
            "mean input | mean output | mean recovery s | median recovery s |"
        )
        print("|---|---|---:|---:|---:|---:|---:|---:|---:|")
        for (fault, arm), rows in sorted(groups.items()):
            n = len(rows)
            if not all(r["injected"] and r.get("recovery") for r in rows):
                raise ValueError("recovery report requires measured crash trials")
            phases = [r["recovery"] for r in rows]
            calls = [u for r in rows for u in r["usage"][r["recovery"]["usage_offset"] :]]
            inputs = sum(
                u["input_tokens"] + u["cache_read_input_tokens"] + u["cache_creation_input_tokens"]
                for u in calls
            )
            outputs = sum(u["output_tokens"] for u in calls)
            times = [p["seconds"] for p in phases]
            edits = sum(p["writes"] for p in phases)
            identical = sum(p["duplicate_writes"] for p in phases)
            mean_seconds = sum(times) / n
            print(
                f"| {fault} | {arm} | {sum(r['passed'] for r in rows)}/{n} | "
                f"{edits} | {identical} | {inputs / n:.1f} | {outputs / n:.1f} | "
                f"{mean_seconds:.3f} | {median(times):.3f} |"
            )
        return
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
    parser.add_argument("--recovery", action="store_true", help="Only measure work after a crash")
    args = parser.parse_args()
    summarize(args.files, args.recovery)
