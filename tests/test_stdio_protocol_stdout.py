from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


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

    env = os.environ.copy()
    env.update(
        {
            "DIAMOND_LOG_JSON": "true",
            "DIAMOND_NEURAL_ENABLED": "false",
            "ORIGINSPAN_MCP_OUTPUT": "json",
            "DIAMOND_STATE": str(state_dir),
            "DIAMOND_ROOTS": str(root_dir),
            "DIAMOND_VIEWER_TOKEN": secret_sentinel,
            "PYTHONUNBUFFERED": "1",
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

    raw_stdout_lines: list[str] = []

    def send_and_read(req: dict) -> dict:
        proc.stdin.write(json.dumps(req) + "\n")
        proc.stdin.flush()
        while True:
            line = proc.stdout.readline()
            assert line != "", f"EOF before response to request id={req['id']}"
            raw_stdout_lines.append(line)
            frame = _assert_protocol_only_stdout(line)[0]
            if frame.get("id") == req["id"]:
                return frame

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
        ctx_resp = send_and_read(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "get_session_context", "arguments": {}},
            }
        )
        reg_resp = send_and_read(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "register_application",
                    "arguments": {"project_id": "local", "name": "sample_app", "path": str(app_dir)},
                },
            }
        )
    finally:
        # communicate() flushes and closes stdin itself, sending EOF so the server exits.
        remaining_stdout, stderr_text = proc.communicate(timeout=20)
        raw_stdout_lines.append(remaining_stdout)

    assert proc.returncode == 0, f"stdio server exited {proc.returncode}: stderr={stderr_text!r}"

    full_stdout = "".join(raw_stdout_lines)
    _assert_protocol_only_stdout(full_stdout)
    assert "serverInfo" in init_resp["result"]
    assert any(tool["name"] == "get_session_context" for tool in list_resp["result"]["tools"])
    assert not ctx_resp["result"].get("isError", False)
    assert not reg_resp["result"].get("isError", False)

    # Structured JSON diagnostics must land on stderr with no secrets or source values.
    json_logs: list[dict] = []
    for line in stderr_text.splitlines():
        line = line.strip()
        if line.startswith("{"):
            parsed = json.loads(line)
            if parsed.get("event") == "discovery_tool":
                json_logs.append(parsed)

    logged_ops = {entry["operation"] for entry in json_logs}
    assert {"get_session_context", "register_application"}.issubset(logged_ops), (
        f"Expected structured discovery_tool logs on stderr, got: {stderr_text!r}"
    )
    for entry in json_logs:
        assert set(entry) == {"event", "operation", "request_id", "status"}
    assert secret_sentinel not in stderr_text
    assert source_sentinel not in stderr_text
    assert secret_sentinel not in full_stdout
