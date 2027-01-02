import pytest

from diamond_mcp.sql_impact import compare, render


def preview(tmp_path, change, consumer):
    migration = tmp_path / "change.sql"
    query = tmp_path / "report.sql"
    migration.write_text(change, encoding="utf-8")
    query.write_text(consumer, encoding="utf-8")
    return compare(migration, [query])


def test_quoted_rename_keeps_case_and_points_to_the_read(tmp_path):
    report = preview(
        tmp_path,
        'ALTER TABLE "Sales"."Orders" RENAME COLUMN "CustomerId" TO "BuyerId";',
        'SELECT id FROM archive.orders;\n'
        'SELECT\n'
        '  o.id,\n'
        '  o."CustomerId"\n'
        'FROM "Sales"."Orders" AS o;',
    )
    assert report["change"]["table"] == ["Sales", "Orders"]
    assert report["change"]["column"] == "CustomerId"
    assert report["change"]["replacement"] == "BuyerId"
    assert report["findings"] == [
        {"path": str(tmp_path / "report.sql"), "statement": 2, "line": 4}
    ]
    assert not report["gaps"]


def test_unquoted_identifiers_fold_to_the_quoted_lowercase_name(tmp_path):
    report = preview(tmp_path, "ALTER TABLE SALES.ORDERS DROP COLUMN CUSTOMERID",
                     'SELECT "customerid" FROM "sales"."orders"')
    assert report["findings"] == [
        {"path": str(tmp_path / "report.sql"), "statement": 1, "line": 1}
    ]
    assert not report["gaps"]


@pytest.mark.parametrize("consumer", [
    'SELECT "CustomerId" FROM archive."Orders"',
    'SELECT "CustomerId" FROM sales."Orders"',
    'SELECT "CustomerId" FROM "Sales".orders',
    'SELECT customerid FROM "Sales"."Orders"',
])
def test_distinct_qualified_names_are_not_matches_or_gaps(tmp_path, consumer):
    report = preview(tmp_path, 'ALTER TABLE "Sales"."Orders" DROP COLUMN "CustomerId"', consumer)
    assert not report["findings"]
    assert not report["gaps"]


@pytest.mark.parametrize(("target", "source"), [
    ("sales.orders", "orders"),
    ("orders", "sales.orders"),
])
def test_missing_schema_on_either_side_is_a_visible_gap(tmp_path, target, source):
    report = preview(tmp_path, f"ALTER TABLE {target} DROP COLUMN customer_id",
                     f"SELECT customer_id FROM {source}")
    path = tmp_path / "report.sql"
    assert not report["findings"]
    assert report["coverage"] == "partial"
    assert report["gaps"] == [
        {"path": str(path), "statement": 1, "reason": "Schema qualification differs"}
    ]
    assert f"Gap: {path}  Schema qualification differs" in render(report)
