"""Resolve Dockerfile build extras from ORIGINSPAN_EXTRAS (canonical) or DIAMOND_EXTRAS (alias)."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tomllib

DEFAULT_EXTRAS = "postgres"
BUILD_DEPS = ("setuptools>=75", "wheel")


def _parse_extras(raw: str | None) -> list[str]:
    if raw is None:
        return []
    seen: list[str] = []
    for part in raw.split(","):
        name = part.strip()
        if name and name not in seen:
            seen.append(name)
    return seen


def resolve_extras(
    originspan_extras: str | None,
    diamond_extras: str | None,
    *,
    default: str = DEFAULT_EXTRAS,
) -> list[str]:
    """Select extras using ORIGINSPAN_EXTRAS as canonical and DIAMOND_EXTRAS as legacy alias.

    Raises ValueError if both are non-empty and specify different extra sets.
    """
    canonical = _parse_extras(originspan_extras)
    legacy = _parse_extras(diamond_extras)
    if canonical and legacy:
        if set(canonical) != set(legacy):
            raise ValueError(
                f"Conflicting Docker build args: ORIGINSPAN_EXTRAS={originspan_extras!r} "
                f"and DIAMOND_EXTRAS={diamond_extras!r}; set only ORIGINSPAN_EXTRAS or pass matching values"
            )
        return canonical
    if canonical:
        return canonical
    if legacy:
        return legacy
    return _parse_extras(default)


def resolve_dependencies(
    pyproject_path: Path,
    *,
    originspan_extras: str | None = None,
    diamond_extras: str | None = None,
    default: str = DEFAULT_EXTRAS,
) -> tuple[list[str], list[str]]:
    """Return (selected_extras, pip_requirements) from pyproject.toml."""
    with pyproject_path.open("rb") as handle:
        data = tomllib.load(handle)
    project = data["project"]
    optional = project.get("optional-dependencies", {})
    extras = resolve_extras(originspan_extras, diamond_extras, default=default)
    unknown = [extra for extra in extras if extra not in optional]
    if unknown:
        raise ValueError(f"Unknown optional extra(s): {', '.join(unknown)}")
    deps = list(project["dependencies"]) + list(BUILD_DEPS)
    for extra in extras:
        deps.extend(optional[extra])
    return extras, deps


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pyproject", type=Path, default=Path("pyproject.toml"))
    parser.add_argument("--print-only", action="store_true", help="Print resolved requirements without installing")
    args = parser.parse_args(argv)

    _, deps = resolve_dependencies(
        args.pyproject,
        originspan_extras=os.environ.get("ORIGINSPAN_EXTRAS"),
        diamond_extras=os.environ.get("DIAMOND_EXTRAS"),
    )
    if args.print_only:
        for req in deps:
            print(req)
        return 0
    subprocess.check_call([sys.executable, "-m", "pip", "install", "--no-cache-dir", *deps])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
