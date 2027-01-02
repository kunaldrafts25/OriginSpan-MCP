"""Synthetic SQL lineage fixtures for aliases, CTEs, CASE, UNION ALL and UPDATE FROM.

Every table, column and value in this module is invented for parser testing.
No database is contacted and no statement is executed.
"""

import pytest

from diamond_mcp.sql_intelligence import analyze_sql


def lineage_by_output(result):
    return {row["output"]: row for row in result["lineage"]}


def test_table_and_column_aliases_keep_exact_value_lineage():
    result = analyze_sql(
        """
        SELECT o.order_total AS total_amount,
               c.customer_name AS buyer_name
        FROM orders AS o
        JOIN customers AS c ON o.customer_id = c.customer_id
        WHERE o.is_active = TRUE
        """,
        schema={
            "orders": {
                "order_total": "DECIMAL",
                "customer_id": "INT",
                "is_active": "BOOLEAN",
            },
            "customers": {"customer_name": "TEXT", "customer_id": "INT"},
        },
    )

    assert result["status"] == "parsed"
    assert result["tables"] == ["customers", "orders"]
    assert result["outputs"] == ["total_amount", "buyer_name"]
    lineage = lineage_by_output(result)
    assert lineage["total_amount"]["sources"] == ["orders.order_total"]
    assert lineage["total_amount"]["status"] == "AST_CONFIRMED"
    assert lineage["buyer_name"]["sources"] == ["customers.customer_name"]
    assert lineage["buyer_name"]["status"] == "AST_CONFIRMED"

    predicates = {(row["kind"], tuple(row["fields"])) for row in result["predicate_dependencies"]}
    assert predicates == {
        ("WHERE", ("o.is_active",)),
        ("JOIN", ("c.customer_id", "o.customer_id")),
    }
    value_sources = {source for row in result["lineage"] for source in row["sources"]}
    assert "orders.is_active" not in value_sources
    assert "orders.customer_id" not in value_sources
    assert "customers.customer_id" not in value_sources


def test_chained_ctes_resolve_to_physical_sources():
    result = analyze_sql(
        """
        WITH active_orders AS (
            SELECT order_id, order_total
            FROM orders
            WHERE is_active = TRUE
        ), named_orders AS (
            SELECT a.order_id AS order_key,
                   a.order_total AS total_amount
            FROM active_orders AS a
        )
        SELECT n.order_key, n.total_amount
        FROM named_orders AS n
        WHERE n.total_amount > 0
        """,
        schema={
            "orders": {
                "order_id": "INT",
                "order_total": "DECIMAL",
                "is_active": "BOOLEAN",
            }
        },
    )

    assert result["status"] == "parsed"
    assert result["ctes"] == ["active_orders", "named_orders"]
    assert result["tables"] == ["orders"]
    assert result["outputs"] == ["order_key", "total_amount"]
    lineage = lineage_by_output(result)
    assert lineage["order_key"]["sources"] == ["orders.order_id"]
    assert lineage["order_key"]["status"] == "AST_CONFIRMED"
    assert lineage["total_amount"]["sources"] == ["orders.order_total"]
    assert lineage["total_amount"]["status"] == "AST_CONFIRMED"

    predicate_fields = {
        field
        for row in result["predicate_dependencies"]
        for field in row["fields"]
    }
    assert predicate_fields == {"is_active", "n.total_amount"}
    value_sources = {source for row in result["lineage"] for source in row["sources"]}
    assert "orders.is_active" not in value_sources


def test_case_expression_keeps_branch_and_condition_sources():
    result = analyze_sql(
        """
        SELECT CASE
                   WHEN o.order_total >= 100 THEN o.customer_name
                   ELSE o.guest_name
               END AS display_name,
               CASE
                   WHEN o.is_priority THEN 'priority'
                   ELSE 'standard'
               END AS service_level
        FROM orders AS o
        WHERE o.is_active = TRUE
        """,
        schema={
            "orders": {
                "order_total": "DECIMAL",
                "customer_name": "TEXT",
                "guest_name": "TEXT",
                "is_priority": "BOOLEAN",
                "is_active": "BOOLEAN",
            }
        },
    )

    assert result["status"] == "parsed"
    assert result["tables"] == ["orders"]
    assert result["outputs"] == ["display_name", "service_level"]
    lineage = lineage_by_output(result)
    assert lineage["display_name"]["sources"] == [
        "orders.customer_name",
        "orders.guest_name",
        "orders.order_total",
    ]
    assert lineage["display_name"]["status"] == "AST_CONFIRMED"
    assert lineage["service_level"]["sources"] == ["orders.is_priority"]
    assert lineage["service_level"]["status"] == "AST_CONFIRMED"

    assert result["predicate_dependencies"] == [
        {
            "kind": "WHERE",
            "expression": "o.is_active = TRUE",
            "fields": ["o.is_active"],
            "statement": 0,
        }
    ]
    value_sources = {source for row in result["lineage"] for source in row["sources"]}
    assert "orders.is_active" not in value_sources


def test_missing_schema_leaves_ambiguous_alias_source_unknown():
    result = analyze_sql(
        """
        SELECT amount AS total_amount
        FROM orders
        JOIN refunds ON orders.id = refunds.order_id
        WHERE is_active = TRUE
        """
    )

    assert result["status"] == "parsed"
    assert result["tables"] == ["orders", "refunds"]
    assert result["outputs"] == ["total_amount"]
    lineage = lineage_by_output(result)
    assert lineage["total_amount"]["status"] == "UNRESOLVED"
    assert "orders.amount" not in lineage["total_amount"]["sources"]
    assert "refunds.amount" not in lineage["total_amount"]["sources"]
    assert any(
        "Unqualified columns may require schema metadata" in limitation
        for limitation in result["limitations"]
    )
    predicate_fields = {
        field
        for row in result["predicate_dependencies"]
        for field in row["fields"]
    }
    assert predicate_fields == {"is_active", "orders.id", "refunds.order_id"}


def test_union_all_keeps_both_branch_sources():
    result = analyze_sql(
        """
        SELECT o.order_total AS amount, o.customer_name AS party_name
        FROM orders AS o
        UNION ALL
        SELECT r.refund_total AS amount, r.customer_name AS party_name
        FROM refunds AS r
        """,
        schema={
            "orders": {"order_total": "DECIMAL", "customer_name": "TEXT"},
            "refunds": {"refund_total": "DECIMAL", "customer_name": "TEXT"},
        },
    )

    assert result["status"] == "parsed"
    assert result["statement_kinds"] == ["UNION"]
    assert result["tables"] == ["orders", "refunds"]
    assert result["outputs"] == ["amount", "party_name"]
    lineage = lineage_by_output(result)
    # Neither branch may be dropped: each output keeps both physical sources.
    assert lineage["amount"]["sources"] == ["orders.order_total", "refunds.refund_total"]
    assert lineage["party_name"]["sources"] == [
        "orders.customer_name", "refunds.customer_name"]
    assert all(row["status"] == "AST_CONFIRMED" for row in lineage.values())
    assert all(row["statement"] == 0 for row in lineage.values())


@pytest.mark.parametrize(
    "assignment, sources, status",
    [
        pytest.param("s.cost", ["supplies.cost"], "AST_CONFIRMED", id="source-column"),
        pytest.param("0", ["unresolved"], "UNRESOLVED", id="scalar"),
    ],
)
def test_update_from_separates_set_sources_from_predicates(assignment, sources, status):
    result = analyze_sql(
        f"""
        UPDATE inventory SET price = {assignment}
        FROM supplies AS s JOIN depots AS d ON d.id = s.depot_id
        WHERE inventory.code = s.sku
        """,
        schema={
            "inventory": {"code": "INT", "price": "DECIMAL"},
            "supplies": {"cost": "DECIMAL", "sku": "INT", "depot_id": "INT"},
            "depots": {"id": "INT"},
        },
    )

    assert result["status"] == "parsed"
    assert result["statement_kinds"] == ["UPDATE"]
    assert result["write_targets"] == ["inventory"]
    assert result["outputs"] == ["price"]
    (value,) = result["value_lineage"]
    assert value["output"] == "price"
    assert value["sources"] == sources
    assert value["status"] == status
    predicates = [(row["kind"], row["fields"]) for row in result["predicate_dependencies"]]
    assert sorted(predicates) == [
        ("JOIN", ["d.id", "s.depot_id"]),
        ("WHERE", ["inventory.code", "s.sku"]),
    ]
