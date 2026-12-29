import io
import json
from pathlib import Path
import zipfile

import pytest

from diamond_mcp.engine import Actor, Config, Engine
from diamond_mcp.sources import extract_zip
from diamond_mcp.sql_intelligence import analyze_sql


AI = Actor("ai", frozenset({"p"}))
HUMAN = Actor("human", frozenset({"p"}), frozenset({"read", "analyze", "review"}))


def setup(tmp_path, embeddings=None):
    root = tmp_path / "sources"
    root.mkdir()
    (root / "api.py").write_text('''class Contract:
    """Commercial agreement, not a customer entity."""
    def lookup(self, C_ID):
        return {"X17": C_ID}
''')
    (root / "dictionary.md").write_text("# Agreement dictionary\nX17 denotes the renewal deadline for a commercial agreement.\nC_ID identifies a contract.\n")
    (root / "schema.sql").write_text("CREATE TABLE agreement (C_ID INT PRIMARY KEY, X17 DATE, active BOOL);")
    (root / "contract.json").write_text(json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema", "properties": {
        "X17": {"type": "string", "description": "Renewal deadline", "examples": ["record-never-index-me"]}}}))
    (root / ".env").write_text("SECRET=must-not-copy")
    engine = Engine(Config(tmp_path / "state", (root,)), embeddings)
    app = engine.register(AI, "p", "Contracts", root)["id"]
    job = engine.start(AI, "p", app, background=False)
    assert job["status"] == "COMPLETED", job
    return engine, root, app, job["id"]


def test_unfamiliar_field_inventory_and_context(tmp_path):
    e, root, app, analysis = setup(tmp_path)
    found = e.search(AI, "p", app, analysis, "X17", "exact")
    assert any(i["kind"] == "contract_field" for i in found["findings"])
    assert any(i["kind"] == "literal_key_candidate" for i in found["findings"])
    assert all("example" not in i.get("description", "") for i in found["findings"])
    context = e.context(AI, "p", app, analysis, "renewal deadline")
    assert any("X17" in i["description"] or i["name"] == "X17" for i in context["evidence"])
    assert context["interpretation_status"] == "UNRESOLVED"
    assert any("contract" in i["description"].lower() for i in context["related"] + context["evidence"])
    assert not (e.snapshot_path(app, analysis) / ".env").exists()
    assert "record-never-index-me" not in json.dumps(e.store.findings("p", app, analysis))


def test_isolation_applies_to_all_channels_and_object_reads(tmp_path):
    e, _, app, analysis = setup(tmp_path)
    for operation in (lambda: e.search(Actor("other", frozenset({"q"})), "p", app, analysis, "X17"),
                      lambda: e.context(AI, "p", "foreign", analysis, "X17"),
                      lambda: e.report(AI, "p", "foreign", analysis),
                      lambda: e.graph(Actor("limited", frozenset({"p"}), applications=frozenset()), "p", app, analysis)):
        with pytest.raises((PermissionError, ValueError)):
            operation()
    other = e.register(AI, "p", "Other", e.config.roots[0])["id"]
    with pytest.raises(ValueError):
        e.search(AI, "p", other, analysis, "X17")


def test_suggestions_validity_reviews_staleness_and_no_self_approval(tmp_path):
    e, root, app, analysis = setup(tmp_path)
    id_ = e.search(AI, "p", app, analysis, "C_ID", "exact")["findings"][0]["id"]
    suggestion = dict(subject="C_ID", meaning="Contract identifier", evidence_ids=[id_], alternatives=["Customer identifier"], gaps=[])
    assert not e.validate(AI, "p", app, analysis, [{**suggestion, "evidence_ids": ["nonexistent"]}])["valid"]
    assert not e.validate(AI, "p", app, analysis, [{**suggestion, "status": "ACCEPTED"}])["valid"]
    result = e.propose(AI, "p", app, analysis, [suggestion])
    proposed = result["ids"][0]
    assert e.suggestions(AI, "p", app, analysis)[0]["kind"] == "ai_hypothesis"
    with pytest.raises(PermissionError):
        e.review(AI, "p", app, proposed, "ACCEPTED")
    privileged_ai = Actor("ai", AI.projects, frozenset({"read", "review"}))
    with pytest.raises(PermissionError):
        e.review(privileged_ai, "p", app, proposed, "ACCEPTED")
    approved = e.review(HUMAN, "p", app, proposed, "ACCEPTED")
    assert approved["history"][0]["actor"] == "human"
    assert any(r["channel"] == "reviewed_vocabulary" for f in e.search(AI, "p", app, analysis, "identifier")["findings"] for r in f["retrieval"])
    (root / "dictionary.md").write_text("C_ID is no longer used.\n")
    latest = e.start(AI, "p", app, background=False)
    assert latest["status"] == "COMPLETED"
    assert not e.validate(AI, "p", app, analysis, [suggestion])["valid"]
    assert e.suggestions(AI, "p", app, analysis)[0]["status"] == "NEEDS_REVALIDATION"
    assert "commercial agreement" in (e.snapshot_path(app, analysis) / "dictionary.md").read_text()


def test_metadata_default_excerpts_opt_in_secret_filter_and_audit(tmp_path):
    e, root, app, analysis = setup(tmp_path)
    with pytest.raises(PermissionError):
        e.search(AI, "p", app, analysis, "C_ID", excerpts=True)
    with pytest.raises(PermissionError):
        e.set_disclosure(AI, "p", app, True)
    e.set_disclosure(HUMAN, "p", app, True)
    assert any("excerpt" in f for f in e.search(AI, "p", app, analysis, "C_ID", excerpts=True)["findings"])
    from diamond_mcp.sources import redact
    assert "secret-value" not in redact('password="secret-value"')
    from diamond_mcp.store import audit
    from sqlalchemy import select
    with e.store.engine.connect() as conn:
        logs = str(conn.execute(select(audit)).fetchall())
    assert "commercial agreement" not in logs


def test_shared_mode_denies_paths_and_zip_slip(tmp_path):
    e = Engine(Config(tmp_path / "state", (tmp_path,), shared=True))
    with pytest.raises(PermissionError):
        e.register(AI, "p", "remote", tmp_path)
    app = e.register(AI, "p", "remote")["id"]
    for filename in ("../escape.py", "/escape.py", "C:\\escape.py"):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as z:
            z.writestr(filename, "pass")
        with pytest.raises(ValueError):
            e.import_archive(AI, "p", app, stream.getvalue())


def test_neural_unavailable_is_explicit_and_no_network_fallback(tmp_path):
    e, _, app, analysis = setup(tmp_path)
    result = e.search(AI, "p", app, analysis, "agreement renewal", "semantic")
    assert not result["findings"] and "unavailable" in result["summary"]


class TestEmbeddings:
    """Controlled adapter for rank-fusion correctness, not a neural quality claim."""
    __test__ = False
    profile = {"model": "test-only", "revision": "1"}
    def encode(self, values, query=False):
        return [[1.0, 0.0] if any(x in v.lower() for x in ["renewal", "expires", "deadline"]) else [0.0, 1.0] for v in values]


def test_vector_channel_fusion_and_persistence(tmp_path):
    e, _, app, analysis = setup(tmp_path, TestEmbeddings())
    result = e.search(AI, "p", app, analysis, "when agreement expires", "semantic")
    assert any("renewal" in i["description"].lower() for i in result["findings"][:3])
    assert all(i["retrieval"][0]["channel"] == "neural" for i in result["findings"])
    restarted = Engine(e.config, TestEmbeddings())
    assert restarted.search(AI, "p", app, analysis, "expires", "semantic")["findings"]


def test_sql_values_separate_from_predicate_and_schema_resolution():
    result = analyze_sql("SELECT a.X17 AS expiry FROM agreement a JOIN party p ON a.C_ID=p.id WHERE a.active=TRUE",
                         schema={"agreement": {"X17": "DATE", "C_ID": "INT", "active": "BOOLEAN"}, "party": {"id": "INT"}})
    assert result["value_lineage"][0]["sources"] == ["agreement.x17"] or result["value_lineage"][0]["sources"] == ["agreement.X17"]
    assert {i["kind"] for i in result["predicate_dependencies"]} == {"WHERE", "JOIN"}
    assert "active" not in str(result["value_lineage"])


def test_cancellation_and_recovery(tmp_path, monkeypatch):
    e, _, app, _ = setup(tmp_path)
    def cancel_copy(source, target, check):
        jobs = e.store.list("p", app, "analysis")
        active = next(j for j in jobs if j["status"] == "RUNNING")
        e.cancel(AI, "p", app, active["id"])
        check()
    monkeypatch.setattr("diamond_mcp.engine.copy_folder", cancel_copy)
    job = e.start(AI, "p", app, background=False)
    assert job["status"] == "CANCELLED"


def test_fuse_candidates_rrf_contributions_deterministic_ties_and_diversification():
    from diamond_mcp.retrieval import fuse_candidates

    # Controlled synthetic exact/lexical/vector candidate lists; never model-quality evidence.
    channels_a = {
        "exact_alias": ["id_b", "id_a"],
        "full_text": ["id_a", "id_b", "id_c"],
        "neural": ["id_d", "id_c"],
    }
    # Construct an exact tie between tie_b and tie_a via symmetric ranks across equal-weight channels:
    tie_channels_a = {
        "full_text": ["tie_b", "tie_a", "same_file_2"],
        "neural": ["tie_a", "tie_b", "other_file_1"],
    }
    tie_channels_b = {
        "neural": ["tie_a", "tie_b", "other_file_1"],
        "full_text": ["tie_b", "tie_a", "same_file_2"],
    }
    files_by_id = {
        "tie_a": "alpha.py",
        "tie_b": "alpha.py",
        "same_file_2": "alpha.py",
        "other_file_1": "beta.py",
    }

    res_a = fuse_candidates(
        tie_channels_a,
        mode="hybrid",
        files_by_id=files_by_id,
        channel_states={"exact_alias": "empty", "reviewed_vocabulary": "not_requested"},
    )
    res_b = fuse_candidates(
        tie_channels_b,
        mode="hybrid",
        files_by_id=files_by_id,
        channel_states={"exact_alias": "empty", "reviewed_vocabulary": "not_requested"},
    )
    assert res_a == res_b

    # tie_a and tie_b have equal RRF score (1/61 + 1/62); ascending ID tie-breaker puts tie_a before tie_b.
    assert res_a["scores"]["tie_a"] == pytest.approx(1.0 / 61 + 1.0 / 62)
    assert res_a["scores"]["tie_b"] == pytest.approx(res_a["scores"]["tie_a"])
    assert res_a["ranks"]["tie_a"]["pre_diversification_rank"] == 1
    assert res_a["ranks"]["tie_b"]["pre_diversification_rank"] == 2
    # Round-robin file diversification promotes other_file_1 (beta.py) ahead of tie_b (alpha.py).
    assert res_a["ordered"] == ["tie_a", "other_file_1", "tie_b", "same_file_2"]
    assert res_a["ranks"]["other_file_1"] == {"rank": 2, "pre_diversification_rank": 3}
    assert res_a["ranks"]["tie_b"] == {"rank": 3, "pre_diversification_rank": 2}

    # Verify per-channel provenance exposes exact rank, weight, and contribution.
    assert res_a["provenance"]["tie_a"] == [
        {"channel": "full_text", "rank": 2, "weight": 1.0, "contribution": pytest.approx(1.0 / 62)},
        {"channel": "neural", "rank": 1, "weight": 1.0, "contribution": pytest.approx(1.0 / 61)},
    ]
    for cid in res_a["ordered"]:
        assert sum(entry["contribution"] for entry in res_a["provenance"][cid]) == pytest.approx(res_a["scores"][cid])

    # Verify summary reports fusion, absent channels, and diversification without leaking raw file paths.
    summary = res_a["summary"]
    assert summary["mode"] == "hybrid"
    assert summary["fusion"] == {"method": "reciprocal_rank_fusion", "k": 60, "tie_breaker": "candidate_id_asc"}
    assert summary["channels"]["full_text"] == {"status": "active", "weight": 1.0, "candidate_count": 3}
    assert summary["channels"]["neural"] == {"status": "active", "weight": 1.0, "candidate_count": 3}
    assert summary["channels"]["exact_alias"] == {"status": "empty", "weight": 1.5, "candidate_count": 0}
    assert summary["channels"]["reviewed_vocabulary"] == {"status": "not_requested", "weight": 1.5, "candidate_count": 0}
    assert summary["diversification"] == {
        "applied": True,
        "strategy": "round_robin_file",
        "group_count": 2,
        "reordered_count": 2,
    }
    assert "alpha.py" not in json.dumps(summary)
    assert "beta.py" not in json.dumps(summary)

    # Non-hybrid mode does not apply round-robin diversification.
    lex_only = fuse_candidates(
        {"full_text": ["tie_b", "tie_a"]},
        mode="lexical",
        files_by_id=files_by_id,
        channel_states={"exact_alias": "not_requested", "neural": "not_requested", "reviewed_vocabulary": "not_requested"},
    )
    assert lex_only["ordered"] == ["tie_b", "tie_a"]
    assert lex_only["summary"]["diversification"]["applied"] is False
    assert lex_only["summary"]["diversification"]["strategy"] == "none"
    assert lex_only["summary"]["diversification"]["reordered_count"] == 0
    assert lex_only["summary"]["channels"]["neural"]["status"] == "not_requested"

    # Weighted exact_alias channel outranks equal-rank lexical hit.
    weighted = fuse_candidates(channels_a, mode="hybrid")
    assert weighted["provenance"]["id_b"][0]["weight"] == 1.5
    assert weighted["provenance"]["id_b"][0]["contribution"] == pytest.approx(1.5 / 61)


def test_service_search_exposes_ranked_channel_provenance_and_absent_channels(tmp_path):
    from sqlalchemy import text, update
    from diamond_mcp.catalog import chunks, jobs
    from diamond_mcp.corpus import normalize
    from diamond_mcp.service import DiscoveryService

    def seed_service(state_dir, *, embeddings=None):
        svc = DiscoveryService(Config(state_dir, (tmp_path,)), embeddings)
        app_id = svc.register(AI, "p", "Contracts")["id"]
        payload = {
            "actor": AI.subject,
            "created_at": "2026-01-01T00:00:00+00:00",
            "index_version": "test-fixture",
            "neural_profile": embeddings.profile if embeddings else None,
        }
        job_id = svc.catalog.create_job("p", app_id, "synthetic://contracts", payload)
        fixture_rows = [
            ("c_a1", "alpha.py", "X17", "declared_schema_field", "X17 renewal deadline in alpha", [1.0, 0.0]),
            ("c_a2", "alpha.py", "X17", "contract_field", "X17 commercial agreement field in alpha", [1.0, 0.0]),
            ("c_b1", "beta.sql", "X17", "declared_schema_field", "X17 renewal date column in beta", [1.0, 0.0]),
            ("c_c1", "gamma.md", "C_ID", "documentation", "agreement renewal deadline notes in gamma", [0.8, 0.6]),
        ]
        with svc.store.engine.begin() as conn:
            for cid, file_path, name, kind, desc, vec in fixture_rows:
                item = {
                    "id": cid,
                    "application_id": app_id,
                    "analysis_id": job_id,
                    "file": file_path,
                    "line": 1,
                    "name": name,
                    "kind": kind,
                    "description": desc,
                }
                conn.execute(
                    chunks.insert().values(
                        project="p",
                        app=app_id,
                        job=job_id,
                        id=cid,
                        file=file_path,
                        name=name,
                        alias=normalize(name),
                        kind=kind,
                        body=f"{name} {desc}",
                        payload=json.dumps(item),
                        vector=json.dumps(vec) if embeddings else None,
                        entity="",
                    )
                )
                conn.execute(
                    text("INSERT INTO d3_fts (project, app, job, id, body) VALUES (:p, :a, :j, :id, :body)"),
                    {"p": "p", "a": app_id, "j": job_id, "id": cid, "body": f"{name} {desc}"},
                )
            conn.execute(update(jobs).where(jobs.c.id == job_id).values(state="COMPLETED"))
        return svc, app_id, job_id

    # 1) Without embeddings: neural channel must be accurately reported as unavailable.
    svc_no_vec, app_id, job_id = seed_service(tmp_path / "state_no_vec")

    hybrid = svc_no_vec.search(AI, "p", app_id, job_id, "X17", mode="hybrid")
    summary = hybrid["retrieval_summary"]
    assert summary["mode"] == "hybrid"
    assert summary["channels"]["exact_alias"]["status"] == "active"
    assert summary["channels"]["full_text"]["status"] == "active"
    assert summary["channels"]["neural"] == {"status": "unavailable", "weight": 1.0, "candidate_count": 0}
    assert summary["channels"]["reviewed_vocabulary"] == {"status": "empty", "weight": 1.5, "candidate_count": 0}
    assert summary["diversification"]["applied"] is True
    assert summary["diversification"]["strategy"] == "round_robin_file"
    assert summary["diversification"]["group_count"] == 2
    assert summary["diversification"]["reordered_count"] > 0
    assert [row["id"] for row in summary["page_ranks"]] == [f["id"] for f in hybrid["findings"]]
    # Round-robin file diversification places beta.sql ahead of the second alpha.py hit.
    assert [f["id"] for f in hybrid["findings"]] == ["c_a1", "c_b1", "c_a2"]

    for finding in hybrid["findings"]:
        assert finding["retrieval"]
        for entry in finding["retrieval"]:
            assert {"channel", "rank", "weight", "contribution"} <= set(entry)
        assert sum(entry["contribution"] for entry in finding["retrieval"]) == pytest.approx(finding["rrf_score"])

    # Ensure no private internals leak into retrieval_summary.
    summary_text = json.dumps(summary)
    assert "alpha.py" not in summary_text
    assert "beta.sql" not in summary_text
    assert "search_text" not in summary_text
    assert "vector" not in summary_text

    # Exact-only mode marks unrequested channels as not_requested and disables diversification.
    exact = svc_no_vec.search(AI, "p", app_id, job_id, "X17", mode="exact")
    assert exact["retrieval_summary"]["channels"]["exact_alias"]["status"] == "active"
    assert exact["retrieval_summary"]["channels"]["full_text"]["status"] == "not_requested"
    assert exact["retrieval_summary"]["channels"]["neural"]["status"] == "not_requested"
    assert exact["retrieval_summary"]["channels"]["reviewed_vocabulary"]["status"] == "not_requested"
    assert exact["retrieval_summary"]["diversification"]["applied"] is False

    # Warming and error states on the neural channel are surfaced accurately.
    svc_no_vec._semantic_warming = True
    warming = svc_no_vec.search(AI, "p", app_id, job_id, "X17", mode="hybrid")
    assert warming["retrieval_summary"]["channels"]["neural"]["status"] == "warming"
    svc_no_vec._semantic_warming = False
    svc_no_vec._semantic_error = "RuntimeError"
    errored = svc_no_vec.search(AI, "p", app_id, job_id, "X17", mode="hybrid")
    assert errored["retrieval_summary"]["channels"]["neural"]["status"] == "error"
    svc_no_vec._semantic_error = None

    # 2) With controlled TestEmbeddings fixture (for rank-fusion correctness only, not model quality):
    svc_vec, app_vec, job_vec = seed_service(tmp_path / "state_vec", embeddings=TestEmbeddings())

    hybrid_vec = svc_vec.search(AI, "p", app_vec, job_vec, "renewal deadline", mode="hybrid")
    assert hybrid_vec["retrieval_summary"]["channels"]["neural"]["status"] == "active"
    assert hybrid_vec["retrieval_summary"]["channels"]["neural"]["candidate_count"] == 4

    semantic_vec = svc_vec.search(AI, "p", app_vec, job_vec, "when agreement expires", mode="semantic")
    assert semantic_vec["retrieval_summary"]["channels"]["neural"]["status"] == "active"
    assert semantic_vec["retrieval_summary"]["channels"]["exact_alias"]["status"] == "not_requested"
    assert semantic_vec["retrieval_summary"]["channels"]["full_text"]["status"] == "not_requested"
    assert semantic_vec["retrieval_summary"]["channels"]["reviewed_vocabulary"]["status"] == "not_requested"
    # Equal-score vector ties ([1.0, 0.0] for c_a1, c_a2, c_b1) break deterministically by ascending ID.
    assert [f["id"] for f in semantic_vec["findings"]] == ["c_a1", "c_a2", "c_b1", "c_c1"]


def test_sqlite_lexical_and_accepted_vocabulary_tie_breaking_and_legacy_delegation(tmp_path):
    """Equal-score SQLite lexical rows and accepted-vocabulary rows must be insertion-order independent,
    and legacy analyses must continue delegating to LegacyEngine without retrieval_summary.
    """
    from sqlalchemy import text, update
    from diamond_mcp.catalog import chunks, interpretations, jobs
    from diamond_mcp.corpus import normalize
    from diamond_mcp.service import DiscoveryService

    def seed_ordered(state_dir, *, reverse_insert: bool):
        svc = DiscoveryService(Config(state_dir, (tmp_path,)))
        app_id = svc.register(AI, "p", "OrderedApp")["id"]
        job_id = svc.catalog.create_job(
            "p",
            app_id,
            "synthetic://ordered",
            {
                "actor": AI.subject,
                "created_at": "2026-01-01T00:00:00+00:00",
                "index_version": "test-fixture",
                "neural_profile": None,
            },
        )
        row_specs = [
            ("c_1", "alpha.py", "sharedtoken equal body"),
            ("c_2", "beta.py", "sharedtoken equal body"),
            ("c_3", "gamma.py", "sharedtoken equal body"),
        ]
        interp_specs = [
            ("i_1", "sharedtoken meaning", ["c_2"]),
            ("i_2", "sharedtoken meaning", ["c_1"]),
            ("i_3", "sharedtoken meaning", ["c_3"]),
        ]
        if reverse_insert:
            row_specs = list(reversed(row_specs))
            interp_specs = list(reversed(interp_specs))
        with svc.store.engine.begin() as conn:
            for cid, file_path, body in row_specs:
                item = {
                    "id": cid,
                    "application_id": app_id,
                    "analysis_id": job_id,
                    "file": file_path,
                    "line": 1,
                    "name": cid,
                    "kind": "declared_schema_field",
                    "description": body,
                }
                conn.execute(
                    chunks.insert().values(
                        project="p",
                        app=app_id,
                        job=job_id,
                        id=cid,
                        file=file_path,
                        name=cid,
                        alias=normalize(cid),
                        kind="declared_schema_field",
                        body=body,
                        payload=json.dumps(item),
                        vector=None,
                        entity="",
                    )
                )
                conn.execute(
                    text("INSERT INTO d3_fts (project, app, job, id, body) VALUES (:p, :a, :j, :id, :body)"),
                    {"p": "p", "a": app_id, "j": job_id, "id": cid, "body": body},
                )
            for iid, meaning, ev_ids in interp_specs:
                conn.execute(
                    interpretations.insert().values(
                        project="p",
                        app=app_id,
                        job=job_id,
                        id=iid,
                        status="ACCEPTED",
                        subject_alias="shared_alias",
                        meaning=meaning,
                        payload=json.dumps({"id": iid, "meaning": meaning, "evidence_ids": ev_ids}),
                    )
                )
            conn.execute(update(jobs).where(jobs.c.id == job_id).values(state="COMPLETED"))
        return svc, app_id, job_id

    svc_fwd, app_fwd, job_fwd = seed_ordered(tmp_path / "fwd", reverse_insert=False)
    svc_rev, app_rev, job_rev = seed_ordered(tmp_path / "rev", reverse_insert=True)

    lex_fwd = svc_fwd.search(AI, "p", app_fwd, job_fwd, "sharedtoken", mode="lexical")
    lex_rev = svc_rev.search(AI, "p", app_rev, job_rev, "sharedtoken", mode="lexical")
    assert [f["id"] for f in lex_fwd["findings"]] == ["c_1", "c_2", "c_3"]
    assert [f["id"] for f in lex_rev["findings"]] == ["c_1", "c_2", "c_3"]
    assert lex_fwd["retrieval_summary"] == lex_rev["retrieval_summary"]

    hyb_fwd = svc_fwd.search(AI, "p", app_fwd, job_fwd, "sharedtoken", mode="hybrid")
    hyb_rev = svc_rev.search(AI, "p", app_rev, job_rev, "sharedtoken", mode="hybrid")
    assert hyb_fwd["retrieval_summary"]["channels"]["reviewed_vocabulary"] == {
        "status": "active",
        "weight": 1.5,
        "candidate_count": 3,
    }
    assert hyb_fwd["retrieval_summary"] == hyb_rev["retrieval_summary"]
    assert [f["id"] for f in hyb_fwd["findings"]] == [f["id"] for f in hyb_rev["findings"]]

    # Legacy analyses (absent from d3_jobs) delegate directly to LegacyEngine without retrieval_summary.
    src_dir = tmp_path / "legacy_src"
    src_dir.mkdir()
    (src_dir / "mod.py").write_text("class LegacyModel:\n    legacy_token = 1\n")
    legacy_state = tmp_path / "legacy_state"
    legacy_engine = Engine(Config(legacy_state, (src_dir,)))
    legacy_app = legacy_engine.register(AI, "p", "LegacyApp", src_dir)["id"]
    legacy_job = legacy_engine.start(AI, "p", legacy_app, background=False)
    assert legacy_job["status"] == "COMPLETED"
    svc_legacy = DiscoveryService(Config(legacy_state, (src_dir,)))
    legacy_res = svc_legacy.search(AI, "p", legacy_app, legacy_job["id"], "legacy_token", mode="lexical")
    assert "retrieval_summary" not in legacy_res
    assert legacy_res["findings"]


def test_sqlite_lexical_and_accepted_vocabulary_cutoff_determinism_over_limit(tmp_path):
    """Exercise the LIMIT 150 SQLite lexical cutoff and LIMIT 100 accepted-vocabulary cutoff
    with >150 and >100 equal-score rows inserted in forward vs reversed order.
    """
    from sqlalchemy import text, update
    from diamond_mcp.catalog import chunks, interpretations, jobs
    from diamond_mcp.corpus import normalize
    from diamond_mcp.service import DiscoveryService

    def seed_over_limit(state_dir, *, reverse_insert: bool):
        svc = DiscoveryService(Config(state_dir, (tmp_path,)))
        app_id = svc.register(AI, "p", "CutoffApp")["id"]
        job_id = svc.catalog.create_job(
            "p",
            app_id,
            "synthetic://cutoff",
            {
                "actor": AI.subject,
                "created_at": "2026-01-01T00:00:00+00:00",
                "index_version": "test-fixture",
                "neural_profile": None,
            },
        )
        # 160 equal-score lexical chunks (> LIMIT 150) and 115 ACCEPTED interpretations (> LIMIT 100)
        chunk_specs = [(f"c_{i:03d}", f"f_{i:03d}.py", "cutofftoken identical body") for i in range(160)]
        interp_specs = [(f"i_{i:03d}", "cutofftoken meaning", [f"c_{i:03d}"]) for i in range(115)]
        if reverse_insert:
            chunk_specs = list(reversed(chunk_specs))
            interp_specs = list(reversed(interp_specs))
        with svc.store.engine.begin() as conn:
            for cid, file_path, body in chunk_specs:
                item = {
                    "id": cid,
                    "application_id": app_id,
                    "analysis_id": job_id,
                    "file": file_path,
                    "line": 1,
                    "name": cid,
                    "kind": "declared_schema_field",
                    "description": body,
                }
                conn.execute(
                    chunks.insert().values(
                        project="p",
                        app=app_id,
                        job=job_id,
                        id=cid,
                        file=file_path,
                        name=cid,
                        alias=normalize(cid),
                        kind="declared_schema_field",
                        body=body,
                        payload=json.dumps(item),
                        vector=None,
                        entity="",
                    )
                )
                conn.execute(
                    text("INSERT INTO d3_fts (project, app, job, id, body) VALUES (:p, :a, :j, :id, :body)"),
                    {"p": "p", "a": app_id, "j": job_id, "id": cid, "body": body},
                )
            for iid, meaning, ev_ids in interp_specs:
                conn.execute(
                    interpretations.insert().values(
                        project="p",
                        app=app_id,
                        job=job_id,
                        id=iid,
                        status="ACCEPTED",
                        subject_alias="shared_alias",
                        meaning=meaning,
                        payload=json.dumps({"id": iid, "meaning": meaning, "evidence_ids": ev_ids}),
                    )
                )
            conn.execute(update(jobs).where(jobs.c.id == job_id).values(state="COMPLETED"))
        return svc, app_id, job_id

    svc_fwd, app_fwd, job_fwd = seed_over_limit(tmp_path / "fwd_cut", reverse_insert=False)
    svc_rev, app_rev, job_rev = seed_over_limit(tmp_path / "rev_cut", reverse_insert=True)

    # 1) SQLite lexical LIMIT 150 returns the exact same 150 IDs (c_000..c_149) regardless of insertion order.
    lex_fwd = svc_fwd.catalog.lexical("p", app_fwd, job_fwd, ["cutofftoken"], limit=150)
    lex_rev = svc_rev.catalog.lexical("p", app_rev, job_rev, ["cutofftoken"], limit=150)
    expected_lex = [f"c_{i:03d}" for i in range(150)]
    assert lex_fwd == expected_lex
    assert lex_rev == expected_lex

    # 2) Hybrid search exercises BOTH LIMIT 150 lexical AND LIMIT 100 accepted-vocabulary cutoffs identically.
    hyb_fwd = svc_fwd.search(AI, "p", app_fwd, job_fwd, "cutofftoken", mode="hybrid", limit=20)
    hyb_rev = svc_rev.search(AI, "p", app_rev, job_rev, "cutofftoken", mode="hybrid", limit=20)
    assert hyb_fwd["retrieval_summary"]["channels"]["full_text"]["candidate_count"] == 150
    assert hyb_fwd["retrieval_summary"]["channels"]["reviewed_vocabulary"]["candidate_count"] == 100
    assert hyb_fwd["retrieval_summary"] == hyb_rev["retrieval_summary"]
    assert [f["id"] for f in hyb_fwd["findings"]] == [f"c_{i:03d}" for i in range(20)]
    assert [f["id"] for f in hyb_rev["findings"]] == [f"c_{i:03d}" for i in range(20)]

