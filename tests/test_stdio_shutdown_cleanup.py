from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest


READ_TIMEOUT = 30.0
LINUX_PROC = sys.platform.startswith("linux") and Path("/proc").is_dir()

# (pid, start time) identifies a process even if the PID is later reused.
ProcessIdentity = tuple[int, str]

# OS process-loader, temp, locale, and profile locations only; no product settings.
_SAFE_ENV_ALLOWLIST = (
    "PATH", "PATHEXT", "SYSTEMROOT", "SystemRoot", "WINDIR", "COMSPEC",
    "TEMP", "TMP", "TMPDIR",
    "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
    "LANG", "LC_ALL", "LC_CTYPE", "TZ",
)


def _linux_stat_fields(pid: int) -> list[str] | None:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    rparen = stat.rfind(")")
    if rparen == -1:
        return None
    return stat[rparen + 2 :].split()


def _child_pids(parent_pid: int) -> set[int]:
    """Return direct child PIDs of parent_pid using /proc on Linux."""
    children: set[int] = set()
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        fields = _linux_stat_fields(int(entry.name))
        if fields is not None and int(fields[1]) == parent_pid:
            children.add(int(entry.name))
    return children


def _identity(pid: int) -> ProcessIdentity | None:
    fields = _linux_stat_fields(pid)
    if fields is None:
        return None
    return (pid, fields[19])  # field 22: process start time


def _owned_worker_identities(server_pid: int) -> set[ProcessIdentity]:
    identities = {_identity(pid) for pid in _child_pids(server_pid)}
    identities.discard(None)
    return identities  # type: ignore[return-value]


def _still_running(identity: ProcessIdentity) -> bool:
    pid, _start = identity
    fields = _linux_stat_fields(pid)
    if fields is None or _identity(pid) != identity:
        return False
    return fields[0] != "Z"


def _wait_for_owned_workers(server_pid: int, timeout: float = 20.0) -> set[ProcessIdentity]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        owned = _owned_worker_identities(server_pid)
        if owned:
            return owned
        time.sleep(0.05)
    return _owned_worker_identities(server_pid)


def _wait_for_exit(identities: set[ProcessIdentity], timeout: float = 10.0) -> set[ProcessIdentity]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        alive = {identity for identity in identities if _still_running(identity)}
        if not alive:
            return set()
        time.sleep(0.1)
    return {identity for identity in identities if _still_running(identity)}


class _StdoutReader:
    """Read stdout lines on a helper thread so reads can be bounded by a timeout."""

    def __init__(self, proc: subprocess.Popen[str]) -> None:
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._thread = threading.Thread(target=self._pump, args=(proc,), daemon=True)
        self._thread.start()

    def _pump(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                self._queue.put(line)
        finally:
            self._queue.put(None)

    def readline(self, timeout: float) -> str | None:
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            raise AssertionError(f"Timed out after {timeout}s waiting for a stdout protocol frame") from None


_READERS: dict[int, _StdoutReader] = {}


def _kill_and_reap(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is None:
        proc.kill()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def _send_and_read(proc: subprocess.Popen[str], req: dict) -> dict:
    assert proc.stdin is not None and proc.stdout is not None
    reader = _READERS.get(proc.pid)
    if reader is None:
        reader = _READERS[proc.pid] = _StdoutReader(proc)
    proc.stdin.write(json.dumps(req) + "\n")
    proc.stdin.flush()
    deadline = time.monotonic() + READ_TIMEOUT
    while True:
        try:
            line = reader.readline(max(0.0, deadline - time.monotonic()))
        except AssertionError:
            _kill_and_reap(proc)
            raise
        assert line is not None, f"Server closed stdout before responding to id={req['id']}"
        frame = json.loads(line)
        if frame.get("id") == req["id"]:
            return frame


def _tool_payload(frame: dict) -> dict:
    result = frame["result"]
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    return json.loads(result["content"][0]["text"])


def _isolated_env(state_dir: Path, root_dir: Path) -> dict[str, str]:
    """Build a child environment from a safe allowlist instead of copying os.environ.

    Inherited ORIGINSPAN_*/DIAMOND_* settings (such as a configured database URL
    or external-worker mode) can never reach the launched process.
    """
    env = {name: os.environ[name] for name in _SAFE_ENV_ALLOWLIST if name in os.environ}
    sqlite_url = "sqlite:///" + (state_dir / "state.sqlite").as_posix()
    settings = {
        "DATABASE_URL": sqlite_url,
        "PROJECT": "local",
        "EXTERNAL_WORKERS": "false",
        "STATE": str(state_dir),
        "TRUSTED_ROOTS": str(root_dir),
        "NEURAL_ENABLED": "false",
        "PGVECTOR": "false",
        "ALLOW_GITHUB": "false",
    }
    for key, value in settings.items():
        env[f"ORIGINSPAN_{key}"] = value
        env[f"DIAMOND_{key}"] = value
    env.update({"ORIGINSPAN_MCP_OUTPUT": "json", "PYTHONUNBUFFERED": "1"})
    return env


def _start_stdio_server(state_dir: Path, root_dir: Path) -> subprocess.Popen[str]:
    env = _isolated_env(state_dir, root_dir)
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
    # Enough source files that the isolated parser pool (owned worker processes)
    # is still busy when shutdown begins.
    sources = app_dir / "pkg"
    sources.mkdir()
    for index in range(3000):
        (sources / f"module_{index}.py").write_text(
            f"def lookup_{index}(ITEM_REF):\n    return ITEM_REF\n",
            encoding="utf-8",
        )
    return state_dir, root_dir, app_dir


def _analysis_status(server: subprocess.Popen[str], req_id: int, app_id: str, analysis_id: str) -> str:
    frame = _send_and_read(
        server,
        {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {
                "name": "get_analysis",
                "arguments": {"project_id": "local", "application_id": app_id, "analysis_id": analysis_id},
            },
        },
    )
    return _tool_payload(frame)["data"]["status"]


@pytest.mark.parametrize("disconnect_mode", ["stdin_close", "terminate"])
def test_stdio_shutdown_cleans_owned_workers_and_preserves_state_and_unrelated_processes(
    tmp_path: Path, disconnect_mode: str
) -> None:
    state_dir, root_dir, app_dir = _make_synthetic_fixture(tmp_path)

    # Start an unrelated sibling process that must NOT be affected by server shutdown.
    unrelated = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    server: subprocess.Popen[str] | None = None
    owned_before: set[ProcessIdentity] = set()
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
        reg = _tool_payload(reg_resp)
        assert reg["status"] == "OK", reg
        app_id = reg["data"]["id"]

        # Exercise actual owned work: the embedded local worker thread runs the
        # analysis, which starts the isolated parser pool child processes.
        start_resp = _send_and_read(
            server,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "start_analysis",
                    "arguments": {"project_id": "local", "application_id": app_id},
                },
            },
        )
        started = _tool_payload(start_resp)
        assert started["status"] == "OK", started
        analysis_id = started["data"]["id"]

        if LINUX_PROC:
            owned_before = _wait_for_owned_workers(server_pid)
            assert owned_before, "Expected owned parser worker processes while analysis work is in flight"
            assert _analysis_status(server, 4, app_id, analysis_id) == "RUNNING", (
                "Expected the analysis to still be in flight when shutdown begins"
            )
            # Refresh identities so workers started after the first snapshot are included.
            owned_before |= _owned_worker_identities(server_pid)

        started_disconnect = time.monotonic()
        if disconnect_mode == "stdin_close":
            server.stdin.close()
        else:
            server.send_signal(signal.SIGTERM)

        returncode = server.wait(timeout=15)
        elapsed = time.monotonic() - started_disconnect
        assert elapsed < 15.0
        if disconnect_mode == "stdin_close":
            assert returncode == 0, f"EOF shutdown exited with {returncode}"
        elif os.name == "nt":
            # Windows has no real SIGTERM; Popen.send_signal uses TerminateProcess, which exits with 1.
            assert returncode == 1, f"terminate shutdown exited with {returncode}"
        else:
            assert returncode == -signal.SIGTERM, f"SIGTERM shutdown exited with {returncode}"

        if LINUX_PROC:
            # Verify the exact processes captured before shutdown are gone. Checking
            # by parent PID after wait() is unreliable because survivors are reparented.
            leaked = _wait_for_exit(owned_before, timeout=10.0)
            assert leaked == set(), f"Owned worker processes survived server shutdown: {sorted(leaked)}"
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
            env=_isolated_env(state_dir, root_dir),
            timeout=15,
            check=False,
        )
        assert check_proc.returncode == 0, check_proc.stderr
        apps_payload = json.loads(check_proc.stdout)
        apps_list = apps_payload if isinstance(apps_payload, list) else apps_payload.get("applications", [])
        app_names = {item["name"] for item in apps_list}
        assert "synthetic_app" in app_names
        if not LINUX_PROC:
            pytest.skip("Owned worker process identity check is implemented for Linux /proc only; skipped on this platform")
    finally:
        if server is not None:
            _READERS.pop(server.pid, None)
            if server.poll() is None:
                server.kill()
                server.wait(timeout=5)
        if LINUX_PROC:
            for pid, _start in owned_before:
                if _still_running((pid, _start)):
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except OSError:
                        pass
        if unrelated.poll() is None:
            unrelated.terminate()
            unrelated.wait(timeout=5)
