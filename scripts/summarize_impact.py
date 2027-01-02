"""Summarize the JSON lines produced by benchmark_impact.py as Markdown."""
import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import sys


ENVIRONMENT = {"python", "os", "sqlglot", "psutil", "git"}
OPERATIONS = {"register", "fresh", "unchanged", "one_edit", "search", "git"}


def unique_fields(pairs):
    # A repeated operation key would silently discard earlier samples.
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def measurements(row):
    if not isinstance(row, dict):
        raise ValueError("expected a JSON object")
    if row.keys() == ENVIRONMENT and all(isinstance(v, str) and v for v in row.values()):
        return

    count = row.get("queries")
    if type(count) is not int or count <= 0:
        raise ValueError("queries must be a positive integer")
    samples = row.get("samples_seconds_mib")
    unexpected = row.keys() - {"queries", "samples_seconds_mib", "analysis"}
    if unexpected or not isinstance(samples, dict) or not samples:
        raise ValueError("expected samples_seconds_mib as the only measurement block")
    if not isinstance(row.get("analysis", {}), dict):
        raise ValueError("expected an analysis object")

    for operation, values in samples.items():
        if operation not in OPERATIONS or not isinstance(values, list) or not values:
            raise ValueError("expected a known operation with at least one sample")
        for pair in values:
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError(f"{operation} requires [seconds, peak MiB] pairs")
            if not all(type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in pair):
                raise ValueError(f"{operation} requires finite, non-negative numbers")
            yield (count, operation), pair


def summarize(lines):
    groups = defaultdict(list)
    for number, line in enumerate(lines, 1):
        try:
            row = json.loads(line, object_pairs_hook=unique_fields)
            for key, pair in measurements(row):
                groups[key].append(pair)
        except (ValueError, OverflowError) as exc:
            raise ValueError(f"line {number}: {exc}") from exc
    if not groups:
        raise ValueError("no samples found")

    table = [
        "| Queries | Operation | Samples | Median (s) | Range (s) | Peak MiB |",
        "|---:|---|---:|---:|---|---:|",
    ]
    for (count, operation), pairs in sorted(groups.items()):
        seconds, peaks = zip(*pairs)
        times = sorted(seconds)
        middle = len(times) // 2
        median_seconds = times[middle]
        if len(times) % 2 == 0:
            # Halve before adding so two large finite durations cannot overflow.
            median_seconds = times[middle - 1] / 2 + times[middle] / 2
        # The harness rounds to milliseconds. An even sample count can add half a millisecond.
        table.append(
            f"| {count} | {operation} | {len(pairs)} | {median_seconds:.4f} | "
            f"{times[0]:.3f} to {times[-1]:.3f} | {max(peaks):.1f} |"
        )
    return "\n".join(table)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="?", type=Path, help="benchmark JSONL file (default: stdin)")
    args = parser.parse_args()
    try:
        if args.input is None:
            print(summarize(sys.stdin))
        else:
            with args.input.open(encoding="utf-8") as source:
                print(summarize(source))
    except (ValueError, OSError) as error:
        parser.error(str(error))
