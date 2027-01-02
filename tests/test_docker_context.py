from __future__ import annotations

import os
import posixpath
import re
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCKERIGNORE_PATH = REPO_ROOT / ".dockerignore"


import os
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path

SEP = "/"
_PATTERN_CHARS = "*[]?^" + chr(92)


def _clean(pattern: str) -> str:
    # Go filepath.Clean for slash paths (POSIX).
    if pattern == "":
        return "."
    rooted = pattern.startswith("/")
    parts: list[str] = []
    for part in pattern.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if parts and parts[-1] != "..":
                parts.pop()
                continue
            if rooted:
                continue
        parts.append(part)
    out = "/".join(parts)
    if rooted:
        return "/" + out
    return out or "."


def read_dockerignore(path: Path) -> list[str]:
    excludes: list[str] = []
    text = path.read_bytes()
    if text.startswith(b"\xef\xbb\xbf"):
        text = text[3:]
    for index, raw in enumerate(text.decode("utf-8").split("\n")):
        pattern = raw[:-1] if raw.endswith("\r") else raw
        if pattern.startswith("#"):
            continue
        pattern = pattern.strip()
        if not pattern:
            continue
        invert = pattern[0] == "!"
        if invert:
            pattern = pattern[1:].strip()
        if pattern:
            pattern = _clean(pattern)
            if len(pattern) > 1 and pattern[0] == "/":
                pattern = pattern[1:]
        if invert:
            pattern = "!" + pattern
        excludes.append(pattern)
    return excludes


@dataclass
class Pattern:
    exclusion: bool
    cleaned: str
    kind: str = "unknown"
    regex: re.Pattern[str] | None = None

    def match(self, path: str) -> bool:
        if self.kind == "unknown":
            self._compile()
        if self.kind == "exact":
            return path == self.cleaned
        if self.kind == "prefix":
            return path.startswith(self.cleaned[:-2])
        if self.kind == "suffix":
            return self.match_suffix(path)
        assert self.regex is not None
        return self.regex.match(path) is not None

    def _compile(self) -> None:
        pattern = self.cleaned
        reg = "^"
        kind = "exact"
        i = 0
        n = len(pattern)
        while i < n:
            ch = pattern[i]
            if ch == "*":
                if i + 1 < n and pattern[i + 1] == "*":
                    starts = i == 0
                    i += 1
                    if i + 1 < n and pattern[i + 1] == SEP:
                        i += 1
                    if i + 1 >= n:
                        if kind == "exact":
                            kind = "prefix"
                        else:
                            reg += ".*"
                            kind = "regexp"
                    else:
                        reg += "(.*" + SEP + ")?"
                        kind = "regexp"
                    if starts:
                        kind = "suffix"
                else:
                    reg += "[^" + SEP + "]*"
                    kind = "regexp"
            elif ch == "?":
                reg += "[^" + SEP + "]"
                kind = "regexp"
            elif ch in ".+()|{}$":
                reg += "\\" + ch
            elif ch == "\\":
                if i + 1 < n:
                    i += 1
                    reg += "\\" + pattern[i]
                    kind = "regexp"
                else:
                    reg += "\\"
            elif ch in "[]":
                reg += ch
                kind = "regexp"
            else:
                reg += ch
            i += 1
        if kind == "regexp":
            reg += "$"
            self.regex = re.compile(reg)
        self.kind = kind

    def match_suffix(self, path: str) -> bool:
        suffix = self.cleaned[2:]
        if path.endswith(suffix):
            return True
        return bool(suffix) and suffix[0] == SEP and path == suffix[1:]


class Matcher:
    def __init__(self, patterns: list[str]) -> None:
        self.patterns: list[Pattern] = []
        self.exclusions = False
        for p in patterns:
            p = p.strip()
            if not p:
                continue
            p = _clean(p)
            exclusion = False
            if p[0] == "!":
                if len(p) == 1:
                    raise ValueError('illegal exclusion pattern: "!"')
                exclusion = True
                p = p[1:]
                self.exclusions = True
            self.patterns.append(Pattern(exclusion, p))

    def matches_using_parent_results(self, file: str, parent: list[bool] | None) -> tuple[bool, list[bool]]:
        matched = False
        info = [False] * len(self.patterns)
        for i, pattern in enumerate(self.patterns):
            match = False
            if parent:
                match = parent[i]
            if not match:
                if pattern.exclusion != matched:
                    continue
                match = pattern.match(file)
                if not match and not parent:
                    parent_path = posixpath.dirname(file) if file != "/" else "/"
                    if file and parent_path != ".":
                        dirs = parent_path.split(SEP)
                        for k in range(len(dirs)):
                            match = pattern.match(SEP.join(dirs[: k + 1]))
                            if match:
                                break
            info[i] = match
            if match:
                matched = not pattern.exclusion
        return matched, info

    def matches_or_parent_matches(self, file: str) -> bool:
        return self.matches_using_parent_results(file, None)[0]


def _without_trailing_glob(p: Pattern) -> str:
    s = p.cleaned
    if s.endswith(SEP + "**"):
        s = s[: -3]
    if s.endswith(SEP + "*"):
        s = s[: -2]
    return s


def context_includes(root: Path, dockerignore: Path) -> set[str]:
    """Return relative POSIX paths (files and dirs) BuildKit would send from root."""
    patterns = read_dockerignore(dockerignore)
    pm = Matcher(patterns)
    only_prefix_exceptions = True
    for p in pm.patterns:
        if p.exclusion and any(c in _without_trailing_glob(p) for c in _PATTERN_CHARS):
            only_prefix_exceptions = False
            break

    included: set[str] = set()

    def walk(directory: Path, rel: str, parent_info: list[bool] | None, parent_skipped_chain: list) -> None:
        try:
            entries = sorted(os.scandir(directory), key=lambda e: e.name)
        except OSError:
            return
        for entry in entries:
            child_rel = entry.name if not rel else rel + "/" + entry.name
            ignored, info = pm.matches_using_parent_results(child_rel, parent_info)
            is_dir = entry.is_dir(follow_symlinks=False)
            if ignored:
                if not is_dir:
                    continue
                if only_prefix_exceptions:
                    if not pm.exclusions:
                        continue
                    dir_slash = child_rel + "/"
                    descend = any(
                        pat.exclusion and (_without_trailing_glob(pat) + "/").startswith(dir_slash)
                        for pat in pm.patterns
                    )
                    if not descend:
                        continue
                # excluded dir but still walked; not itself included
                if is_dir:
                    walk(Path(entry.path), child_rel, info, parent_skipped_chain)
                continue
            included.add(child_rel)
            if is_dir:
                walk(Path(entry.path), child_rel, info, parent_skipped_chain)

    walk(root, "", None, [])
    return included


def _chain_included(rel_path: str, matcher: Matcher) -> bool:
    """Return whether BuildKit would send this file, using parent-directory match results."""
    info: list[bool] | None = None
    ignored = False
    current = ""
    for part in rel_path.strip("/").split("/"):
        current = part if not current else current + "/" + part
        ignored, info = matcher.matches_using_parent_results(current, info)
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


def _build_inputs(directory: Path) -> list[str]:
    """Return files under a COPY directory, skipping caches and hidden files."""
    inputs: list[str] = []
    for path in sorted(directory.rglob("*")):
        if not path.is_file():
            continue
        parts = path.relative_to(REPO_ROOT).parts
        if any(part.startswith(".") or part == "__pycache__" or part.endswith(".egg-info") for part in parts):
            continue
        if path.suffix in {".pyc", ".pyo", ".pyd"}:
            continue
        inputs.append("/".join(parts))
    return inputs


def test_dockerignore_uses_default_deny_allowlist() -> None:
    rules = read_dockerignore(DOCKERIGNORE_PATH)
    assert rules, ".dockerignore must not be empty"
    assert rules[0] in {"*", "**"}, ".dockerignore must start with a default-deny rule"


def test_dockerignore_excludes_synthetic_workspace_secrets_and_customer_fixtures() -> None:
    matcher = Matcher(read_dockerignore(DOCKERIGNORE_PATH))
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
        ".container-build/notes.txt",
        "evaluations/manifest.json",
        "evaluations/private-notes.json",
        "evaluations/leaked.env",
        "src/diamond_mcp/.env",
        "src/diamond_mcp/.secrets/token.txt",
        "src/diamond_mcp/private.pem",
        "src/diamond_mcp/local.sqlite3",
        "src/nested/deep/customer.sqlite",
        "demo/.env",
        "demo/sub/leaked.env",
        "scripts/.env",
        "scripts/sub/.env",
        "tests/.env",
        "tests/data/leaked.env",
        "src/diamond_mcp/id_rsa",
        "tests/data/customer-export.csv",
        "tests/fixtures/customer-export.json",
        "demo/customer-export/dump.sql",
        "src/originspan/customer-export.csv",
        "src/diamond_mcp/offline/id_rsa",
        "src/diamond_mcp/viewer/dump.sql",
        "src/customer-export/records.py",
        "tests/customer-export.csv",
        "tests/data/records.py",
        "demo/dump.sql",
        "scripts/id_rsa",
        "scripts/customer-export/dump.sql",
        "evaluations/fixtures/customer-export.csv",
        "evaluations/fixtures/ambiguous/dump.sql",
        # Directories named like allowlisted files must not admit their subtrees.
        "src/diamond_mcp/customer_export.py/id_rsa",
        "src/originspan/records.py/customer-export.csv",
        "src/diamond_mcp/offline/runtime.py/dump.sql",
        "tests/customer.py/records.csv",
        "scripts/helper.py/id_rsa",
        "src/diamond_mcp/viewer/index.html/private-key",
        "demo/bank-of-anthos.zip/private-key",
        "demo/source.json/customer-export.csv",
        ".container-build/originspan-0.0.0-py3-none-any.whl/id_rsa",
        "pyproject.toml/id_rsa",
        "evaluations/fixtures/ambiguous/unknown.py/dump.sql",
    ]
    leaked = [path for path in disallowed if _chain_included(path, matcher)]
    assert leaked == [], f"Unexpected workspace paths allowed into Docker context: {leaked}"


def test_dockerignore_file_allowlist_does_not_admit_same_named_directory_subtrees() -> None:
    rules = read_dockerignore(DOCKERIGNORE_PATH)
    matcher = Matcher(rules)
    allowed_files = [rule[1:] for rule in rules if rule.startswith("!")]
    assert allowed_files, ".dockerignore must allowlist build inputs"
    leaked = []
    for rule in allowed_files:
        sample = rule.replace("*", "extension_named")
        for child in ("id_rsa", "nested/customer-export.csv", "x\ny", "x\ny/id_rsa"):
            path = sample + "/" + child
            if _chain_included(path, matcher):
                leaked.append(path)
    assert leaked == [], f"Allowlisted file patterns admit directory subtrees: {leaked}"


def test_dockerignore_retains_all_production_test_and_render_dockerfile_inputs() -> None:
    matcher = Matcher(read_dockerignore(DOCKERIGNORE_PATH))
    required_files = [
        "pyproject.toml",
        "README_PYPI.md",
        "LICENSE",
        "THIRD_PARTY_NOTICES.md",
        "requirements-semantic-tested.txt",
        "src/originspan/__init__.py",
        "src/diamond_mcp/server.py",
        "src/diamond_mcp/viewer/index.html",
        "src/diamond_mcp/offline/runtime.py",
        "demo/BANK_OF_ANTHOS_LICENSE",
        "demo/bank-of-anthos.zip",
        "demo/source.json",
        "tests/conftest.py",
        "tests/test_docker_context.py",
        "tests/fixtures/mcp_tool_contract_v1.json",
        "scripts/validate_render.py",
        "scripts/resolve_docker_extras.py",
        "render.yaml",
        "Dockerfile.render",
        "scripts/verify_viewer_state.mjs",
        "evaluations/fixtures/ambiguous/dictionary.md",
        "evaluations/fixtures/ambiguous/customer/model.py",
        "evaluations/fixtures/ambiguous/unknown.py",
        ".container-build/originspan-0.0.0-py3-none-any.whl",
    ]
    missing = [path for path in required_files if not _chain_included(path, matcher)]
    assert missing == [], f"Required Dockerfile inputs excluded by .dockerignore: {missing}"

    for name in ("Dockerfile", "Dockerfile.render", "Dockerfile.render-semantic", "Dockerfile.package"):
        df = REPO_ROOT / name
        if not df.exists():
            continue
        for src in _dockerfile_copy_sources(df):
            sample = src.replace("*.whl", "originspan-0.0.0-py3-none-any.whl").rstrip("/")
            source_path = REPO_ROOT / sample
            if source_path.is_dir():
                # Directories are not re-included wholesale; each build input
                # inside them must be allowed by a bounded rule.
                inputs = _build_inputs(source_path)
                assert inputs, f"{name} COPY source {src!r} has no build inputs"
                dropped = [path for path in inputs if not _chain_included(path, matcher)]
                assert dropped == [], f"{name} COPY source {src!r} loses build inputs: {dropped}"
                continue
            assert _chain_included(sample, matcher), (
                f"{name} COPY source {src!r} is excluded by .dockerignore"
            )
