"""Exercise the benchmark's process boundary without the optional psutil dependency."""
from contextlib import nullcontext
import importlib.util
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest


@pytest.fixture
def benchmark(monkeypatch):
    path = Path(__file__).parents[1] / "scripts" / "benchmark_impact.py"
    spec = importlib.util.spec_from_file_location("benchmark_impact", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "psutil", SimpleNamespace(Process=lambda pid: None))
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("profile", [False, True])
def test_impact_children_use_disposable_settings(benchmark, monkeypatch, tmp_path, profile):
    root = tmp_path / "repo"
    root.mkdir()
    prefixes = ("ORIGINSPAN_", "DIAMOND_")
    switches = ("NEURAL_ENABLED", "PGVECTOR", "EXTERNAL_WORKERS", "ALLOW_GITHUB")
    for prefix in prefixes:
        monkeypatch.setenv(prefix + "DATABASE_URL", "sqlite:///sentinel.sqlite")
        monkeypatch.setenv(prefix + "MODEL_PATH", "sentinel-model")
        for key in switches:
            monkeypatch.setenv(prefix + key, "true")

    calls = []

    def child(command, *, cwd, stdout, env=None):
        assert env is not None
        settings = {k: v for k, v in env.items() if k.startswith(prefixes)}
        for prefix in prefixes:
            assert prefix + "DATABASE_URL" not in settings
            assert prefix + "MODEL_PATH" not in settings
            for key in switches:
                assert settings[prefix + key] == "false"
        if "impact" in command:
            calls.append("impact")
            result = {"findings": [1], "gaps": []}
        else:
            state = command.index("--state")
            assert command[state + 1] == str(tmp_path / "state")
            calls.append(command[state + 2])
            result = {"id": "sample", "findings": [1], "snapshot": {"files": 2},
                      "status": "COMPLETED", "evidence_count": 1, "tasks": {"DONE": 1},
                      "neural": {"available": False}}
        if profile and calls[-1] == "analyze":
            Path(command[2]).write_text(json.dumps(
                {"tasks": {"extract": 1}, "seconds": {"parse": 0.25}}), encoding="utf8")
        stdout.write(json.dumps(result).encode())
        return nullcontext(SimpleNamespace(pid=1, poll=lambda: 0, returncode=0))

    monkeypatch.setattr(benchmark, "fixture", lambda root, count: None)
    monkeypatch.setattr(benchmark, "subprocess", SimpleNamespace(Popen=child))
    clock = iter([0, 1.234456] * 6)
    monkeypatch.setattr(benchmark, "time", SimpleNamespace(perf_counter=lambda: next(clock)))
    data = benchmark.run(root, 1, 1, "all", profile)
    assert calls == ["register", "analyze", "analyze", "analyze", "search", "impact"]
    assert os.environ["ORIGINSPAN_NEURAL_ENABLED"] == "true"
    assert data["samples_seconds_mib"]["fresh"][0][0] == 1.234
    if profile:
        assert data["analysis"]["profile"]["fresh"]["seconds"]["other"] == 0.984456
