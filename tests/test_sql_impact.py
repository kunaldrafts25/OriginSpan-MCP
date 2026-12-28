import json
import sys

import pytest

from diamond_mcp import cli
from diamond_mcp.sql_impact import compare, render


@pytest.fixture
def files(tmp_path):
    migration = tmp_path / "change.sql"
    query = tmp_path / "report.sql"
    migration.write_text("ALTER TABLE orders\n RENAME COLUMN customer_id TO buyer_id;")
    query.write_text("SELECT\n o.customer_id FROM orders AS o;")
    return migration, query


def test_locations_and_repeated_path(files):
    migration, query = files
    report = compare(migration, [query, query])
    assert report["change"]["line"] == 2
    assert report["change"]["replacement"] == "buyer_id"
    assert report["findings"] == [{"path": str(query), "statement": 1, "line": 2}]
    assert f"{query}:2" in render(report)


@pytest.mark.parametrize("sql", [
    "SELECT customer_id FROM customers",
    "SELECT buyer_id AS customer_id FROM orders",
    "SELECT 'customer_id' FROM orders -- customer_id",
    'SELECT "Customer_ID" FROM orders',
])
def test_unrelated(files, sql):
    migration, query = files
    query.write_text(sql)
    report = compare(migration, [query])
    assert not report["findings"] and not report["gaps"]


@pytest.mark.parametrize("sql", [
    "SELECT * FROM orders",
    "SELECT customer_id FROM public.orders",
    "SELECT o.customer_id FROM orders o JOIN customers c ON c.id = o.customer_id",
    "SELECT (SELECT customer_id FROM orders) FROM customers",
    "SELECT buyer_id AS customer_id FROM orders ORDER BY customer_id",
    "SELECT customer_id FROM orders AS o(customer_id)",
    "UPDATE orders SET customer_id=1",
    "SELECT (",
    "",
])
def test_incomplete_coverage(files, sql):
    migration, query = files
    query.write_text(sql)
    report = compare(migration, [query])
    assert report["gaps"] and report["coverage"] == "partial"
    assert not report["findings"]


def test_drop_and_partial_batch(files):
    migration, query = files
    migration.write_text("ALTER TABLE shop.orders DROP COLUMN CUSTOMER_ID")
    query.write_text("SELECT * FROM orders;\nSELECT id FROM shop.orders WHERE customer_id=2;")
    report = compare(migration, [query])
    assert report["change"]["replacement"] is None
    assert report["findings"] == [{"path": str(query), "line": 2, "statement": 2}]
    assert len(report["gaps"]) == 1


@pytest.mark.parametrize("sql", ["SELECT 1", "ALTER TABLE orders DROP COLUMN IF EXISTS id",
                                 "ALTER TABLE orders DROP COLUMN id; SELECT 1"])
def test_reject_unsupported_migration(files, sql):
    migration, query = files
    migration.write_text(sql)
    with pytest.raises(ValueError):
        compare(migration, [query])


def test_cli(files, monkeypatch, capsys):
    migration, query = files
    monkeypatch.setattr(sys, "argv", ["originspan", "impact", "--migration", str(migration),
                                      "--format", "json", str(query)])
    cli.main()
    assert json.loads(capsys.readouterr().out) == compare(migration, [query])
