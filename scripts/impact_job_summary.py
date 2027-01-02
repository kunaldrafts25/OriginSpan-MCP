"""Read one Git impact preview from stdin and write advisory Markdown to stdout."""
from collections import Counter
import json
import re
import sys


def text(value):
    if not isinstance(value, str) or not value or not value.isprintable():
        raise ValueError("expected single-line text")
    return value


def code(value):
    # Keep even paths containing backticks inside a Markdown code span.
    fence = "`" * (1 + max(map(len, re.findall(r"`+", text(value))), default=0))
    return f"{fence} {value} {fence}"


def location(item):
    line = item["line"]
    if type(line) is not int or line < 1:
        raise ValueError("expected a positive line number")
    return code(f"{text(item['path'])}:{line}")


def render(report):
    """Keep the first five distinct source locations in preview order."""
    if report["schema_version"] != "preview-1":
        raise ValueError("expected preview-1")
    comparison = report["comparison"]
    findings, gaps = report["findings"], report["gaps"]
    if not isinstance(findings, list) or not isinstance(gaps, list):
        raise ValueError("expected lists of findings and gaps")
    coverage = "partial" if gaps else "committed SQL only"
    if report["coverage"] != coverage:
        raise ValueError("inconsistent Git preview coverage")

    locations = list(dict.fromkeys(location(item) for item in findings))
    total = "1 finding" if len(findings) == 1 else f"{len(findings)} findings"
    reasons = Counter(text(gap["reason"]) for gap in gaps)
    lines = [
        "## SQL impact preview (advisory)",
        "",
        f"Merge base {code(comparison['base'])} → head {code(comparison['head'])}",
    ]
    if comparison["requested_base"] != comparison["base"]:
        lines.append(f"Requested base {code(comparison['requested_base'])}")
    lines.extend([
        "",
        f"Migration {location(report['change'])}",
        "",
        f"Coverage: **{coverage}**",
        "",
        f"### Potential stale reads ({total})",
    ])
    if locations:
        lines.append("")
        if len(locations) > 5:
            lines.extend([f"Showing 5 of {len(locations)} distinct source locations.", ""])
        lines.extend(f"- {entry}" for entry in locations[:5])
    lines.extend(["", f"### Coverage gaps ({len(gaps)})"])
    if reasons:
        lines.append("")
    lines.extend(f"- {code(reason)} × {count}" for reason, count in reasons.items())
    lines.extend(["", "This preview does not verify runtime behavior."])
    return "\n".join(lines)


if __name__ == "__main__":
    try:
        summary = render(json.load(sys.stdin.buffer))
    except (KeyError, TypeError, ValueError):
        print("Invalid impact preview. Expected Git impact JSON (preview-1).", file=sys.stderr)
        sys.exit(2)
    sys.stdout.buffer.write((summary + "\n").encode("utf-8"))
