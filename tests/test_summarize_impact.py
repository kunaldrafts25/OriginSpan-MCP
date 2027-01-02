"""Exercise the standalone reader without installing the benchmark dependencies."""
import json
from pathlib import Path
import subprocess
import sys

import pytest


FIXTURES = Path(__file__).parent / "fixtures"
SCRIPT = Path(__file__).parents[1] / "scripts" / "summarize_impact.py"


def run_reader(*args, data=""):
    return subprocess.run(
        [sys.executable, "-I", "-S", str(SCRIPT), *args],
        input=data, capture_output=True, text=True, encoding="utf-8",
    )


def test_repeated_runs_match_markdown_from_file_and_stdin():
    source = FIXTURES / "impact_samples.jsonl"
    expected = (FIXTURES / "impact_summary.md").read_text(encoding="utf-8")
    for result in (run_reader(str(source)), run_reader(data=source.read_text(encoding="utf-8"))):
        assert result.returncode == 0, result.stderr
        assert result.stdout == expected


@pytest.mark.parametrize("bad_line", [
    "not json", "[]", "{}", '{"python":"3.12"}',
    '{"queries":true,"samples_seconds_mib":{"git":[[1,2]]}}',
    '{"queries":20,"samples_ms_mib":{"git":[[1,2]]}}',
    '{"queries":20,"samples_seconds_mib":{"git":[[1,2]]},"samples_seconds_mb":{}}',
    '{"queries":20,"samples_seconds_mib":{"git":[[1,2]],"git":[[3,4]]}}',
    '{"queries":20,"samples_seconds_mib":{}}',
    '{"queries":20,"samples_seconds_mib":{"search":[[0,0]]},"analysis":[]}',
    '{"queries":20,"samples_seconds_mib":{"git_ms":[[1,2]]}}',
    '{"queries":20,"samples_seconds_mib":{"git":[]}}',
    '{"queries":20,"samples_seconds_mib":{"git":[[1]]}}',
    '{"queries":20,"samples_seconds_mib":{"git":[[true,3]]}}',
    '{"queries":20,"samples_seconds_mib":{"git":[["1",2]]}}',
    '{"queries":20,"samples_seconds_mib":{"git":[[0.3,-1]]}}',
    '{"queries":20,"samples_seconds_mib":{"git":[[NaN,2]]}}',
    '{"queries":20,"samples_seconds_mib":{"git":[[1,1e400]]}}',
])
def test_bad_line_rejects_the_entire_report(bad_line):
    valid = {"queries": 10, "samples_seconds_mib": {"git": [[1, 2]]}}
    result = run_reader(data=json.dumps(valid) + "\n" + bad_line + "\n")
    assert result.returncode == 2
    assert "line 2" in result.stderr
    assert not result.stdout


def test_environment_without_measurements_is_not_a_report():
    header = (FIXTURES / "impact_samples.jsonl").read_text(encoding="utf-8").splitlines()[0]
    result = run_reader(data=header + "\n")
    assert result.returncode == 2
    assert "no samples" in result.stderr
    assert not result.stdout


def test_even_median_of_large_finite_samples_stays_finite():
    row = {"queries": 20, "samples_seconds_mib": {"git": [[1e308, 2], [1e308, 3]]}}
    result = run_reader(data=json.dumps(row))
    assert result.returncode == 0, result.stderr
    assert f"| 20 | git | 2 | {1e308:.4f} |" in result.stdout
