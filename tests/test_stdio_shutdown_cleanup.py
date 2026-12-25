from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest


def _child_pids(parent_pid: int) -> set[int]:
    """Return direct child PIDs of parent_pid using /proc on Linux (empty elsewhere)."""
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return set()
    children: set[int] = set()
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            stat = (entry / "stat").read_text(encoding="utf-8", errors="ignore")
            rparen = stat.rfind(")")
            if rparen == -1:
                continue
            fields = stat[rparen + 2 :].split()
            ppid = int(fields[1])
            if ppid == parent_pid:
                children.add(pid)
        except OSError:
            continue
    return children


def _wait_for_no_children(parent_pid: int, timeout: float = 5.0) -> set[int]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        remaining = _child_pids(parent_pid)
        if not remaining:
            return set()
        time.sleep(0.1)
    return _child_pids(parent_pid)


def _send_and_read(proc: subprocess.Popen[str], req: dict) -> dict:
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(json.dumps(req) + "\n")
    proc.stdin.flush()
    while True:
        line = proc.stdout.readline()
        assert line != "", f"Server closed stdout before responding to id={req['id']}"
        frame = json.loads(line)
        if frame.get("id") == req["id"]:
            return frame


def _start_stdio_server(state_dir: Path, root_dir: Path) -> subprocess.Popen[str]:
    env = os.environ.copy()
    env.update(
        {
            "DIAMOND_NEURAL_ENABLED": "false",
            "ORIGINSPAN_MCP_OUTPUT": "json",
            "DIAMOND_STATE": str(state_dir),
            "DIAMOND_ROOTS": str(root_dir),
            "PYTHONUNBUFFERED": "1",
        }
    )
    return subprocess.Popen(
        [
            sys.executable,
            "-m",
            "originspan",
            "--state",
            str(state_dir),
            "--root",
            str(root_dir),
            "--project",
            "local",
            "serve",
            "--transport",
            "stdio",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )


def _make_synthetic_fixture(tmp_path: Path) -> tuple[Path, Path, Path]:
    state_dir = tmp_path / "state"
    root_dir = tmp_path / "root"
    app_dir = root_dir / "synthetic_app"
    app_dir.mkdir(parents=True)
    (app_dir / "README.md").write_text("# Synthetic Fixture\n", encoding="utf-8")
    (app_dir / "schema.sql").write_text(
        "CREATE TABLE items (id INTEGER PRIMARY KEY, label TEXT);\n",
        encoding="utf-8",
    )
    return state_dir, root_dir, app_dir


@pytest.mark.parametrize("disconnect_mode", ["stdin_close", "terminate"])
def test_stdio_shutdown_cleans_owned_workers_and_preserves_state_and_unrelated_processes(
    tmp_path: Path, disconnect_mode: str
) -> None:
    state_dir, root_dir, app_dir = _make_synthetic_fixture(tmp_path)

    # Start an unrelated sibling process that must NOT be affected by server shutdown.
    unrelated = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    server: subprocess.Popen[str] | None = None
    try:
        server = _start_stdio_server(state_dir, root_dir)
        assert server.stdin is not None
        server_pid = server.pid

        init_resp = _send_and_read(
            server,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "shutdown-test", "version": "0.1.0"},
                },
            },
        )
        assert "serverInfo" in init_resp["result"]
        server.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        server.stdin.flush()

        reg_resp = _send_and_read(
            server,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "register_application",
                    "arguments": {
                        "project_id": "local",
                        "name": "synthetic_app",
                        "local_path": str(app_dir),
                    },
                },
            },
        )
        assert not reg_resp["result"].get("isError", False)

        started_disconnect = time.monotonic()
        if disconnect_mode == "stdin_close":
            server.stdin.close()
        else:
            server.send_signal(signal.SIGTERM)

        returncode = server.wait(timeout=15)
        elapsed = time.monotonic() - started_disconnect
        assert elapsed < 15.0
        if disconnect_mode == "stdin_close":
            assert returncode == 0

        # No orphan owned child processes remain after shutdown.
        orphans = _wait_for_no_children(server_pid, timeout=5.0)
        assert orphans == set(), f"Orphan worker children remained after shutdown: {orphans}"

        # Unrelated sibling process is still running.
        assert unrelated.poll() is None, "Unrelated process was unexpectedly terminated"

        # Persisted state is intact and readable by a fresh CLI invocation.
        check_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "originspan",
                "--state",
                str(state_dir),
                "--root",
                str(root_dir),
                "--project",
                "local",
                "applications",
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert check_proc.returncode == 0, check_proc.stderr
        apps_payload = json.loads(check_proc.stdout)
        apps_list = apps_payload if isinstance(apps_payload, list) else apps_payload.get("applications", [])
        app_names = {item["name"] for item in apps_list}
        assert "synthetic_app" in app_names
    finally:
        if server is not None and server.poll() is None:
            server.kill()
            server.wait(timeout=5)
        if unrelated.poll() is None:
            unrelated.terminate()
            unrelated.wait(timeout=5)
