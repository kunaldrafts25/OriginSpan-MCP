"""Subprocess MCP stdio launch test with spaces and Unicode in executable, state, and root paths."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import site
import sys
import venv

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from diamond_mcp.chat_output import payload

ROOT = Path(__file__).resolve().parents[1]

# OS process-loader, temp, locale, and profile locations only; no product settings.
_SAFE_ENV_ALLOWLIST = (
    "PATH", "PATHEXT", "SYSTEMROOT", "SystemRoot", "WINDIR", "COMSPEC",
    "TEMP", "TMP", "TMPDIR",
    "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
    "LANG", "LC_ALL", "LC_CTYPE", "TZ",
)


def _create_unicode_python_venv(venv_dir: Path) -> Path:
    """Create a lightweight venv without pip and expose the current environment's packages via a .pth file."""
    venv.create(venv_dir, with_pip=False, symlinks=(os.name != "nt"))
    if os.name == "nt":
        python_exe = venv_dir / "Scripts" / "python.exe"
        site_dir = venv_dir / "Lib" / "site-packages"
    else:
        python_exe = venv_dir / "bin" / "python"
        site_dir = next((venv_dir / "lib").glob("python*/site-packages"))

    pth_entries: list[str] = [str(ROOT / "src")]
    for entry in [*site.getsitepackages(), site.getusersitepackages(), *sys.path]:
        if entry and os.path.isdir(entry) and entry not in pth_entries:
            pth_entries.append(entry)
    (site_dir / "_originspan_test_bridge.pth").write_text(
        "\n".join(pth_entries) + "\n",
        encoding="utf-8",
    )
    assert python_exe.exists(), f"Expected venv python at {python_exe}"
    return python_exe


def test_stdio_mcp_launch_with_spaces_and_unicode_paths(tmp_path: Path):
    exec_dir = tmp_path / "exec dir café 日本語"
    state_dir = tmp_path / "state dir café 日本語"
    source_dir = tmp_path / "source root café 日本語"
    source_dir.mkdir(parents=True)
    (source_dir / "sample_service.py").write_text(
        "def lookup_account(ACCOUNT_REF):\n    return ACCOUNT_REF\n",
        encoding="utf-8",
    )

    python_exe = _create_unicode_python_venv(exec_dir)
    assert " " in str(python_exe) and "café" in str(python_exe) and "日本語" in str(python_exe)

    # Start from a safe allowlist instead of copying os.environ, so inherited
    # ORIGINSPAN_*/DIAMOND_* settings (such as a configured database URL or
    # external-worker mode) can never reach the launched server.
    env = {name: os.environ[name] for name in _SAFE_ENV_ALLOWLIST if name in os.environ}
    sqlite_url = "sqlite:///" + (state_dir / "state.sqlite").as_posix()
    env.update(
        {
            "PYTHONUTF8": "1",
            # Force temporary local SQLite, the local project, and embedded workers.
            "ORIGINSPAN_DATABASE_URL": sqlite_url,
            "DIAMOND_DATABASE_URL": sqlite_url,
            "ORIGINSPAN_PROJECT": "local",
            "DIAMOND_PROJECT": "local",
            "ORIGINSPAN_EXTERNAL_WORKERS": "false",
            "DIAMOND_EXTERNAL_WORKERS": "false",
            "ORIGINSPAN_STATE": str(state_dir),
            "ORIGINSPAN_TRUSTED_ROOTS": str(source_dir),
            "ORIGINSPAN_NEURAL_ENABLED": "false",
            "DIAMOND_NEURAL_ENABLED": "false",
            "ORIGINSPAN_ALLOW_GITHUB": "false",
            "DIAMOND_ALLOW_GITHUB": "false",
        }
    )

    async def scenario():
        params = StdioServerParameters(
            command=str(python_exe),
            args=["-m", "originspan", "--state", str(state_dir), "--root", str(source_dir), "--project", "local", "serve"],
            env=env,
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                initialized = await session.initialize()
                server_info = getattr(initialized, "server_info", None) or getattr(initialized, "serverInfo", None)
                assert server_info is not None and server_info.name == "OriginSpan Discovery"

                inventory = await session.list_tools()
                names = {tool.name for tool in inventory.tools}
                assert {
                    "register_application",
                    "start_analysis",
                    "get_analysis",
                    "search_findings",
                    "get_complete_discovery",
                    "get_discovery_section",
                } <= names

                reg = payload(
                    await session.call_tool(
                        "register_application",
                        {"project_id": "local", "name": "Unicode Fixture", "local_path": str(source_dir)},
                    )
                )
                assert reg["status"] == "OK", reg
                app_id = reg["data"]["id"]

                job = payload(
                    await session.call_tool(
                        "start_analysis",
                        {"project_id": "local", "application_id": app_id},
                    )
                )["data"]
                for _ in range(400):
                    job = payload(
                        await session.call_tool(
                            "get_analysis",
                            {"project_id": "local", "application_id": app_id, "analysis_id": job["id"]},
                        )
                    )["data"]
                    if job["status"] in {"COMPLETED", "FAILED"}:
                        break
                    await asyncio.sleep(0.05)
                assert job["status"] == "COMPLETED", job

                findings = payload(
                    await session.call_tool(
                        "search_findings",
                        {"project_id": "local", "application_id": app_id, "analysis_id": job["id"], "query": "ACCOUNT_REF"},
                    )
                )
                assert findings["status"] == "OK" and findings["data"]["findings"]

    asyncio.run(scenario())
    assert state_dir.exists() and any(state_dir.iterdir()), f"Expected state artifacts in {state_dir}"
