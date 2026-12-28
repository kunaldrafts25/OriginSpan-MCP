"""Reproducible local CLI benchmark. Requires psutil and Git, no model or database."""
import argparse
import json
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import psutil
import sqlglot


def measure(root, *args):
    start = time.perf_counter()
    peak = 0
    with tempfile.TemporaryFile() as output:
        with subprocess.Popen([sys.executable, "-m", "diamond_mcp.cli", *args],
                              cwd=root, stdout=output) as process:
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
        return json.load(output), [round(elapsed, 3), round(peak / 1048576, 1)]


def fixture(root, count):
    def git(*args):
        subprocess.run(["git", "-c", "user.name=Benchmark", "-c", "user.email=bench@example.org",
                        "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args],
                       cwd=root, check=True, stdout=subprocess.DEVNULL)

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


def run(root, count, repeats, mode):
    state = root.parent / "state"
    fixture(root, count)
    opts = ["--root", str(root), "--state", str(state)]
    rows = {}

    def check(label, *args):
        result, row = measure(root, *args)
        rows.setdefault(label, []).append(row)
        return result

    details = {}
    if mode != "git":
        app = check("register", *opts, "register", "sample", "--path", str(root))["id"]
        for label in ("fresh", "unchanged", "one_edit"):
            if label == "one_edit":
                (root / "report0.sql").write_text("SELECT buyer_id FROM orders;", encoding="utf8")
            result = check(label, *opts, "analyze", app)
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
    args = parser.parse_args()
    print(json.dumps({"python": platform.python_version(), "os": platform.system(),
                      "sqlglot": sqlglot.__version__, "psutil": psutil.__version__,
                      "git": subprocess.check_output(["git", "--version"], text=True).strip()}), flush=True)
    for count in args.counts:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "repo"
            root.mkdir()
            print(json.dumps(run(root, count, args.repeats, args.mode)), flush=True)
