"""Run the Markdown formatter against synthetic committed-SQL reports."""
import json
from pathlib import Path
import subprocess
import sys

import pytest


SCRIPT = Path(__file__).parents[1] / "scripts" / "impact_job_summary.py"


def preview():
    return {
        "schema_version": "preview-1",
        "comparison": {"base": "a" * 40, "head": "b" * 40, "requested_base": "c" * 40},
        "change": {"path": "migrations/rename.sql", "line": 2},
        "coverage": "committed SQL only",
        "findings": [],
        "gaps": [],
    }


def invoke(data, summary):
    with summary.open("ab") as output:
        return subprocess.run(
            [sys.executable, "-I", "-S", str(SCRIPT)],
            input=data.encode(), stdout=output, stderr=subprocess.PIPE,
        )


def test_partial_summary_appends_locations_and_all_gap_categories(tmp_path):
    report = preview()
    report["coverage"] = "partial"
    hit = {"path": "reports/[q](url)`*.sql", "line": 7, "statement": 1}
    report["findings"] = [hit, hit] + [
        dict(hit, path=f"query{i}.sql") for i in range(2, 7)
    ]
    report["gaps"] = [
        {"path": "one.sql", "reason": "Schema qualification differs"},
        {"path": "two.sql", "reason": "Schema qualification differs"},
        {"path": "(repository)", "reason": "Excluded SQL entries at base/head: 1/3"},
    ]
    summary = tmp_path / "job.md"
    summary.write_bytes(b"Earlier step\n")
    result = invoke(json.dumps(report), summary)
    assert result.returncode == 0, result.stderr
    text = summary.read_text(encoding="utf-8")
    assert text.startswith("Earlier step\n")
    for revision in report["comparison"].values():
        assert revision in text
    assert "partial" in text and "migrations/rename.sql:2" in text
    assert "7 findings" in text and "5 of 6" in text
    assert text.count("`` reports/[q](url)`*.sql:7 ``") == 1
    assert "query5.sql:7" in text and "query6.sql" not in text
    assert text.count("Schema qualification differs") == 1
    assert "` Schema qualification differs ` × 2" in text
    assert "Excluded SQL entries at base/head: 1/3" in text


@pytest.mark.parametrize("partial", [False, True])
def test_zero_findings_is_advisory(tmp_path, partial):
    report = preview()
    report["comparison"]["requested_base"] = report["comparison"]["base"]
    if partial:
        report["coverage"] = "partial"
        report["gaps"] = [{"path": "(repository)", "reason": "No eligible SQL consumers"}]
    summary = tmp_path / "job.md"
    result = invoke(json.dumps(report), summary)
    assert result.returncode == 0, result.stderr
    text = summary.read_text(encoding="utf-8")
    assert "0 findings" in text and report["coverage"] in text
    assert ("No eligible SQL consumers" in text) == partial
    assert "Requested base" not in text
    assert "advisory" in text.lower()


@pytest.mark.parametrize("changes", [
    {"schema_version": "preview-2"}, {"comparison": {}}, {"findings": {}},
    {"findings": [{"path": "q.sql", "line": True, "statement": 1}]},
    {"change": {"path": "a\nb.sql", "line": 1}},
    {"coverage": "partial", "gaps": [{"path": "q.sql"}]},
    {"coverage": "committed SQL only", "gaps": [{"path": "q.sql", "reason": "Gap"}]},
])
def test_invalid_input_leaves_summary_alone(tmp_path, changes):
    summary = tmp_path / "job.md"
    summary.write_bytes(b"Earlier step\n")
    for data in ("not JSON", json.dumps(preview() | changes)):
        result = invoke(data, summary)
        assert result.returncode == 2 and b"Invalid impact preview" in result.stderr
        assert b"Traceback" not in result.stderr
        assert summary.read_bytes() == b"Earlier step\n"
