"""Reproducible local CLI benchmark. Requires psutil and Git, no model or database."""
import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import psutil
import sqlglot


def benchmark_env():
    # Without a configured database URL the CLI uses SQLite under --state.
    # Drop both namespaces before register can initialize any external store.
    prefixes = ("ORIGINSPAN_", "DIAMOND_")
    env = {key: value for key, value in os.environ.items() if not key.startswith(prefixes)}
    for prefix in prefixes:
        for setting in ("NEURAL_ENABLED", "PGVECTOR", "EXTERNAL_WORKERS", "ALLOW_GITHUB"):
            env[prefix + setting] = "false"
    return env


def measure(root, *args, report=None):
    command = ["-m", "diamond_mcp.cli"]
    if report is not None:
        command = [str(Path(__file__).resolve().with_name("profile_impact.py")), str(report)]
    start = time.perf_counter()
    peak = 0
    with tempfile.TemporaryFile() as output:
        with subprocess.Popen([sys.executable, *command, *args],
                              cwd=root, env=benchmark_env(), stdout=output) as process:
            parent = psutil.Process(process.pid)
            while process.poll() is None:
                try:
                    peak = max(peak, sum(p.memory_info().rss for p in [parent, *parent.children(recursive=True)]))
                except psutil.NoSuchProcess:
                    pass
                time.sleep(.02)
            if process.returncode:
                raise RuntimeError(f"CLI failed with status {process.returncode}")
        elapsed = time.perf_counter() - start
        output.seek(0)
        return json.load(output), [elapsed, round(peak / 1048576, 1)]


def fixture(root, count):
    def git(*args):
        subprocess.run(["git", "-c", "user.name=Benchmark", "-c", "user.email=bench@example.org",
                        "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args],
                       cwd=root, env=benchmark_env(), check=True, stdout=subprocess.DEVNULL)

    git("init", "-q")
    for i in range(count):
        field = "customer_id" if i % 10 == 0 else "id"
        (root / f"report{i}.sql").write_text(
            f"-- report {i}\nSELECT {field} FROM orders;\n", encoding="utf8")
    git("add", ".")
    git("commit", "-qm", "reports")
    (root / "migrations").mkdir()
    (root / "migrations/001.sql").write_text(
        "ALTER TABLE orders RENAME COLUMN customer_id TO buyer_id;", encoding="utf8")
    git("add", ".")
    git("commit", "-qm", "rename")


def run(root, count, repeats, mode, profile=False):
    state = root.parent / "state"
    fixture(root, count)
    opts = ["--root", str(root), "--state", str(state)]
    rows = {}

    def check(label, *args, stages=False):
        report = root.parent / "stages.json" if stages else None
        result, row = measure(root, *args, report=report)
        if report is not None:
            sample = json.loads(report.read_text(encoding="utf8"))
            report.unlink()
            if result["neural"]["available"]:
                raise RuntimeError("Stage profiling requires disabled embeddings")
            if result["tasks"] != {"DONE": sum(sample["tasks"].values())}:
                raise RuntimeError("Unexpected retries or unfinished tasks in profile")
            seconds = sample["seconds"]
            seconds["other"] = round(row[0] - sum(seconds.values()), 6)
            details.setdefault("profile", {})[label] = sample
        row[0] = round(row[0], 3)
        rows.setdefault(label, []).append(row)
        return result

    details = {}
    if mode != "git":
        app = check("register", *opts, "register", "sample", "--path", str(root))["id"]
        for label in ("fresh", "unchanged", "one_edit"):
            if label == "one_edit":
                (root / "report0.sql").write_text("SELECT buyer_id FROM orders;", encoding="utf8")
            result = check(label, *opts, "analyze", app, stages=profile)
            if result["status"] != "COMPLETED" or result["snapshot"]["files"] != count + 1:
                raise RuntimeError("Unexpected analysis coverage")
            details[label] = [result["snapshot"]["files"], result["evidence_count"]]
            analysis_id = result["id"]
        for _ in range(repeats):
            result = check("search", *opts, "search", app, analysis_id, "customer_id")
            if not result["findings"]:
                raise RuntimeError("Missing search results")
        details["state_bytes"] = sum(f.stat().st_size for f in state.rglob("*") if f.is_file())
    if mode != "index":
        for _ in range(repeats):
            result = check("git", "impact", "--base", "HEAD~1", "--format", "json")
            if len(result["findings"]) != (count + 9) // 10 or result["gaps"]:
                raise RuntimeError("Unexpected impact result")
    return {"queries": count, "samples_seconds_mib": rows, "analysis": details}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--counts", type=int, nargs="+", default=[20, 100])
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--mode", choices=["index", "git", "all"], default="all")
    parser.add_argument("--profile", action="store_true", help="Break down local index analysis wall time")
    args = parser.parse_args()
    if args.profile and args.mode == "git":
        parser.error("--profile requires index analysis")
    print(json.dumps({"python": platform.python_version(), "os": platform.system(),
                      "sqlglot": sqlglot.__version__, "psutil": psutil.__version__,
                      "git": subprocess.check_output(["git", "--version"], env=benchmark_env(), text=True).strip()}), flush=True)
    for count in args.counts:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "repo"
            root.mkdir()
            print(json.dumps(run(root, count, args.repeats, args.mode, args.profile)), flush=True)
