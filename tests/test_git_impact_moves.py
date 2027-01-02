"""Verify advisory SQL citations against the exact committed head tree."""
import json
import subprocess
import sys

from diamond_mcp.cli import main
from diamond_mcp.git_impact import compare_revisions


def git(root, *args):
    return subprocess.check_output([
        "git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
        "-c", "commit.gpgsign=false", *args,
    ], cwd=root, text=True).strip()


def commit(root):
    git(root, "add", ".")
    git(root, "commit", "-qm", "fixture")
    return git(root, "rev-parse", "HEAD")


def test_moved_and_deleted_reports_cite_only_the_surviving_head_blob(tmp_path, monkeypatch, capsys):
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(key, raising=False)
    git(tmp_path, "init", "-q")
    original = tmp_path / "monthly.sql"
    original.write_bytes(b"-- Monthly order report for the synthetic fixture\n"
                         b"SELECT\n    customer_id\nFROM orders;\n")
    deleted = tmp_path / "obsolete.sql"
    deleted.write_bytes(b"SELECT customer_id FROM orders WHERE TRUE;\n")
    base = commit(tmp_path)
    old_blob = git(tmp_path, "rev-parse", f"{base}:{original.name}")

    # Rename the report and edit its contents so the old blob and line cannot pass.
    moved = tmp_path / "reports" / "r\u00e9sum\u00e9 monthly.sql"
    moved.parent.mkdir()
    original.rename(moved)
    moved.write_bytes(b"-- Monthly order report for the synthetic fixture\n"
                      b"-- Moved under reports\nSELECT\n    customer_id\nFROM orders;\n")
    deleted.unlink()
    migration = tmp_path / "migrations" / "001.sql"
    migration.parent.mkdir()
    migration.write_bytes(b"ALTER TABLE orders RENAME COLUMN customer_id TO buyer_id;\n")
    head = commit(tmp_path)
    moved_path = moved.relative_to(tmp_path).as_posix()
    migration_path = migration.relative_to(tmp_path).as_posix()
    head_blob = git(tmp_path, "rev-parse", f"{head}:{moved_path}")
    assert head_blob != old_blob

    expected = [{"path": moved_path, "statement": 1, "line": 4, "blob": head_blob}]
    result = compare_revisions(tmp_path, base, head)
    assert result["findings"] == expected
    assert result["gaps"] == []
    assert result["coverage"] == "committed SQL only"
    assert result["comparison"] == {
        "base": base, "head": head, "requested_base": base, "consumer_files": 1,
        "migration_blob": git(tmp_path, "rev-parse", f"{head}:{migration_path}"),
    }

    # The old outward name can remain as an output alias after the read is fixed.
    moved.write_bytes(b"SELECT buyer_id AS customer_id FROM orders;\n")
    repaired = commit(tmp_path)
    repaired_result = compare_revisions(tmp_path, base, repaired)
    assert repaired_result["findings"] == []
    assert repaired_result["gaps"] == []
    assert repaired_result["coverage"] == "committed SQL only"

    # Re-running the original comparison cites the earlier, not the checked-out blob.
    assert compare_revisions(tmp_path, base, head) == result
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["originspan", "impact", "--base", base,
                                      "--head", head, "--format", "json"])
    main()
    assert json.loads(capsys.readouterr().out) == result
