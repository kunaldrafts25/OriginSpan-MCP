from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCKERIGNORE_PATH = REPO_ROOT / ".dockerignore"


def _pattern_to_regex(pattern: str) -> re.Pattern[str]:
    """Translate a Dockerignore glob pattern to an anchored regex over POSIX paths."""
    cleaned = pattern.lstrip("/")
    i = 0
    out = ["^"]
    n = len(cleaned)
    while i < n:
        ch = cleaned[i]
        if ch == "*":
            if i + 1 < n and cleaned[i + 1] == "*":
                if i + 2 < n and cleaned[i + 2] == "/":
                    out.append("(?:.+/)?")
                    i += 3
                else:
                    out.append(".*")
                    i += 2
            else:
                out.append("[^/]*")
                i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        elif ch == "[":
            end = cleaned.find("]", i + 1)
            if end == -1:
                out.append(re.escape(ch))
                i += 1
            else:
                out.append(cleaned[i : end + 1])
                i = end + 1
        else:
            out.append(re.escape(ch))
            i += 1
    out.append("$")
    return re.compile("".join(out))


def _load_dockerignore_rules(path: Path) -> list[tuple[bool, str, re.Pattern[str]]]:
    rules: list[tuple[bool, str, re.Pattern[str]]] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        negated = line.startswith("!")
        pattern = line[1:].strip() if negated else line
        if not pattern:
            continue
        rules.append((negated, pattern, _pattern_to_regex(pattern)))
    return rules


def _is_included_in_context(rel_path: str, rules: list[tuple[bool, str, re.Pattern[str]]]) -> bool:
    """Evaluate Docker's last-match-wins .dockerignore rules for a relative POSIX path."""
    normalized = rel_path.strip("/")
    ignored = False
    for negated, _pattern, regex in rules:
        if regex.match(normalized):
            ignored = not negated
    return not ignored


def _dockerfile_copy_sources(dockerfile: Path) -> list[str]:
    sources: list[str] = []
    for raw_line in dockerfile.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line.upper().startswith("COPY "):
            continue
        tokens = line.split()[1:]
        tokens = [tok for tok in tokens if not tok.startswith("--")]
        if len(tokens) < 2:
            continue
        sources.extend(tokens[:-1])
    return sources


def test_dockerignore_uses_default_deny_allowlist() -> None:
    rules = _load_dockerignore_rules(DOCKERIGNORE_PATH)
    assert rules, ".dockerignore must not be empty"
    negated, pattern, _ = rules[0]
    assert not negated and pattern in {"*", "**"}, ".dockerignore must start with a default-deny rule"


def test_dockerignore_excludes_synthetic_workspace_secrets_and_customer_fixtures() -> None:
    rules = _load_dockerignore_rules(DOCKERIGNORE_PATH)
    disallowed = [
        ".env",
        ".env.local",
        ".env.production",
        "secrets/api.key",
        "certs/private.pem",
        "id_rsa",
        "customer-export/synthetic-dump.sql",
        "pilot-customer/records.csv",
        ".git/config",
        ".venv/bin/python",
        ".diamond/state.sqlite",
        ".originspan/runtime.json",
        "artifacts/report.json",
        "dist/originspan-0.0.0.tar.gz",
        "docs/internal-notes.md",
        "src/diamond_mcp/__pycache__/server.cpython-313.pyc",
        "tests/__pycache__/test_server.cpython-313.pyc",
        "src/originspan.egg-info/PKG-INFO",
        ".pytest_cache/README.md",
        ".container-build/leaked.env",
    ]
    leaked = [path for path in disallowed if _is_included_in_context(path, rules)]
    assert leaked == [], f"Unexpected workspace paths allowed into Docker context: {leaked}"


def test_dockerignore_retains_all_production_test_and_render_dockerfile_inputs() -> None:
    rules = _load_dockerignore_rules(DOCKERIGNORE_PATH)
    required_files = [
        "pyproject.toml",
        "README_PYPI.md",
        "LICENSE",
        "THIRD_PARTY_NOTICES.md",
        "requirements-semantic-tested.txt",
        "src/originspan/__init__.py",
        "src/diamond_mcp/server.py",
        "demo/README.md",
        "tests/test_docker_context.py",
        "scripts/validate_render.py",
        "render.yaml",
        "Dockerfile.render",
        "evaluations/fixtures/sample.txt",
        ".container-build/originspan-0.0.0-py3-none-any.whl",
    ]
    missing = [path for path in required_files if not _is_included_in_context(path, rules)]
    assert missing == [], f"Required Dockerfile inputs excluded by .dockerignore: {missing}"

    for name in ("Dockerfile", "Dockerfile.render", "Dockerfile.render-semantic", "Dockerfile.package"):
        df = REPO_ROOT / name
        if not df.exists():
            continue
        for src in _dockerfile_copy_sources(df):
            sample = src.replace("*.whl", "originspan-0.0.0-py3-none-any.whl").rstrip("/")
            assert _is_included_in_context(sample, rules), (
                f"{name} COPY source {src!r} is excluded by .dockerignore"
            )
