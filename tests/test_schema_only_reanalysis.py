"""Compare cached and cold analysis of the same synthetic SQL files."""

from diamond_mcp.engine import Actor, Config
from diamond_mcp.service import DiscoveryService


def test_schema_only_rename_matches_a_clean_index(tmp_path, monkeypatch):
    monkeypatch.setenv("DIAMOND_EXTERNAL_WORKERS", "true")
    source = tmp_path / "source"
    source.mkdir()
    schema = source / "schema.sql"
    schema.write_text("CREATE TABLE orders (customer_id INT);", encoding="utf-8")
    (source / "report.sql").write_text(
        "SELECT o.customer_id AS buyer FROM orders AS o;", encoding="utf-8"
    )
    # A column with the old name still exists, but on a different table.
    (source / "archive.sql").write_text(
        "CREATE TABLE archive (customer_id INT);", encoding="utf-8"
    )
    actor = Actor("reader", frozenset({"p"}))

    def register(state):
        service = DiscoveryService(Config(state, (source,)))
        app = service.register(actor, "p", "Orders", source)["id"]
        return service, app

    def analyze(service, app):
        job = service.start(actor, "p", app)["id"]
        service.pipeline.run("test-worker", job, isolate=False)
        scope = actor, "p", app, job
        result = service.job(*scope)
        assert result["status"] == "COMPLETED"
        coverage = service.coverage(*scope)["extractor_coverage"]
        reused = {row["file"] for row in coverage if row["reused"]}

        chunks = service.catalog.get_chunks("p", app, job)
        assert len(chunks) == result["evidence_count"]
        evidence = {
            (c["file"], c["line"], c["kind"], c.get("entity"), c["name"], c.get("data_type"))
            for c in chunks
        }

        # Resolve the indexed query against this snapshot, not just its cached syntax.
        queries = service.sql_inventory(*scope)["queries"]
        (report,) = (q for q in queries if q["file"] == "report.sql")
        resolved = service.source_query_lineage(*scope, report["id"])
        lineage = {
            (row["output"], row["status"], tuple(sorted(row["sources"])))
            for row in resolved["value_lineage"]
        }
        return evidence, lineage, reused

    cached = register(tmp_path / "cached")
    before, original, _ = analyze(*cached)
    assert original == {("buyer", "AST_CONFIRMED", ("orders.customer_id",))}

    schema.write_text("CREATE TABLE orders (buyer_id INT);", encoding="utf-8")
    updated, lineage, reused = analyze(*cached)
    clean, cold_lineage, cold_reuse = analyze(*register(tmp_path / "clean"))

    assert reused == {"report.sql", "archive.sql"}
    assert not cold_reuse
    assert updated == clean
    old_field = ("schema.sql", 1, "declared_schema_field", "orders", "customer_id", "INT")
    new_field = ("schema.sql", 1, "declared_schema_field", "orders", "buyer_id", "INT")
    control = ("archive.sql", 1, "declared_schema_field", "archive", "customer_id", "INT")
    assert old_field in before - updated
    assert new_field in updated - before
    assert control in before & updated
    assert lineage == cold_lineage == {("buyer", "UNRESOLVED", ())}
