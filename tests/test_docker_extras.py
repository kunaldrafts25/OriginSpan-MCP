"""Deterministic tests for production Dockerfile extras build-arg resolution."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from resolve_docker_extras import resolve_dependencies, resolve_extras  # noqa: E402


def test_default_extras_is_postgres_and_model_free():
    extras, deps = resolve_dependencies(ROOT / "pyproject.toml")
    assert extras == ["postgres"]
    joined = " ".join(deps).lower()
    assert "psycopg" in joined
    for forbidden in ("sentence-transformers", "huggingface-hub", "torch"):
        assert forbidden not in joined


def test_canonical_and_legacy_alias_resolution():
    assert resolve_extras("postgres,semantic", None) == ["postgres", "semantic"]
    assert resolve_extras(None, "postgres,semantic") == ["postgres", "semantic"]
    assert resolve_extras("postgres, semantic", "semantic,postgres") == ["postgres", "semantic"]
    assert resolve_extras("", "") == ["postgres"]


def test_conflicting_build_args_raise_explicit_error():
    with pytest.raises(ValueError, match="Conflicting Docker build args"):
        resolve_extras("postgres", "postgres,semantic")


def test_unknown_extra_raises_explicit_error():
    with pytest.raises(ValueError, match="Unknown optional extra"):
        resolve_dependencies(ROOT / "pyproject.toml", originspan_extras="postgres,nonexistent")


def test_dockerfile_and_docs_align_on_originspan_extras():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "ARG ORIGINSPAN_EXTRAS=" in dockerfile
    assert "ARG DIAMOND_EXTRAS=" in dockerfile
    assert "scripts/resolve_docker_extras.py" in dockerfile

    docs = (ROOT / "docs/production-operations.md").read_text(encoding="utf-8")
    assert "ORIGINSPAN_EXTRAS=postgres" in docs
    assert "ORIGINSPAN_EXTRAS=postgres,semantic" in docs
    assert "DIAMOND_EXTRAS" in docs


def test_cli_print_only_without_downloading_models():
    env = {k: v for k, v in os.environ.items() if k not in ("ORIGINSPAN_EXTRAS", "DIAMOND_EXTRAS")}
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/resolve_docker_extras.py"), "--pyproject", str(ROOT / "pyproject.toml"), "--print-only"],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
        check=True,
    )
    assert "psycopg[binary]" in result.stdout
    assert "sentence-transformers" not in result.stdout

    conflict_env = dict(env, ORIGINSPAN_EXTRAS="postgres", DIAMOND_EXTRAS="postgres,semantic")
    conflict = subprocess.run(
        [sys.executable, str(ROOT / "scripts/resolve_docker_extras.py"), "--pyproject", str(ROOT / "pyproject.toml"), "--print-only"],
        capture_output=True,
        text=True,
        env=conflict_env,
        timeout=15,
    )
    assert conflict.returncode != 0
    assert "Conflicting Docker build args" in conflict.stderr
