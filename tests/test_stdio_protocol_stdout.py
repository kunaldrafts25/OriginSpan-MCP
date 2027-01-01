from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest


READ_TIMEOUT = 30.0
EXIT_TIMEOUT = 20.0
LOG_MARKER = "STDOUT_HANDLER_MARKER_5E4D3C2B"
SRC_DIR = Path(__file__).resolve().parents[1] / "src"

# OS process-loader, temp, locale, and profile locations only; no product settings.
_SAFE_ENV_ALLOWLIST = (
    "PATH", "PATHEXT", "SYSTEMROOT", "SystemRoot", "WINDIR", "COMSPEC",
    "TEMP", "TMP", "TMPDIR",
    "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
    "LANG", "LC_ALL", "LC_CTYPE", "TZ",
)

# Installed into the child interpreter through PYTHONPATH so the stdio server
# starts with a real logging handler whose stream is sys.stdout.
_SITECUSTOMIZE = f"""
import logging
import sys

_handler = logging.StreamHandler(sys.stdout)
_handler.setFormatter(logging.Formatter("%(message)s"))
_probe = logging.getLogger("originspan_stdio_stdout_probe")
_probe.handlers[:] = [_handler]
_probe.propagate = False
_probe.setLevel(logging.INFO)

import diamond_mcp.server as _server

_original_create_server = _server.create_server


def _create_server_with_stdout_log(*args, **kwargs):
    # The stdio CLI calls create_server() right after _ensure_stderr_logging()
    # and before the MCP transport diverts fd 1, so a record logged here through
    # the stdout handler lands on real stdout unless it was redirected.
    _probe.info({LOG_MARKER!r})
    _handler.flush()
    return _original_create_server(*args, **kwargs)


_server.create_server = _create_server_with_stdout_log
"""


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


def _assert_protocol_only_stdout(raw_stdout: str) -> list[dict]:
    """Validate that every non-empty stdout line is a JSON-RPC 2.0 protocol frame."""
    messages: list[dict] = []
    for lineno, line in enumerate(raw_stdout.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            raise AssertionError(f"Non-protocol stdout on line {lineno}: {line!r}") from exc
        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
            raise AssertionError(f"Unexpected non-JSON-RPC stdout object on line {lineno}: {payload!r}")
        messages.append(payload)
    return messages


def _structured(frame: dict) -> dict:
    """Decode the structured tool result from a tools/call response frame."""
    result = frame["result"]
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    return json.loads(result["content"][0]["text"])


def _kill_and_reap(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is None:
        proc.kill()
    try:
        proc.wait(timeout=EXIT_TIMEOUT)
    except subprocess.TimeoutExpired:
        pass


class _StdoutReader:
    """Read stdout lines on a helper thread so reads can be bounded by a timeout."""

    def __init__(self, proc: subprocess.Popen[str]) -> None:
        self.proc = proc
        self.lines: list[str] = []
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._thread = threading.Thread(target=self._pump, daemon=True)
        self._thread.start()

    def _pump(self) -> None:
        assert self.proc.stdout is not None
        try:
            for line in self.proc.stdout:
                self._queue.put(line)
        finally:
            self._queue.put(None)

    def readline(self, timeout: float) -> str | None:
        try:
            line = self._queue.get(timeout=timeout)
        except queue.Empty:
            raise AssertionError(f"Timed out after {timeout}s waiting for a stdout protocol frame") from None
        if line is not None:
            self.lines.append(line)
        return line

    def drain(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError("Timed out draining stdout after server exit")
            try:
                line = self._queue.get(timeout=remaining)
            except queue.Empty:
                raise AssertionError("Timed out draining stdout after server exit") from None
            if line is None:
                return
            self.lines.append(line)


class _StderrReader:
    """Drain stderr on a helper thread so a full pipe can never block the server."""

    def __init__(self, proc: subprocess.Popen[str]) -> None:
        self.proc = proc
        self._chunks: list[str] = []
        self._thread = threading.Thread(target=self._pump, daemon=True)
        self._thread.start()

    def _pump(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            self._chunks.append(line)

    def collect(self, timeout: float) -> str:
        self._thread.join(timeout)
        if self._thread.is_alive():
            raise AssertionError("Timed out draining stderr after server exit")
        return "".join(self._chunks)


def test_unexpected_banner_fails_protocol_only_stdout_check() -> None:
    contaminated = (
        "OriginSpan Discovery starting...\n"
        + json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}})
        + "\n"
    )
    with pytest.raises(AssertionError, match="Non-protocol stdout"):
        _assert_protocol_only_stdout(contaminated)


def test_stdio_cli_stdout_is_protocol_only_and_json_logs_go_to_stderr(tmp_path: Path) -> None:
    secret_sentinel = "SYNTHETIC_SECRET_TOKEN_9F8E7D6C"
    source_sentinel = "SYNTHETIC_SOURCE_VALUE_A1B2C3D4"

    state_dir = tmp_path / "state"
    root_dir = tmp_path / "root"
    app_dir = root_dir / "sample_app"
    app_dir.mkdir(parents=True)
    (app_dir / "README.md").write_text(f"# Sample App\n\nSentinel: {source_sentinel}\n", encoding="utf-8")
    (app_dir / "schema.sql").write_text(
        f"-- {source_sentinel}\nCREATE TABLE orders (id INTEGER PRIMARY KEY, total NUMERIC);\n",
        encoding="utf-8",
    )
    (app_dir / "service.py").write_text(
        f"API_TOKEN = '{source_sentinel}'\n\ndef lookup_order(ORDER_REF):\n    return ORDER_REF\n",
        encoding="utf-8",
    )

    probe_dir = tmp_path / "stdout_log_probe"
    probe_dir.mkdir()
    (probe_dir / "sitecustomize.py").write_text(_SITECUSTOMIZE, encoding="utf-8")

    env = _isolated_env(state_dir, root_dir)
    env.update(
        {
            "ORIGINSPAN_LOG_JSON": "true",
            "DIAMOND_LOG_JSON": "true",
            "DIAMOND_VIEWER_TOKEN": secret_sentinel,
            "PYTHONPATH": os.pathsep.join((str(probe_dir), str(SRC_DIR))),
        }
    )

    proc = subprocess.Popen(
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
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    reader = _StdoutReader(proc)
    stderr_reader = _StderrReader(proc)

    def send_and_read(req: dict) -> dict:
        assert proc.stdin is not None
        proc.stdin.write(json.dumps(req) + "\n")
        proc.stdin.flush()
        deadline = time.monotonic() + READ_TIMEOUT
        while True:
            line = reader.readline(max(0.0, deadline - time.monotonic()))
            assert line is not None, f"EOF before response to request id={req['id']}"
            frame = _assert_protocol_only_stdout(line)[0]
            if frame.get("id") == req["id"]:
                return frame

    def call_tool(req_id: int, name: str, arguments: dict) -> dict:
        frame = send_and_read(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        assert not frame["result"].get("isError", False), frame
        return _structured(frame)

    stderr_text = ""
    returncode: int | None = None
    try:
        init_resp = send_and_read(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "stdio-protocol-test", "version": "0.1.0"},
                },
            }
        )
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        proc.stdin.flush()

        list_resp = send_and_read({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        ctx = call_tool(3, "get_session_context", {})
        reg = call_tool(
            4,
            "register_application",
            {"project_id": "local", "name": "sample_app", "local_path": str(app_dir)},
        )
        assert reg["status"] == "OK", reg
        app_id = reg["data"]["id"]

        job = call_tool(5, "start_analysis", {"project_id": "local", "application_id": app_id})
        assert job["status"] == "OK", job
        analysis_id = job["data"]["id"]
        status = job["data"]["status"]
        deadline = time.monotonic() + READ_TIMEOUT
        req_id = 6
        while status not in {"COMPLETED", "PARTIAL", "FAILED"} and time.monotonic() < deadline:
            time.sleep(0.05)
            polled = call_tool(
                req_id,
                "get_analysis",
                {"project_id": "local", "application_id": app_id, "analysis_id": analysis_id},
            )
            req_id += 1
            assert polled["status"] == "OK", polled
            status = polled["data"]["status"]
        assert status == "COMPLETED", f"Analysis ended with status {status}"
        findings = call_tool(
            req_id,
            "search_findings",
            {"project_id": "local", "application_id": app_id, "analysis_id": analysis_id, "query": "ORDER_REF"},
        )
        assert findings["status"] == "OK" and findings["data"]["findings"], findings
    finally:
        # Close stdin to send EOF, then bound the wait and kill/reap on timeout.
        if proc.stdin is not None and not proc.stdin.closed:
            try:
                proc.stdin.close()
            except OSError:
                pass
        try:
            returncode = proc.wait(timeout=EXIT_TIMEOUT)
        except subprocess.TimeoutExpired:
            _kill_and_reap(proc)
            returncode = proc.returncode
            raise AssertionError("stdio server did not exit after stdin EOF") from None
        finally:
            reader.drain(EXIT_TIMEOUT)
            stderr_text = stderr_reader.collect(EXIT_TIMEOUT)
            for stream in (proc.stdout, proc.stderr):
                if stream is not None and not stream.closed:
                    stream.close()

    assert returncode == 0, f"stdio server exited {returncode}: stderr={stderr_text!r}"

    full_stdout = "".join(reader.lines)
    _assert_protocol_only_stdout(full_stdout)
    assert "serverInfo" in init_resp["result"]
    assert any(tool["name"] == "get_session_context" for tool in list_resp["result"]["tools"])
    assert ctx["status"] == "OK", ctx

    # The stdout-targeted logging handler installed at interpreter startup must
    # have been redirected to stderr by _ensure_stderr_logging.
    assert LOG_MARKER in stderr_text, f"Expected redirected stdout logging marker on stderr, got: {stderr_text!r}"
    assert LOG_MARKER not in full_stdout

    # Structured JSON diagnostics must land on stderr with no secrets or source values.
    json_logs: list[dict] = []
    for line in stderr_text.splitlines():
        line = line.strip()
        if line.startswith("{"):
            parsed = json.loads(line)
            if parsed.get("event") == "discovery_tool":
                json_logs.append(parsed)

    logged_ops = {entry["operation"] for entry in json_logs}
    assert {"get_session_context", "register_application", "start_analysis", "search_findings"}.issubset(logged_ops), (
        f"Expected structured discovery_tool logs on stderr, got: {stderr_text!r}"
    )
    for entry in json_logs:
        assert set(entry) == {"event", "operation", "request_id", "status"}
    assert secret_sentinel not in stderr_text
    assert source_sentinel not in stderr_text
    assert secret_sentinel not in full_stdout
    assert source_sentinel not in full_stdout
