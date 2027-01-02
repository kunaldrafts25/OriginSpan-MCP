"""A versioned compatibility surface observed through the MCP client.

When an intentional client-facing schema change is approved, review the
contract differences and version the fixture rather than regenerating it
silently. Titles, formatting, defaults and nested schemas are outside v1.
"""

import asyncio
import json
from pathlib import Path

import pytest
from mcp import Client
from sqlalchemy import select

from diamond_mcp.engine import Actor, Config, Engine
from diamond_mcp.server import create_server
from diamond_mcp.store import audit, evidence, objects


@pytest.fixture
def contract_server(tmp_path, monkeypatch):
    monkeypatch.setenv("ORIGINSPAN_NEURAL_ENABLED", "false")
    monkeypatch.setenv("DIAMOND_NEURAL_ENABLED", "false")
    engine = Engine(Config(tmp_path / "state", allow_github=False))
    actor = Actor("contract-fixture", frozenset({"local"}))
    yield engine, create_server(engine, local_actor=actor)
    engine.store.engine.dispose()


def argument_type(schema):
    if "type" in schema:
        return schema["type"]
    return sorted(item["type"] for item in schema["anyOf"])


def test_tool_argument_contract_matches_v1(contract_server):
    _, server = contract_server
    fixture = Path(__file__).parent / "fixtures" / "mcp_tool_contract_v1.json"
    expected = json.loads(fixture.read_text(encoding="utf-8"))
    assert expected["contract_version"] == 1

    async def scenario():
        async with Client(server) as client:
            page = await client.list_tools()
            actual = {}
            while True:
                for tool in page.tools:
                    assert tool.name not in actual
                    schema = tool.input_schema
                    assert schema["type"] == "object"
                    actual[tool.name] = {
                        "required": sorted(schema.get("required", [])),
                        "types": {name: argument_type(value)
                                  for name, value in schema.get("properties", {}).items()},
                    }
                if page.next_cursor is None:
                    break
                page = await client.list_tools(cursor=page.next_cursor)
            assert actual == expected["tools"]

    asyncio.run(scenario())


@pytest.mark.parametrize("name,arguments,expected_text", [
    ("register_application", {"project_id": "local"}, "name"),
    ("register_application", {"project_id": "local", "name": []}, "name"),
    ("start_analysis", {"project_id": "local"}, "application_id"),
    ("fixture_unknown_tool", {}, "Unknown tool"),
])
def test_invalid_tool_arguments_do_not_mutate_store(contract_server, name, arguments, expected_text):
    engine, server = contract_server
    engine.register(Actor("contract-fixture", frozenset({"local"})), "local", "Existing fixture")

    def store_snapshot():
        with engine.store.engine.connect() as conn:
            return [conn.execute(select(table)).all() for table in (objects, evidence, audit)]

    async def scenario():
        async with Client(server) as client:
            await client.list_tools()
            before = store_snapshot()
            assert before[0]  # Existing application state must also stay intact.
            result = await client.call_tool(name, arguments)
            assert result.is_error is True
            message = "\n".join(content.text for content in result.content if content.type == "text")
            assert expected_text in message
            assert len(message.encode("utf-8")) < 2048
            assert store_snapshot() == before

    asyncio.run(scenario())
