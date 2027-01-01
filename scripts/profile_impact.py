"""Child process for benchmark_impact.py --profile. No task payloads in the profile."""
import json
import sys
import threading
from collections import Counter
from pathlib import Path
from time import perf_counter
from unittest.mock import patch


def profile():
    from diamond_mcp import cli
    from diamond_mcp.catalog import Catalog
    from diamond_mcp.pipeline import Pipeline

    tasks = Counter()
    seconds = Counter()
    stage = kind = None
    start = perf_counter()
    misses = 0

    def switch(next_stage):
        nonlocal start, stage
        now = perf_counter()
        if stage is not None:
            seconds[stage] += now - start
        start, stage = now, next_stage

    claim, heartbeat = Catalog.claim, Catalog.heartbeat
    parse, reconcile = Pipeline.isolated_parse, Pipeline.reconcile

    def timed_claim(*args, **kwargs):
        nonlocal kind
        switch("claim")
        task = claim(*args, **kwargs)
        kind = task["kind"] if task else None
        if kind:
            tasks[kind] += 1
        switch("lookup" if kind == "extract" else kind)
        return task

    def timed_parse(*args, **kwargs):
        nonlocal misses
        misses += 1
        switch("parse")
        result = parse(*args, **kwargs)
        switch("lookup")
        return result

    def timed_heartbeat(*args, **kwargs):
        # In the synchronous, non-neural CLI, extract renews the lease after
        # obtaining the result and before writing it. Ignore the lease thread.
        if stage == "lookup" and threading.current_thread() is threading.main_thread():
            switch("write")
        return heartbeat(*args, **kwargs)

    def timed_reconcile(*args, **kwargs):
        switch("publish" if kind == "finalize" else "reconcile")
        result = reconcile(*args, **kwargs)
        switch(None)
        return result

    with (patch.object(Catalog, "claim", timed_claim),
          patch.object(Catalog, "heartbeat", timed_heartbeat),
          patch.object(Pipeline, "isolated_parse", timed_parse),
          patch.object(Pipeline, "reconcile", timed_reconcile)):
        cli.main()

    return {"tasks": tasks, "cache_hits": tasks["extract"] - misses,
            "seconds": {key: round(value, 6) for key, value in seconds.items()}}


if __name__ == "__main__":
    destination = Path(sys.argv.pop(1))
    with destination.open("x", encoding="utf8") as output:
        json.dump(profile(), output)
